"""BM25 clause search (design §3, K-04).

Deterministic BM25 over short documents ("clauses"). Used in stage 1
(specification) to retrieve the clauses of the task documents that are
relevant to a query, instead of relying on the model having read everything.
Ties are broken by document id so results are reproducible.
"""
from __future__ import annotations

import math
import re
from collections import Counter

_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?|[가-힣]+")
K1 = 1.5
B = 0.75


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall((text or "").lower())


class BM25Index:
    def __init__(self, documents):
        """documents: iterable of {"id": str, "text": str} (order kept for ties)."""
        self.docs = []
        self._tf = []
        df = Counter()
        total_len = 0
        for doc in documents:
            tokens = tokenize(doc.get("text", ""))
            counts = Counter(tokens)
            self.docs.append({"id": str(doc.get("id", "")), "text": doc.get("text", "")})
            self._tf.append(counts)
            total_len += len(tokens)
            for term in counts:
                df[term] += 1
        self._df = df
        self._n = len(self.docs)
        self._avgdl = (total_len / self._n) if self._n else 0.0
        self._dl = [sum(c.values()) for c in self._tf]

    def _idf(self, term: str) -> float:
        n_t = self._df.get(term, 0)
        # Robertson-Walker idf with +0.5 smoothing, floored at 0.
        return max(0.0, math.log(1.0 + (self._n - n_t + 0.5) / (n_t + 0.5)))

    def search(self, query: str, k: int = 5):
        """Return [{"id", "text", "score"}] sorted by (-score, id)."""
        if self._n == 0 or k <= 0:
            return []
        terms = tokenize(query)
        scored = []
        for i, counts in enumerate(self._tf):
            dl = self._dl[i] or 1
            score = 0.0
            for term in terms:
                tf = counts.get(term, 0)
                if not tf:
                    continue
                denom = tf + K1 * (1.0 - B + B * dl / (self._avgdl or 1.0))
                score += self._idf(term) * (tf * (K1 + 1.0) / denom)
            if score > 0:
                scored.append((round(score, 10), self.docs[i]["id"], self.docs[i]["text"]))
        scored.sort(key=lambda item: (-item[0], item[1]))
        return [{"id": doc_id, "text": text, "score": score}
                for score, doc_id, text in scored[:k]]
