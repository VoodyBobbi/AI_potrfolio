"""
Тесты резервного (без LLM) механизма ответов по базе знаний.

Проверяют универсальность: синонимы и разговорные формулировки, опечатки,
порядок слов, уточняющие вопросы, неизвестные темы и следование за историей
диалога. Внешние API не используются.
"""

import pytest


def _corpus_and_telegram():
    from backend import app
    from backend.fallback import corpus_for_collection

    corpus = corpus_for_collection(app.collection)
    assert corpus is not None
    return corpus, app.IVAN_TELEGRAM


def _ask(query, history=None):
    from backend.fallback import fallback_result

    corpus, telegram = _corpus_and_telegram()
    answer, context = fallback_result(
        query, [], history=history, corpus=corpus, ivan_telegram=telegram
    )
    return answer, context, telegram


def _find_doc(corpus, prefix):
    for doc in corpus.docs:
        if doc.question.startswith(prefix):
            return doc
    raise AssertionError(f"Документ не найден: {prefix}")


# ---------------------------------------------------------------------------
# Синонимы, сленг и разговорные формулировки
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "phrase",
    [
        "чё по чём",
        "во сколько обойдётся",
        "сколько берёшь",
        "что по деньгам",
        "какие расценки",
        "скок стоит",
        "почём бот",
    ],
)
def test_разговорные_формулировки_о_стоимости(phrase):
    answer, _, telegram = _ask(phrase)
    assert telegram not in answer
    # Либо сразу готовый ответ с ценами, либо короткий уточняющий вопрос,
    # который тоже спрашивает про стоимость, а не про случайную тему.
    assert ("руб" in answer) or ("Сколько стоит" in answer)


def test_конкретный_вопрос_о_цене_бота_даёт_ответ_с_ценами():
    answer, _, telegram = _ask("Сколько стоит разработка Telegram-бота?")
    assert telegram not in answer
    assert "руб" in answer
    assert "50 000" in answer


@pytest.mark.parametrize(
    "phrase",
    [
        "Какой стек технологий использует Иван?",
        "Иван какой стек использует",
        "Что за технологии у Ивана",
        "какой у тебя стек?",
    ],
)
def test_разные_формулировки_о_стеке(phrase):
    answer, _, telegram = _ask(phrase)
    assert telegram not in answer
    assert "FastAPI" in answer


# ---------------------------------------------------------------------------
# Опечатки и пропущенные буквы
# ---------------------------------------------------------------------------
def test_опечатки_понимаются_по_контексту():
    answer, _, telegram = _ask("Сколько стоти разработка телеграм бота?")
    assert telegram not in answer
    assert "руб" in answer

    answer2, _, telegram2 = _ask("Какйо стек технолгий использует Иван?")
    assert telegram2 not in answer2
    assert "FastAPI" in answer2


# ---------------------------------------------------------------------------
# Неизвестные вопросы и неоднозначность
# ---------------------------------------------------------------------------
def test_неизвестный_вопрос_ведёт_в_telegram():
    answer, _, telegram = _ask("Какая сегодня погода в Антарктиде?")
    assert telegram in answer
    assert "не знаю" not in answer.lower()

    answer2, _, telegram2 = _ask("Как приготовить борщ?")
    assert telegram2 in answer2


def test_неоднозначный_вопрос_задаёт_уточнение():
    answer, _, telegram = _ask("сколько стоит")
    assert answer.startswith("Уточните")
    assert "Сколько стоит" in answer
    assert telegram not in answer


# ---------------------------------------------------------------------------
# История диалога
# ---------------------------------------------------------------------------
def _history_for(doc):
    return [
        {"role": "user", "content": doc.question},
        {"role": "assistant", "content": doc.answer},
    ]


def test_продолжение_диалога_учитывает_предыдущую_тему():
    corpus, telegram = _corpus_and_telegram()
    hosting = _find_doc(corpus, "Какой хостинг")
    history = _history_for(hosting)

    for followup in ("расскажи подробнее", "не понял", "можно проще", "повтори"):
        answer, _, _ = _ask(followup, history=history)
        assert "VPS" in answer, f"{followup!r}: {answer!r}"


def test_короткий_вопрос_о_сроках_отвечает_по_своей_теме():
    corpus, _ = _corpus_and_telegram()
    hosting = _find_doc(corpus, "Какой хостинг")
    answer, _, _ = _ask("а сроки?", history=_history_for(hosting))
    assert "5-7" in answer


def test_короткое_уточнение_о_боте_остаётся_в_контексте_цены_бота():
    corpus, _ = _corpus_and_telegram()
    price_bot = _find_doc(corpus, "Сколько стоит разработка Telegram-бота")
    answer, _, _ = _ask("а бот?", history=_history_for(price_bot))
    assert "50 000" in answer or "руб" in answer
