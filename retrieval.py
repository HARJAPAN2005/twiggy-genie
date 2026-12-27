"""Character n-gram TF-IDF retrieval for uncertain dish names.

Fuzzy results are suggestions only. Neither this index nor its predictions have
access to account data, descriptions, or the checkout tools.
"""

import math
import re
from collections import Counter

from catalog import dishes


def grams(text):
    value = " " + text.lower().strip() + " "
    return Counter(
        value[i : i + n] for n in (2, 3, 4) for i in range(len(value) - n + 1)
    )


names = sorted({d["name"].split(" (")[0] for d in dishes.values()})
freq = Counter(g for name in names for g in grams(name))
weights = {g: 1 + math.log((1 + len(names)) / (1 + n)) for g, n in freq.items()}


def vector(text):
    v = {g: weights.get(g, 3) * n for g, n in grams(text).items()}
    norm = math.sqrt(sum(x * x for x in v.values())) or 1
    return {k: x / norm for k, x in v.items()}


index = {name: vector(name) for name in names}


def nearest(text):
    cleaned = re.sub(
        r"\b(please|a|some|can|i|get|want|order|me|an|for|the|something|under|rs|send|mujhe|chahiye|add|one|two)\b|[^a-z ]",
        " ",
        text.lower(),
    )
    query = vector(" ".join(cleaned.split()))
    scores = sorted(
        (
            (sum(query.get(g, 0) * value for g, value in doc.items()), name)
            for name, doc in index.items()
        ),
        reverse=True,
    )
    score, name = scores[0]
    return name if score >= 0.55 and score - scores[1][0] >= 0.12 else None
