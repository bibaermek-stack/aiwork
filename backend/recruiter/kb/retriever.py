"""Dependency-free retriever: character n-gram TF-IDF with cosine similarity.

Why not embeddings/vector DB (yet): the knowledge base is a few hundred short entries, character n-grams handle
Russian/Kazakh morphology reasonably, it runs offline (no candidate/KB text leaves the machine) and works on
SQLite and PostgreSQL alike. The `Retriever` protocol lets an embedding-based implementation be dropped in later.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Protocol

_NORM_RX = re.compile(r"[^\w\s]", re.UNICODE)
_NGRAMS = (3, 4, 5)


def normalize(text: str) -> str:
    t = text.casefold().replace("ё", "е")
    t = _NORM_RX.sub(" ", t)
    return " ".join(t.split())


def _grams(text: str) -> Counter[str]:
    c: Counter[str] = Counter()
    for tok in normalize(text).split():
        padded = f"_{tok}_"
        for n in _NGRAMS:
            if len(padded) < n:
                continue
            for i in range(len(padded) - n + 1):
                c[padded[i : i + n]] += 1
    return c


@dataclass
class Doc:
    id: int
    text: str
    keywords: str = ""


class Retriever(Protocol):
    def search(self, query: str, limit: int = 5) -> list[tuple[int, float]]: ...


class NgramRetriever:
    def __init__(self, docs: list[Doc]):
        self._ids = [d.id for d in docs]
        self._tf: list[dict[str, float]] = []
        self._kw: list[set[str]] = []
        df: Counter[str] = Counter()
        for d in docs:
            g = _grams(d.text + " " + d.keywords)
            df.update(g.keys())
            self._tf.append({k: 1.0 + math.log(v) for k, v in g.items()})
            self._kw.append({t for t in normalize(d.keywords).split() if len(t) > 2})
        n = max(len(docs), 1)
        self._idf = {k: math.log(1 + n / v) for k, v in df.items()}
        self._vec: list[dict[str, float]] = []
        self._norm: list[float] = []
        for tf in self._tf:
            v = {k: w * self._idf.get(k, 0.0) for k, w in tf.items()}
            self._vec.append(v)
            self._norm.append(math.sqrt(sum(x * x for x in v.values())) or 1.0)

    def search(self, query: str, limit: int = 5) -> list[tuple[int, float]]:
        qg = _grams(query)
        if not qg or not self._ids:
            return []
        qv = {k: (1.0 + math.log(c)) * self._idf.get(k, 0.0) for k, c in qg.items()}
        qn = math.sqrt(sum(x * x for x in qv.values())) or 1.0
        qtokens = {t for t in normalize(query).split() if len(t) > 2}
        scored: list[tuple[int, float]] = []
        for i, vec in enumerate(self._vec):
            dot = sum(w * vec.get(k, 0.0) for k, w in qv.items())
            if dot <= 0:
                continue
            score = dot / (qn * self._norm[i])
            # exact keyword overlap is a strong, cheap signal for short chat questions
            hits = sum(1 for t in qtokens if any(t == kw or (len(t) >= 5 and kw.startswith(t[:5])) for kw in self._kw[i]))
            score = min(1.0, score + min(0.3, 0.12 * hits))
            scored.append((self._ids[i], score))
        scored.sort(key=lambda x: -x[1])
        return scored[:limit]
