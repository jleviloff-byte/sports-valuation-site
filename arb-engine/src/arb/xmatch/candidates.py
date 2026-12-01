"""Candidate cross-venue pairs: TF-IDF text similarity + named entities/numbers + dates.

Each market's text is its event title, outcome label and question. Pairs are only formed
within compatible categories, and score = 0.55 x cosine + 0.30 x entity/number overlap
+ 0.15 x settlement-date proximity. Candidates with score >= MIN_SCORE (top 3 per market)
go to the rules diff.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime

from arb.xmatch.rules import NUM, num_value

STOP = set(
    [
        "a",
        "an",
        "the",
        "of",
        "to",
        "in",
        "on",
        "for",
        "by",
        "at",
        "be",
        "will",
        "is",
        "are",
        "was",
        "were",
        "and",
        "or",
        "not",
        "no",
        "yes",
        "if",
        "than",
        "then",
        "this",
        "that",
        "these",
        "those",
        "with",
        "from",
        "as",
        "before",
        "after",
        "during",
        "between",
        "who",
        "what",
        "which",
        "when",
        "how",
        "does",
        "do",
        "did",
        "any",
        "all",
        "each",
        "more",
        "less",
        "most",
        "least",
        "much",
        "many",
        "market",
        "resolve",
        "resolves",
        "resolved",
        "contract",
        "question",
        "price",
        "end",
        "2025",
        "2026",
        "2027",
        "2028",
        "2029",
        "2030",
        "per",
        "its",
        "it",
        "new",
        "us",
    ]
)
TOKEN = re.compile(r"[a-z0-9][a-z0-9.'&-]*")
ENTITY = re.compile(r"\b([A-Z][a-zA-Z.&'-]+(?:\s+[A-Z][a-zA-Z.&'-]+)*)\b")
MIN_SCORE = 0.45
COMPATIBLE = {
    ("finance", "crypto"),
    ("economics", "finance"),
    ("politics", "economics"),
    ("culture", "other"),
    ("politics", "other"),
}


@dataclass
class Doc:
    venue: str
    market_id: str
    category: str
    text: str
    settle: datetime | None
    tokens: Counter
    entities: set[str]
    numbers: set[float]


def _numbers(text: str) -> set[float]:
    out = set()
    for m in re.finditer(NUM, text, re.I):
        raw = m.group(1)
        if re.fullmatch(r"20\d\d", raw.replace(",", "")):
            continue
        try:
            v = num_value(raw, m.group(2))
        except ValueError:
            continue
        if m.group(2) or "$" in m.group(0) or v >= 10 or "." in raw:
            out.add(round(v, 4))
    return out


def make_doc(venue, market_id, category, title, outcome, question, settle) -> Doc:
    text = " ".join(x for x in (title, outcome, question) if x)
    toks = Counter(t.strip(".'-") for t in TOKEN.findall(text.lower()))
    toks = Counter({t: c for t, c in toks.items() if t and t not in STOP and len(t) > 1})
    ents = {e.lower() for e in ENTITY.findall(text) if e.lower() not in STOP and len(e) > 2}
    return Doc(venue, market_id, category, text, settle, toks, ents, _numbers(text))


def compatible(a: str, b: str) -> bool:
    return a == b or (a, b) in COMPATIBLE or (b, a) in COMPATIBLE


def _date_score(a: datetime | None, b: datetime | None) -> float:
    if a is None or b is None:
        return 0.3
    days = abs((a - b).total_seconds()) / 86400
    if days <= 2:
        return 1.0
    if days <= 10:
        return 0.6
    if days <= 45:
        return 0.3
    return 0.0


def candidate_pairs(
    left: list[Doc], right: list[Doc], top_k: int = 3, min_score: float = MIN_SCORE
) -> list[tuple[Doc, Doc, float, dict]]:
    """For each doc in `left`, the best `top_k` docs in `right` above `min_score`."""
    n = len(right) or 1
    df: Counter = Counter()
    for d in right:
        df.update(d.tokens.keys())
    idf = {t: math.log((n + 1) / (c + 1)) + 1.0 for t, c in df.items()}
    index: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(right):
        for t in d.tokens:
            if df[t] <= max(50, n // 50):  # skip tokens too common to discriminate
                index[t].append(i)

    def vec(d: Doc) -> dict[str, float]:
        v = {t: c * idf.get(t, math.log(n + 1) + 1.0) for t, c in d.tokens.items()}
        norm = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {t: x / norm for t, x in v.items()}

    rvecs = [vec(d) for d in right]
    out = []
    for a in left:
        va = vec(a)
        hits: Counter = Counter()
        for t in a.tokens:
            for i in index.get(t, ()):
                hits[i] += 1
        scored = []
        for i, shared in hits.items():
            if shared < 2:
                continue
            b = right[i]
            if not compatible(a.category, b.category):
                continue
            cos = sum(w * rvecs[i].get(t, 0.0) for t, w in va.items())
            ents = a.entities | b.entities
            ent = len(a.entities & b.entities) / len(ents) if ents else 0.0
            if a.numbers and b.numbers:
                num = 1.0 if a.numbers & b.numbers else 0.0
                ent = 0.5 * ent + 0.5 * num
                if num == 0.0:
                    cos *= 0.6  # different thresholds rarely mean the same market
            score = 0.55 * cos + 0.30 * ent + 0.15 * _date_score(a.settle, b.settle)
            if score >= min_score:
                scored.append((score, i, {"cosine": round(cos, 3), "entities": round(ent, 3)}))
        scored.sort(reverse=True)
        for score, i, parts in scored[:top_k]:
            out.append((a, right[i], round(score, 4), parts))
    return out
