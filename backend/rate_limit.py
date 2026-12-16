"""
Ограничитель частоты запросов для /chat — in-memory, без новых зависимостей.

Зачем это нужно именно здесь. В отличие от остальных страниц, /chat стоит
денег: каждый запрос уходит в GigaChat (если ключ задан), а при недоступности
LLM — всё равно съедает CPU на поиск по индексу. Сайт публичный, ссылка
рассылается людям, поэтому один скрипт с циклом запросов способен и выжечь
квоту GigaChat, и занять процессор. Ограничение по IP закрывает этот сценарий,
не мешая обычному посетителю: 20 запросов в минуту — это разговор в чате
вопрос-ответ, живому человеку столько не нужно.

Почему скользящее окно (deque с метками времени), а не счётчик с обнулением
раз в минуту: счётчик с обнулением позволяет «двойной» всплеск на стыке минут
(20 в конце одной минуты + 20 в начале другой = 40 подряд). Скользящее окно
такой щели не даёт и остаётся таким же дешёвым: на каждый IP хранится не
больше `limit` меток времени, а чистка идёт при каждом обращении.

Почему in-memory, а не Redis. Проект сознательно работает одним процессом
(uvicorn без --workers), история сессий тоже лежит в локальном SQLite. Redis
ради счётчика запросов — лишний сервис, лишняя точка отказа и лишние расходы
на сервере. Ограничение по перегрузке — это защита от случайных/злонамеренных
всплесков, а не биллинг, поэтому при перезапуске процесса счётчики честно
обнуляются. Если когда-нибудь появится несколько воркеров или серверов —
здесь так же, как и в history_store.py, достаточно поменять реализацию внутри,
не меняя интерфейс `allow()`.
"""

import os
import time
from collections import defaultdict, deque
from threading import Lock
from typing import Deque, Dict

# Значения по умолчанию рассчитаны на живого посетителя чата, а не на API-
# интеграцию: 20 сообщений в минуту — с заметным запасом.
DEFAULT_RATE_LIMIT_REQUESTS = 20
DEFAULT_RATE_LIMIT_WINDOW_SECONDS = 60

# Сколько IP-ключей держим максимум. Без потолка словарь рос бы бесконечно:
# каждый новый адрес добавляет запись, которая иначе никогда не исчезнет.
# При переполнении выкидываем полностью опустевшие записи, а если и после
# этого места нет — самые давние (их окно уже истекло, они всё равно ни на
# что не влияют).
MAX_TRACKED_KEYS = 10_000


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


class SlidingWindowLimiter:
    def __init__(self, limit: int, window_seconds: float, max_keys: int = MAX_TRACKED_KEYS):
        self.limit = limit
        self.window_seconds = window_seconds
        self.max_keys = max_keys
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str) -> bool:
        """True — запрос пропускаем; False — лимит исчерпан."""
        now = time.monotonic()
        cutoff = now - self.window_seconds

        with self._lock:
            hits = self._hits[key]
            # выбрасываем всё, что уже вне окна
            while hits and hits[0] <= cutoff:
                hits.popleft()

            if len(hits) >= self.limit:
                return False

            hits.append(now)
            self._maybe_evict(cutoff)
            return True

    def _maybe_evict(self, cutoff: float) -> None:
        """Держит размер словаря под контролем. Вызывается под self._lock."""
        if len(self._hits) <= self.max_keys:
            return

        # 1) убираем ключи, у которых окно полностью истекло
        stale = [key for key, hits in self._hits.items() if not hits or hits[-1] <= cutoff]
        for key in stale:
            del self._hits[key]

        # 2) если всё ещё много (например, тысячи IP за одну минуту) —
        #    удаляем те, что попали в словарь раньше всех. Страховка `if ...
        #    else 0.0` на случай пустой очереди: она не должна появляться, но
        #    падать из-за неё ограничитель не имеет права.
        overflow = len(self._hits) - self.max_keys
        if overflow > 0:
            oldest = sorted(
                self._hits, key=lambda k: self._hits[k][-1] if self._hits[k] else 0.0
            )[:overflow]
            for key in oldest:
                del self._hits[key]

    def reset(self) -> None:
        """Полный сброс — нужен тестам, чтобы они не влияли друг на друга."""
        with self._lock:
            self._hits.clear()


def create_limiter() -> SlidingWindowLimiter:
    return SlidingWindowLimiter(
        limit=_env_int("RATE_LIMIT_REQUESTS", DEFAULT_RATE_LIMIT_REQUESTS),
        window_seconds=_env_int("RATE_LIMIT_WINDOW_SECONDS", DEFAULT_RATE_LIMIT_WINDOW_SECONDS),
    )
