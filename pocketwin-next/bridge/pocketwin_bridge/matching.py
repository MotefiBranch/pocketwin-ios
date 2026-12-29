"""Conservative title matching for forum threads.

A wrong description or gallery is worse than "no match", so automatic links
require an almost exact normalised title. Ambiguous candidates are returned to
the caller and surfaced to the user for a manual choice.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Iterable, Optional

# Site threads commonly look like "[Ren'Py] Game Name [v0.4.2] [Developer]".
_BRACKETED = re.compile(r"[\[\(][^\]\)]*[\]\)]")
_VERSION_SUFFIX = re.compile(
    r"\s+(?:[-–]\s*)?(?:v(?:er(?:sion)?)?\.?\s*\d[\w.\-]*|ch(?:apter)?\.?\s*\d[\w.\-]*)\s*$",
    re.IGNORECASE,
)
_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)
_WHITESPACE = re.compile(r"\s+")


def normalize_title(value: str) -> str:
    """Return a comparison key for a game/thread title.

    Bracketed segments are removed because forums put engine names and version
    numbers inside them. A trailing unbracketed version is also removed.
    """
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value).casefold()
    text = _BRACKETED.sub(" ", text)
    # Repeat because a title may be "[Engine] Title [v1.0]".
    text = _BRACKETED.sub(" ", text)
    text = _VERSION_SUFFIX.sub("", text).strip()
    text = text.replace("&", " and ")
    text = _NON_WORD.sub(" ", text)
    return _WHITESPACE.sub(" ", text).strip()


@dataclass(frozen=True)
class Candidate:
    title: str
    url: str
    source: str = ""


def title_confidence(query: str, candidate: str) -> float:
    q = normalize_title(query)
    c = normalize_title(candidate)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0
    ratio = SequenceMatcher(None, q, c).ratio()
    # A candidate that contains the whole query is a strong signal, but only if
    # the extra words are short (e.g. "Game Name Edition").
    if q in c or c in q:
        shorter, longer = sorted((q, c), key=len)
        if len(shorter.split()) >= 2:
            extra = len(longer.split()) - len(shorter.split())
            if extra <= 3:
                return max(ratio, 0.9 - 0.02 * extra)
    return ratio


@dataclass
class MatchResult:
    best: Optional[Candidate]
    confidence: float
    alternatives: list[Candidate]

    @property
    def accepted(self) -> bool:
        # 0.92 allows punctuation/articles differences, never a different game.
        return self.best is not None and self.confidence >= 0.92


def pick_match(
    query: str,
    candidates: Iterable[Candidate],
    preferred_url: Optional[str] = None,
    minimum: float = 0.92,
) -> MatchResult:
    """Score candidates and return the best one plus manual alternatives."""
    seen: set[str] = set()
    unique: list[Candidate] = []
    for cand in candidates:
        if not cand.url or cand.url in seen:
            continue
        seen.add(cand.url)
        unique.append(cand)

    scored: list[tuple[float, Candidate]] = []
    for cand in unique:
        score = 1.0 if preferred_url and cand.url == preferred_url else title_confidence(query, cand.title)
        scored.append((score, cand))
    # Stable ordering by score, then original order.
    scored.sort(key=lambda pair: pair[0], reverse=True)

    alternatives = [cand for _, cand in scored[:8]]
    if not scored:
        return MatchResult(None, 0.0, [])
    best_score, best = scored[0]
    if preferred_url:
        for cand in unique:
            if cand.url == preferred_url:
                return MatchResult(cand, 1.0, alternatives)
    if best_score < minimum:
        # Return the best candidate for display, but callers must check
        # ``accepted`` before auto-linking it.
        return MatchResult(best, best_score, alternatives)
    return MatchResult(best, best_score, alternatives)


def developer_in_text(developer: str, text: str) -> bool:
    dev = normalize_title(developer)
    if not dev:
        return False
    return dev in normalize_title(text)
