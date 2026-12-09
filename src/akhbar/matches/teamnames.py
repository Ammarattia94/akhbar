"""Matches club names across sources (ESPN "Manchester United" vs FPL "Man Utd")."""
from __future__ import annotations

import re

from rapidfuzz import fuzz

# FPL short forms that share no word with the full club name
ALIASES = {
    "man utd": "manchester united",
    "man united": "manchester united",
    "man city": "manchester city",
    "spurs": "tottenham hotspur",
    "wolves": "wolverhampton wanderers",
    "nott'm forest": "nottingham forest",
    "notts forest": "nottingham forest",
    "sheffield utd": "sheffield united",
}
_DROP = {"fc", "afc", "cf", "the"}


def norm(name: str) -> str:
    n = name.lower().replace("&", "and").replace(".", "").strip()
    n = ALIASES.get(n, n)
    return " ".join(w for w in re.split(r"\s+", n) if w not in _DROP)


def score(a: str, b: str) -> float:
    """0-100 similarity of two club names."""
    if not a or not b:
        return 0.0
    return fuzz.token_set_ratio(norm(a), norm(b))


def best(name: str, candidates: dict, min_score: float = 80) -> object | None:
    """The candidate key whose name (the dict value) best matches name, or None."""
    top, top_score = None, 0.0
    for key, cand in candidates.items():
        s = score(name, cand)
        if s > top_score:
            top, top_score = key, s
    return top if top_score >= min_score else None
