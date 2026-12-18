"""
Резервный (без LLM) механизм ответов по существующей базе знаний.

Используется ТОЛЬКО когда GigaChat не настроен или недоступен. Основной
генеративный путь, системный промпт, RAG-индекс, ChromaDB и база знаний не
меняются: здесь только выбор наиболее подходящего готового ответа.

Алгоритм лёгкий, без внешних зависимостей и без моделей:
  1. нормализация текста (регистр, ё→е, токенизация);
  2. исправление опечаток по словарю слов базы знаний (Левенштейн/Damerau);
  3. лёгкое стеммирование русских/английских словоформ;
  4. расширение запроса концептами из редактируемого data/synonyms.json;
  5. скоринг каждого документа базы знаний (вес токенов с IDF, совпадение
     концептов в вопросе/ответе, покрытие запроса, бонус за точное совпадение);
  6. учёт предыдущих сообщений сессии для коротких уточнений и продолжений;
  7. порог уверенности: хороший ответ / короткий уточняющий вопрос /
     перевод к Ивану в Telegram.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SYNONYMS_PATH = os.path.join(BASE_DIR, "data", "synonyms.json")

TOKEN_RE = re.compile(r"[0-9a-zа-я]+")

# Служебные слова, не несущие смысла для поиска по базе знаний.
# Сами концепты (приветствие, прощание, благодарность) извлекаются из
# исходного текста до удаления служебных слов.
STOPWORDS: Set[str] = {
    "и", "в", "во", "на", "с", "со", "к", "ко", "по", "про", "для", "из",
    "от", "до", "за", "под", "над", "о", "об", "обо", "у", "не", "ни", "но",
    "а", "или", "либо", "то", "это", "этот", "эта", "эти", "тот", "та", "те",
    "такой", "такая", "такое", "такие", "какой", "какая", "какое", "какие",
    "каком", "какую", "каких", "каким", "какими", "какого", "какому",
    "как", "что", "чем", "чему", "кто", "кого", "кому", "где", "куда",
    "откуда", "когда", "сколько", "ли", "же", "бы", "быть", "есть", "меня",
    "мне", "мной", "я", "ты", "вы", "вас", "вам", "вами", "мы", "нас", "нам",
    "он", "она", "оно", "они", "его", "ее", "их", "им", "ему", "ей", "ней",
    "нему", "свой", "своя", "свое", "свои", "весь", "вся", "все", "всех",
    "можешь", "можете", "можно", "нужно", "нужна", "нужен", "нужны", "надо", "хочу", "хотел", "хотела",
    "хотелось", "если", "тоже", "также", "только", "уже", "еще", "вот",
    "так", "там", "тут", "здесь", "дай", "дайте", "да", "ага", "ок", "окей",
    "хорошо", "понятно", "ладно", "давай", "конечно", "угу", "ясно", "нет",
    "пожалуйста", "узнать", "интересует", "хотелось", "уточни", "уточните",
    "поясни", "поясните", "объясни", "объясните", "повтори", "повторите",
    "ваш", "ваша", "ваше", "ваши", "чего", "нибудь", "какие-нибудь", "вообще",
    "себе", "собой", "тобой", "тобою", "твой", "твоя", "твое", "твои", "тебе",
    "тебя", "те", "который", "которая", "которое", "которые", "которых",
    "почему", "зачем",
}

# Слова, которые встречаются почти в каждом документе и не должны
# перевешивать редкие смысловые слова.
GENERIC_ENTITY_WORDS: Set[str] = {"иван", "паро", "ивана", "ивану", "иваном", "иване"}

# Концепты-«обёртки»: они описывают, как задан вопрос (о себе, об опыте,
# почему выбрать), но не являются предметом, который обязан быть в каждом
# документе. Например, «опыт с Kubernetes» — предмет здесь Kubernetes, а
# «опыт» лишь уточняет, что спрашивают о владении технологией.
SOFT_CONCEPTS: Set[str] = {
    "greeting", "farewell", "thanks", "about", "experience_path",
    "why_hire", "order_support",
}

# Вопросительные слова: сообщение только из них («а сколько?», «а когда?»)
# трактуем как уточнение к предыдущей теме разговора.
QUESTION_WORDS: Set[str] = {
    "сколько", "когда", "как", "какой", "какая", "какое", "какие", "что",
    "чем", "где", "куда", "откуда", "кто", "почему", "зачем", "чей", "чья",
    "каков", "какова", "каково", "каковы",
}

RU_SUFFIXES = sorted(
    [
        "иями", "ями", "ами", "ией", "иям", "ием", "иях", "ешься", "ишься",
        "етесь", "итесь", "аться", "яться", "иться", "еться", "уться", "ыться",
        "ется", "ются", "уется", "уются", "уешь", "уете", "уем", "уют", "ия",
        "ие", "ию", "ого", "его", "ому", "ему", "ыми", "ими", "ой", "ей", "ый",
        "ий", "ая", "яя", "ое", "ее", "ые", "ых", "их", "ым", "им", "ом", "ем",
        "ам", "ям", "ах", "ях", "ую", "юю", "ать", "ять", "ить", "еть", "уть",
        "ыть", "ает", "яет", "ует", "еет", "ают", "яют", "ешь", "ишь", "ете",
        "ите", "ут", "ют", "ат", "ят", "ала", "яла", "ила", "ела", "али",
        "яли", "или", "ели", "ал", "ял", "ил", "ел", "ла", "ло", "ли", "ов",
        "ев", "ам", "ям", "а", "я", "ы", "и", "у", "ю", "е", "о", "ь", "й",
    ],
    key=len,
    reverse=True,
)


def normalize_text(text: str) -> str:
    return (text or "").lower().replace("ё", "е")


def tokenize(text: str) -> List[str]:
    return TOKEN_RE.findall(normalize_text(text))


def stem(token: str) -> str:
    """Очень лёгкий стеммер: срезает типичные окончания русского языка."""
    if len(token) <= 3:
        return token
    if token.isascii():
        if token.endswith("s") and not token.endswith("ss") and len(token) > 3:
            return token[:-1]
        return token
    result = token
    for _ in range(3):
        for suffix in RU_SUFFIXES:
            if result.endswith(suffix) and len(result) - len(suffix) >= 3:
                result = result[: -len(suffix)]
                break
        else:
            break
    return result


GENERIC_ENTITY_STEMS: Set[str] = {stem(w) for w in GENERIC_ENTITY_WORDS}


def _damerau_levenshtein(a: str, b: str, max_distance: int = 2) -> int:
    """Расстояние редактирования с ранним выходом (для исправления опечаток)."""
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > max_distance:
        return max_distance + 1
    prev2: List[int] = []
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        row_min = cur[0]
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if (
                i > 1
                and j > 1
                and a[i - 1] == b[j - 2]
                and a[i - 2] == b[j - 1]
            ):
                cur[j] = min(cur[j], prev2[j - 2] + 1)
            if cur[j] < row_min:
                row_min = cur[j]
        if row_min > max_distance:
            return max_distance + 1
        prev2, prev = prev, cur
    return prev[lb]


@dataclass
class Lexicon:
    phrase_concepts: List[Tuple[Tuple[str, ...], str]] = field(default_factory=list)
    phrase_stem_concepts: List[Tuple[Tuple[str, ...], str]] = field(default_factory=list)
    token_concepts: Dict[str, Set[str]] = field(default_factory=dict)
    stem_concepts: Dict[str, Set[str]] = field(default_factory=dict)
    question_intents: Dict[str, Set[str]] = field(default_factory=dict)
    followup_more: List[Tuple[str, ...]] = field(default_factory=list)
    followup_simplify: List[Tuple[str, ...]] = field(default_factory=list)
    followup_affirm: List[Tuple[str, ...]] = field(default_factory=list)
    followup_repeat: List[Tuple[str, ...]] = field(default_factory=list)
    followup_about_topic: List[Tuple[str, ...]] = field(default_factory=list)
    followup_wrong_topic: List[Tuple[str, ...]] = field(default_factory=list)
    fillers: Set[str] = field(default_factory=set)


def _phrase_tokens(phrase: str) -> Tuple[str, ...]:
    return tuple(tokenize(phrase))


def load_lexicon(path: str = SYNONYMS_PATH) -> Lexicon:
    lexicon = Lexicon()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return lexicon

    for concept in data.get("concepts", []):
        cid = str(concept.get("id", "")).strip()
        if not cid:
            continue
        for term in concept.get("terms", []):
            toks = _phrase_tokens(str(term))
            if not toks:
                continue
            if len(toks) == 1:
                tok = toks[0]
                lexicon.token_concepts.setdefault(tok, set()).add(cid)
                lexicon.stem_concepts.setdefault(stem(tok), set()).add(cid)
            else:
                lexicon.phrase_concepts.append((toks, cid))
                lexicon.phrase_stem_concepts.append(
                    (tuple(stem(t) for t in toks), cid)
                )

    for key, attr in (
        ("followup_more", "followup_more"),
        ("followup_simplify", "followup_simplify"),
        ("followup_affirm", "followup_affirm"),
        ("followup_repeat", "followup_repeat"),
        ("followup_about_topic", "followup_about_topic"),
        ("followup_wrong_topic", "followup_wrong_topic"),
    ):
        for phrase in data.get(key, []):
            toks = _phrase_tokens(str(phrase))
            if toks:
                setattr(lexicon, attr, getattr(lexicon, attr) + [toks])

    for intention, concept_ids in (data.get("question_intents") or {}).items():
        for tok in _phrase_tokens(str(intention)):
            lexicon.question_intents.setdefault(tok, set()).update(
                str(c) for c in (concept_ids or [])
            )

    for filler in data.get("fillers", []):
        for tok in _phrase_tokens(str(filler)):
            lexicon.fillers.add(tok)
    return lexicon


_LEXICON: Optional[Lexicon] = None


def get_lexicon() -> Lexicon:
    global _LEXICON
    if _LEXICON is None:
        _LEXICON = load_lexicon()
    return _LEXICON


def _contains_subsequence(tokens: Sequence[str], phrase: Sequence[str]) -> bool:
    n = len(phrase)
    if n == 0 or n > len(tokens):
        return False
    for i in range(len(tokens) - n + 1):
        if tuple(tokens[i : i + n]) == tuple(phrase):
            return True
    return False


_STOPWORD_STEMS: Set[str] = {stem(w) for w in STOPWORDS}


def _phrase_matches(tokens: Sequence[str], phrase: Sequence[str]) -> bool:
    if _contains_subsequence(tokens, phrase):
        return True
    if len(phrase) >= 2 and any(t not in STOPWORDS for t in phrase):
        # Свободный порядок слов допускаем только для фраз с содержательным
        # словом; фразы из одних служебных («кто ты», «по чем») — строго
        # подряд, чтобы не ловить случайное сочетание слов.
        token_set = set(tokens)
        return all(t in token_set for t in phrase)
    return False


def _phrase_stems_match(
    stems_seq: Sequence[str], stems_set: Set[str], phrase_stems: Sequence[str]
) -> bool:
    if _contains_subsequence(stems_seq, phrase_stems):
        return True
    if len(phrase_stems) >= 2 and any(st not in _STOPWORD_STEMS for st in phrase_stems):
        return all(st in stems_set for st in phrase_stems)
    return False


def extract_concepts(tokens: Sequence[str], lexicon: Lexicon) -> Set[str]:
    concepts: Set[str] = set()
    stems_seq = [stem(t) for t in tokens]
    stems_set = set(stems_seq)
    for tok in tokens:
        # Служебные слова не должны через стемминг случайно попадать в
        # концепты (например, «почему» → «поч» не должно тянуть концепт цены).
        if tok in STOPWORDS or tok in GENERIC_ENTITY_WORDS:
            continue
        concepts.update(lexicon.token_concepts.get(tok, ()))
        concepts.update(lexicon.stem_concepts.get(stem(tok), ()))
    for phrase, cid in lexicon.phrase_concepts:
        if _phrase_matches(tokens, phrase):
            concepts.add(cid)
    for phrase_stems, cid in lexicon.phrase_stem_concepts:
        if _phrase_stems_match(stems_seq, stems_set, phrase_stems):
            concepts.add(cid)
    return concepts


def extract_lexical_tokens(tokens: Sequence[str], lexicon: Lexicon) -> Set[str]:
    """Токены запроса, которые сами являются частью распознанного концепта.

    Нужны, чтобы не требовать буквального присутствия синонима в тексте
    документа: «скок стоит» и «почём» уже сведены к концепту price.
    """
    lexical: Set[str] = set()
    stems_seq = [stem(t) for t in tokens]
    stems_set = set(stems_seq)
    for tok in tokens:
        if tok in STOPWORDS:
            continue
        if tok in lexicon.token_concepts or stem(tok) in lexicon.stem_concepts:
            lexical.add(tok)
    for phrase, _ in lexicon.phrase_concepts:
        if _phrase_matches(tokens, phrase):
            lexical.update(t for t in phrase if t not in STOPWORDS)
    for phrase_stems, _ in lexicon.phrase_stem_concepts:
        if _phrase_stems_match(stems_seq, stems_set, phrase_stems):
            for tok in tokens:
                if stem(tok) in phrase_stems:
                    lexical.add(tok)
    return lexical


@dataclass
class Doc:
    question: str
    answer: str
    source: str
    q_tokens: Set[str]
    q_stems: Set[str]
    a_stems: Set[str]
    q_concepts: Set[str]
    a_concepts: Set[str]
    q_bigrams: Set[Tuple[str, str]] = field(default_factory=set)


@dataclass
class Corpus:
    docs: List[Doc]
    vocab: Set[str]
    df: Dict[str, int]
    total_docs: int
    vocab_index: Dict[int, List[str]] = field(default_factory=dict)
    vocab_stems: Set[str] = field(default_factory=set)

    def idf(self, token_stem: str) -> float:
        df = self.df.get(token_stem, 0)
        if df == 0:
            # Слова вне базы знаний всё равно ни с чем не совпадут — не даём
            # им раздувать знаменатель покрытия запроса.
            return 0.5
        return 1.0 + math.log((self.total_docs + 1) / (df + 1))


def build_corpus(items: Sequence[Dict[str, Any]], lexicon: Optional[Lexicon] = None) -> Corpus:
    lexicon = lexicon or get_lexicon()
    docs: List[Doc] = []
    vocab: Set[str] = set()
    df: Dict[str, int] = {}
    for item in items:
        question = str(item.get("question", "") or "")
        answer = str(item.get("answer", "") or "")
        source = str(item.get("source", "") or "")
        q_toks = tokenize(question)
        a_toks = tokenize(answer)
        q_tokens = {t for t in q_toks if t not in STOPWORDS and len(t) > 1}
        q_stems = {stem(t) for t in q_tokens}
        a_stems = {stem(t) for t in a_toks if t not in STOPWORDS and len(t) > 1}
        q_concepts = extract_concepts(q_toks, lexicon)
        a_concepts = extract_concepts(a_toks, lexicon)
        q_bigrams = set(zip(q_toks, q_toks[1:]))
        docs.append(
            Doc(
                question=question,
                answer=answer,
                source=source,
                q_tokens=q_tokens,
                q_stems=q_stems,
                a_stems=a_stems,
                q_concepts=q_concepts,
                a_concepts=a_concepts,
                q_bigrams=q_bigrams,
            )
        )
        vocab.update(q_toks)
        vocab.update(a_toks)
        for st in q_stems | a_stems:
            df[st] = df.get(st, 0) + 1
    # Добавляем слова словаря синонимов в словарь исправления опечаток.
    for tok in lexicon.token_concepts:
        vocab.add(tok)
    for phrase, _ in lexicon.phrase_concepts:
        vocab.update(phrase)
    vocab_index: Dict[int, List[str]] = {}
    for word in vocab:
        if word:
            vocab_index.setdefault(len(word), []).append(word)
    vocab_stems = {stem(word) for word in vocab if word}
    return Corpus(
        docs=docs,
        vocab=vocab,
        df=df,
        total_docs=len(docs),
        vocab_index=vocab_index,
        vocab_stems=vocab_stems,
    )


_CORPUS_CACHE: Tuple[Any, Corpus] | None = None


def corpus_for_collection(collection: Any, lexicon: Optional[Lexicon] = None) -> Optional[Corpus]:
    """Корпус из ChromaDB (все документы базы знаний), с кэшем по объекту коллекции."""
    global _CORPUS_CACHE
    if collection is None:
        return None
    if _CORPUS_CACHE is not None and _CORPUS_CACHE[0] is collection:
        return _CORPUS_CACHE[1]
    try:
        data = collection.get(include=["metadatas"])
        metadatas = data.get("metadatas") or []
        corpus = build_corpus(metadatas, lexicon)
    except Exception:
        return None
    _CORPUS_CACHE = (collection, corpus)
    return corpus


def _correct_token(token: str, corpus: Corpus) -> str:
    if token in corpus.vocab or token in STOPWORDS or len(token) < 4:
        return token
    # Форма слова может отсутствовать в текстах буквально, но её основа
    # уже есть в базе (например, «хостинге» → «хостинг»).
    if stem(token) in corpus.vocab_stems:
        return token
    # Короткие слова исправляем только при одной ошибке; две ошибки —
    # лишь для длинных слов, чтобы не превращать незнакомое слово в
    # случайное слово из базы знаний. Первая буква должна совпадать:
    # иначе «газа» превратилось бы в «база» и увело тему в базы данных.
    max_distance = 2 if len(token) >= 9 else 1
    best = token
    best_score = max_distance + 1
    candidates: List[str] = []
    for length in range(len(token) - max_distance, len(token) + max_distance + 1):
        candidates.extend(corpus.vocab_index.get(length, ()))
    for candidate in candidates:
        if candidate == token:
            return token
        if candidate[0] != token[0]:
            continue
        dist = _damerau_levenshtein(token, candidate, max_distance)
        if dist < best_score:
            best_score = dist
            best = candidate
    return best if best_score <= max_distance else token


@dataclass
class QueryFeatures:
    raw_tokens: List[str]
    tokens: List[str]
    stems: List[str]
    concepts: Set[str]
    raw_bigrams: Set[Tuple[str, str]] = field(default_factory=set)
    lexical_tokens: Set[str] = field(default_factory=set)
    unknown_tokens: List[str] = field(default_factory=list)


def analyze_query(query: str, lexicon: Lexicon, corpus: Optional[Corpus]) -> QueryFeatures:
    raw = tokenize(query)
    concepts = extract_concepts(raw, lexicon)
    content = [t for t in raw if t not in STOPWORDS and t not in lexicon.fillers and len(t) > 1]
    lexical_tokens: Set[str] = set()
    unknown_tokens: List[str] = []
    if corpus is not None:
        content_flags = [
            (t not in STOPWORDS and t not in lexicon.fillers and len(t) > 1) for t in raw
        ]
        content_tokens = [t for t, is_content in zip(raw, content_flags) if is_content]
        corrected_raw = [_correct_token(t, corpus) for t in content_tokens]
        # Концепты ищем и в полной последовательности с исправленными
        # опечатками (чтобы фразы вида «сколько стоит» ловились, даже если
        # слово с опечаткой стояло рядом со служебным «сколько»).
        corrected_full: List[str] = []
        content_iter = iter(corrected_raw)
        for tok, is_content in zip(raw, content_flags):
            corrected_full.append(next(content_iter) if is_content else tok)
        concepts.update(extract_concepts(corrected_full, lexicon))
        lexical_tokens = extract_lexical_tokens(corrected_full, lexicon)
        corrected = [
            t
            for t in corrected_raw
            if t not in STOPWORDS and t not in lexicon.fillers and len(t) > 1
        ]
        for tok in corrected:
            if tok in GENERIC_ENTITY_WORDS or tok.isdigit():
                continue
            if tok not in corpus.vocab and stem(tok) not in corpus.vocab_stems:
                unknown_tokens.append(tok)
    else:
        corrected = content
    # Короткие уточнения-вопросы («а сколько?», «а когда?», «а где?») —
    # вопросительное слово подсказывает тему, если других слов нет.
    if not corrected:
        for tok in raw:
            concepts.update(lexicon.question_intents.get(tok, ()))
    stems = [stem(t) for t in corrected]
    if "библиотек" in stems and concepts:
        concepts.add("stack")
    # В вопросе о конкретном инструменте вводное «как работаете с ...»
    # не требует документа об этапах проекта или примерах работ.
    if "process" in concepts and extract_concepts(corrected, lexicon) - {"process", "examples"}:
        concepts -= {"process", "examples"} - extract_concepts(corrected, lexicon)
    raw_bigrams = set(zip(raw, raw[1:]))
    return QueryFeatures(
        raw_tokens=raw,
        tokens=corrected,
        stems=stems,
        concepts=concepts,
        raw_bigrams=raw_bigrams,
        lexical_tokens=lexical_tokens,
        unknown_tokens=unknown_tokens,
    )


@dataclass
class ScoredDoc:
    doc: Doc
    score: float
    coverage: float
    matched_features: Set[str] = field(default_factory=set)


def _feature_weight(feature: str, corpus: Corpus, base: float) -> float:
    stemmed = stem(feature)
    return base * corpus.idf(stemmed)


def score_doc(doc: Doc, features: QueryFeatures, corpus: Corpus, concept_boost: float = 1.0) -> ScoredDoc:
    matched: Set[str] = set()
    total_weight = 0.0
    matched_weight = 0.0
    score = 0.0

    for cid in features.concepts:
        w = 4.0 * concept_boost
        total_weight += w
        if cid in doc.q_concepts:
            score += w
            matched_weight += w
            matched.add("c:" + cid)
        elif cid in doc.a_concepts:
            score += w * 0.25
            matched_weight += w * 0.35
            matched.add("c:" + cid)

    seen_stems: Set[str] = set()
    for tok, st in zip(features.tokens, features.stems):
        if st in seen_stems:
            continue
        seen_stems.add(st)
        base = 1.0
        if tok in GENERIC_ENTITY_WORDS or st in {stem(w) for w in GENERIC_ENTITY_WORDS}:
            base = 0.35
        w = _feature_weight(tok, corpus, base)
        total_weight += w
        if tok in doc.q_tokens or st in doc.q_stems:
            score += w * 2.2
            matched_weight += w
            matched.add("t:" + st)
        elif st in doc.a_stems:
            score += w * 0.35
            matched_weight += w * 0.55
            matched.add("t:" + st)

    # Бонус за пересечение основ с текстом вопроса документа.
    q_stems = set(features.stems)
    if q_stems and doc.q_stems:
        inter = len(q_stems & doc.q_stems)
        if inter:
            score += 3.0 * inter / max(1, len(q_stems))

    # Бонус за совпадение пар соседних слов (порядок слов и устойчивые фразы).
    if features.raw_bigrams and doc.q_bigrams:
        bigram_inter = len(features.raw_bigrams & doc.q_bigrams)
        if bigram_inter:
            score += 1.2 * bigram_inter
            matched.add("b:" + str(bigram_inter))

    # Точное (после нормализации) совпадение вопроса с запросом.
    norm_query = " ".join(features.raw_tokens)
    norm_question = " ".join(tokenize(doc.question))
    if norm_query and norm_query == norm_question:
        score += 12.0
        matched_weight = total_weight

    coverage = (matched_weight / total_weight) if total_weight > 0 else 0.0
    return ScoredDoc(doc=doc, score=score, coverage=coverage, matched_features=matched)


def rank_docs(query: str, docs: Sequence[Doc], corpus: Corpus, lexicon: Lexicon) -> List[ScoredDoc]:
    features = analyze_query(query, lexicon, corpus)
    if not features.tokens and not features.concepts:
        return []
    ranked = [score_doc(doc, features, corpus) for doc in docs]
    ranked.sort(key=lambda sd: sd.score, reverse=True)
    return [sd for sd in ranked if sd.score > 0]


# ---------------------------------------------------------------------------
# Ответы без совпадения / уточнения / продолжения диалога
# ---------------------------------------------------------------------------
def telegram_answer(ivan_telegram: str) -> str:
    return (
        "Чтобы дать точный ответ, лучше обсудить этот вопрос непосредственно с Иваном. "
        f"Напишите ему в Telegram — {ivan_telegram} — он оперативно ответит."
    )


def clarification_answer(top: Sequence[ScoredDoc]) -> str:
    topics = []
    for sd in top[:2]:
        q = sd.doc.question.strip().rstrip("?!.").strip()
        if q and q not in topics:
            topics.append(q)
    if len(topics) >= 2:
        return (
            "Уточните, пожалуйста, что именно вас интересует: "
            f"«{topics[0]}» или «{topics[1]}»?"
        )
    if topics:
        return f"Уточните, пожалуйста, что именно вас интересует: «{topics[0]}»?"
    return "Уточните, пожалуйста, что именно вас интересует?"


def _is_followup(query: str, lexicon: Lexicon) -> Optional[str]:
    """True-подобный результат только для сообщения-продолжения без новой темы.

    «расскажи подробнее» — продолжение; «расскажи подробнее про хостинг» —
    новый вопрос (в нём есть содержательное слово «хостинг»), его разбираем
    обычным поиском.
    """
    tokens = tokenize(query)
    if not tokens:
        return None
    for kind, phrases in (
        ("about_topic", lexicon.followup_about_topic),
        ("wrong_topic", lexicon.followup_wrong_topic),
        ("simplify", lexicon.followup_simplify),
        ("repeat", lexicon.followup_repeat),
        ("more", lexicon.followup_more),
        ("affirm", lexicon.followup_affirm),
    ):
        for phrase in phrases:
            if not _contains_subsequence(tokens, phrase):
                continue
            remaining = [
                t
                for t in tokens
                if t not in STOPWORDS and t not in lexicon.fillers and t not in phrase
            ]
            if not remaining:
                return kind
    return None


def _is_bare_tell(query: str, lexicon: Lexicon) -> bool:
    tokens = tokenize(query)
    if not any(t in {"расскажи", "расскажите", "скажи", "скажите"} for t in tokens):
        return False
    remaining = [t for t in tokens if t not in STOPWORDS and t not in lexicon.fillers]
    return not remaining


def _asks_next_step(query: str) -> bool:
    tokens = tokenize(query)
    return any(t in {"дальше", "потом", "следующий", "следующем", "дальнейший"} for t in tokens)


def _asks_specifics(query: str) -> bool:
    tokens = tokenize(query)
    return any(t.startswith("конкретн") for t in tokens)


def _clean_topic(doc: Doc) -> str:
    return doc.question.strip().rstrip("?!.").strip()


def _topic_context(doc: Doc, top_k: int) -> List[Dict[str, Any]]:
    return [{"question": doc.question, "answer": doc.answer, "source": doc.source}][:top_k]


def _shorten_answer(answer: str) -> str:
    """Короткая версия готового ответа для «можно проще?» / «не понял».

    Ничего не сочиняет: берёт первое предложение существующего ответа.
    Если ответ уже короткий (одно предложение) — возвращает его целиком.
    """
    text = (answer or "").strip()
    if not text:
        return text
    match = re.search(r"[.!?](?=\s|$)", text)
    if match and match.end() < len(text):
        first = text[: match.end()].strip()
        if len(first) >= 20:
            return first
    return text


def _previous_topic(
    history: Optional[Sequence[Dict[str, str]]],
    docs: Sequence[Doc],
    corpus: Corpus,
    lexicon: Lexicon,
) -> Optional[ScoredDoc]:
    if not history:
        return None
    # 1) Если последний ответ ассистента — готовый ответ из базы (в т.ч.
    #    с префиксом «Подробнее по теме ...») — берём именно его документ.
    #    Это корректно и для цепочки продолжений: «расскажи подробнее» →
    #    «а ещё?» остаётся на той же теме.
    user_messages: List[str] = []
    for item in reversed(history):
        role = item.get("role")
        content = (item.get("content") or "").strip()
        if role == "assistant" and content:
            for doc in docs:
                doc_answer = doc.answer.strip()
                if not doc_answer:
                    continue
                if content == doc_answer or content.endswith(doc_answer):
                    return ScoredDoc(doc=doc, score=1.0, coverage=1.0)
        elif role == "user" and content:
            user_messages.append(content)
    # 2) Иначе тема определяется по последнему вопросу пользователя,
    #    который вообще что-то находит в базе.
    for text in user_messages:
        ranked = rank_docs(text, docs, corpus, lexicon)
        if ranked:
            return ranked[0]
    return None


MIN_SCORE = 2.2
MIN_COVERAGE = 0.30
CLARIFY_RATIO = 0.72


def _doc_covers_concepts(doc: Doc, concepts: Set[str]) -> bool:
    """Все значимые концепты запроса должны быть у документа (в вопросе или ответе)."""
    return all(cid in doc.q_concepts or cid in doc.a_concepts for cid in concepts)


def _doc_covers_query_tokens(doc: Doc, features: QueryFeatures) -> bool:
    """Содержательные слова запроса (не синонимы и не общие слова) должны быть
    в документе. Это не даёт ответить про разработку на вопрос про ремонт
    автомобиля только из-за совпавшего слова «сколько»/«стоит»."""
    for tok, st in zip(features.tokens, features.stems):
        if tok in GENERIC_ENTITY_WORDS or st in GENERIC_ENTITY_STEMS:
            continue
        if tok in features.lexical_tokens:
            continue
        if tok in doc.q_tokens or st in doc.q_stems or st in doc.a_stems:
            continue
        return False
    return True


def fallback_result(
    query: str,
    similar_items: Sequence[Dict[str, Any]],
    *,
    history: Optional[Sequence[Dict[str, str]]] = None,
    corpus: Optional[Corpus] = None,
    ivan_telegram: str,
    top_k: int = 3,
) -> Tuple[str, List[Dict[str, Any]]]:
    """Возвращает (текст_ответа, список_контекста_для_ответа_клиенту)."""
    lexicon = get_lexicon()
    items = list(similar_items or [])
    if corpus is None:
        corpus = build_corpus(items, lexicon)

    if not corpus.docs:
        return telegram_answer(ivan_telegram), items

    # 1. Продолжения диалога («расскажи подробнее», «не понял», «а сроки?»).
    followup_kind = _is_followup(query, lexicon)
    prev_topic = _previous_topic(history, corpus.docs, corpus, lexicon) if history else None

    if followup_kind == "affirm":
        if history:
            return "Хорошо! Если появятся ещё вопросы — спрашивайте.", items[:top_k]
        return telegram_answer(ivan_telegram), items

    if followup_kind == "about_topic":
        if prev_topic is not None:
            doc = prev_topic.doc
            topic = _clean_topic(doc)
            short = _shorten_answer(doc.answer)
            return (
                f"Речь идёт о теме «{topic}». Если коротко: {short}\n"
                "Могу пояснить подробнее — уточните, что именно непонятно.",
                _topic_context(doc, top_k),
            )
        return (
            "Уточните, пожалуйста, о чём вы хотите узнать? Могу рассказать о стеке, "
            "опыте, проектах, ценах, сроках и условиях работы.",
            items[:top_k],
        )

    if followup_kind == "wrong_topic":
        if prev_topic is not None:
            topic = _clean_topic(prev_topic.doc)
            return (
                f"Понял, давайте уточним. Предыдущий ответ был о теме «{topic}». "
                "Что именно вы хотели узнать? Если вопрос не о работе Ивана — "
                f"напишите ему напрямую: {ivan_telegram}.",
                items[:top_k],
            )
        return (
            "Уточните, пожалуйста, какой вопрос вас интересует. Если он не о работе "
            f"Ивана — напишите Ивану: {ivan_telegram}.",
            items[:top_k],
        )

    if followup_kind in ("repeat", "more", "simplify"):
        if prev_topic is not None:
            doc = prev_topic.doc
            topic = _clean_topic(doc)
            if followup_kind == "repeat":
                answer_text = f"Повторяю по теме «{topic}»:\n{doc.answer}"
            elif followup_kind == "simplify":
                short = _shorten_answer(doc.answer)
                answer_text = (
                    f"Проще говоря: {short}\n"
                    "Если всё ещё непонятно — уточните, что именно пояснить."
                )
            elif _is_bare_tell(query, lexicon):
                answer_text = (
                    f"Уточните, пожалуйста, что именно рассказать: подробнее по теме "
                    f"«{topic}» или о другом направлении?"
                )
            elif _asks_next_step(query):
                answer_text = (
                    f"По теме «{topic}»: {doc.answer}\n"
                    f"Если речь о следующем шаге — напишите Ивану: {ivan_telegram}."
                )
            elif _asks_specifics(query):
                answer_text = (
                    f"Конкретнее по теме «{topic}»:\n{doc.answer}\n"
                    "Если нужна конкретика сверх этого — уточните вопрос или напишите "
                    f"Ивану: {ivan_telegram}."
                )
            else:
                answer_text = f"Подробнее по теме «{topic}»:\n{doc.answer}"
            return answer_text, _topic_context(doc, top_k)
        if followup_kind == "more" and _is_bare_tell(query, lexicon):
            return (
                "Расскажите, что именно вас интересует: стек, опыт, проекты, цены, "
                "сроки или условия работы.",
                items[:top_k],
            )
        if followup_kind == "simplify":
            return (
                "Уточните, пожалуйста, что именно нужно объяснить — предыдущего ответа пока нет.",
                items[:top_k],
            )
        if followup_kind == "repeat":
            return (
                "Уточните, пожалуйста, что повторить — предыдущего ответа пока нет.",
                items[:top_k],
            )
        return "Уточните, пожалуйста, по какой теме рассказать подробнее.", items[:top_k]

    features = analyze_query(query, lexicon, corpus)

    # Незнакомые содержательные слова — почти наверняка вопрос не по базе
    # знаний («ремонт автомобиля», «цена на газ»). Не подгоняем его под
    # единственное совпавшее слово вроде «цена» или «сколько».
    if features.unknown_tokens:
        return telegram_answer(ivan_telegram), items

    # Сообщение без содержательных слов («а сколько?», «а когда?»).
    # С историей: если предыдущая тема отвечает на этот тип вопроса —
    # отвечаем по ней. Иначе (или без истории) — ищем по теме, которую
    # подсказывает вопросительное слово (question_intents), обычный поиск
    # выберет документ или задаст уточнение.
    if not features.tokens:
        intent_concepts: Set[str] = set()
        for tok in features.raw_tokens:
            intent_concepts.update(lexicon.question_intents.get(tok, ()))
        if prev_topic is not None and (
            not intent_concepts or (prev_topic.doc.q_concepts & intent_concepts)
        ):
            doc = prev_topic.doc
            context = [{"question": doc.question, "answer": doc.answer, "source": doc.source}][:top_k]
            return doc.answer, context
        if not features.concepts:
            if prev_topic is not None and any(t in QUESTION_WORDS for t in features.raw_tokens):
                return clarification_answer([prev_topic]), items[:top_k]
            return telegram_answer(ivan_telegram), items

    ranked = rank_docs(query, corpus.docs, corpus, lexicon)

    # Слишком короткий нераспознанный запрос («привнт», «абвгд»): одно слово
    # без совпадения с концептом, которое не удалось найти в словаре.
    if (
        len(features.tokens) == 1
        and not features.concepts
        and features.tokens[0] not in (corpus.vocab)
    ):
        return telegram_answer(ivan_telegram), items

    # Короткое сообщение с историей: если предыдущая тема связана со словами
    # запроса («а бот?» после разговора о стоимости бота), она приоритетнее.
    short_followup = len(features.tokens) <= 2 and bool(history)
    context_boosted = False
    if short_followup and prev_topic is not None:
        prev_doc = prev_topic.doc
        related = bool(prev_doc.q_concepts & features.concepts) or bool(
            prev_doc.q_stems & set(features.stems)
        )
        if related:
            existing = next(
                (sd for sd in ranked if sd.doc is prev_doc), None
            )
            if existing is not None:
                existing.score += 8.0
                ranked.sort(key=lambda sd: sd.score, reverse=True)
            else:
                ranked.insert(
                    0, ScoredDoc(doc=prev_doc, score=MIN_SCORE + 8.0, coverage=1.0)
                )
            context_boosted = True

    if not ranked:
        return telegram_answer(ivan_telegram), items

    # Одновременно учитываем намерение и предмет вопроса: документ должен
    # покрывать значимые концепты запроса и его содержательные слова, а не
    # просто совпасть одним общим словом.
    required_concepts = features.concepts - SOFT_CONCEPTS
    candidates = [
        sd
        for sd in ranked
        if (not required_concepts or _doc_covers_concepts(sd.doc, required_concepts))
        and _doc_covers_query_tokens(sd.doc, features)
    ]
    if not candidates:
        return telegram_answer(ivan_telegram), items

    if required_concepts and not context_boosted:
        # Прямой вопрос FAQ о предмете важнее упоминания в смежной теме.
        candidates.sort(
            key=lambda sd: (
                sd.score >= MIN_SCORE,
                sd.doc.q_concepts == required_concepts,
                required_concepts <= sd.doc.q_concepts,
            ),
            reverse=True,
        )
    best = candidates[0]
    if best.score < MIN_SCORE:
        return telegram_answer(ivan_telegram), items
    if best.coverage < MIN_COVERAGE and len(features.tokens) >= 3:
        return telegram_answer(ivan_telegram), items

    # 2. Неоднозначность: если два документа подтверждаются одними и теми же
    # признаками запроса и почти одинаково («сколько стоит» → и бот, и
    # backend), но у обоих есть «свои» темы, которых запрос не называет —
    # задаём короткий уточняющий вопрос. Если один из документов — более
    # общий вариант той же темы (его лишние концепты — подмножество лишних
    # концептов другого), отвечаем по нему. Так общий вопрос «какой стек?»
    # получает общий ответ, а «какой AI/LLM-стек?» — специализированный.
    if len(candidates) >= 2 and not context_boosted:
        second = candidates[1]
        if (
            second.score >= MIN_SCORE
            and second.score >= best.score * CLARIFY_RATIO
            and second.doc.question.strip() != best.doc.question.strip()
            and best.doc.source == second.doc.source
            and best.matched_features == second.matched_features
            and (required_concepts <= best.doc.q_concepts)
            == (required_concepts <= second.doc.q_concepts)
        ):
            extra_best = best.doc.q_concepts - features.concepts
            extra_second = second.doc.q_concepts - features.concepts
            if extra_best <= extra_second:
                # лучший документ — более общий (или такой же)
                pass
            elif extra_second <= extra_best:
                # второй документ — более общий вариант темы
                best = second
            else:
                # обе темы «дополняют» запрос своими темами одинаково —
                # уточняем, а не выбираем случайно
                return clarification_answer([best, second]), items[:top_k]

    doc = best.doc
    answer_item = {"question": doc.question, "answer": doc.answer, "source": doc.source}
    # Контекст: выбранный документ первым + остальные кандидаты до top_k.
    result_context: List[Dict[str, Any]] = [answer_item]
    for item in items:
        if len(result_context) >= max(1, top_k):
            break
        if item.get("answer") != doc.answer or item.get("question") != doc.question:
            result_context.append(item)
    return doc.answer, result_context
