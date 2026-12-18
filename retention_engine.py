"""Small, deterministic helpers for stronger short-form story openings."""
from __future__ import annotations

import re

_SENTENCE = re.compile(r"(?<=[.!?])\\s+")
_WORD = re.compile(r"[A-Za-z0-9]+(?:['’][A-Za-z0-9]+)*")
_GENERIC_OPENERS = (
    "am i the jerk", "am i wrong", "i need advice", "this might sound",
    "throwaway account", "long time lurker", "so basically",
)
_TENSION_VERBS = (
    "caught", "lied", "stole", "refused", "cancelled", "canceled", "hid",
    "exposed", "fired", "locked", "deleted", "reported", "changed", "took",
    "sent", "revealed", "invited", "uninvited", "charged", "found out",
    "discovered", "walked out", "showed up", "threatened",
)


def extract_hook(story: str, max_words: int = 14) -> str:
    """Return a compact first-sentence hook suitable for a vertical-video opener."""
    text = re.sub(r"\\s+", " ", str(story or "")).strip()
    if not text:
        return ""
    first_sentence = _SENTENCE.split(text, maxsplit=1)[0].strip()
    words = _WORD.findall(first_sentence)
    if not words:
        return ""
    limit = max(5, int(max_words))
    if len(words) <= limit:
        return first_sentence
    return " ".join(words[:limit]).rstrip(".,;:!?") + "…"


def hook_quality_score(story: str) -> int:
    """Score opening clarity and tension (0–4); intentionally modest, not a virality claim."""
    text = str(story or "").strip()
    if not text:
        return 0
    opening = _SENTENCE.split(text, maxsplit=1)[0].strip()
    lowered = opening.casefold()
    words = _WORD.findall(opening)
    score = 0
    if 7 <= len(words) <= 20:
        score += 1
    if any(term in lowered for term in _TENSION_VERBS):
        score += 1
    if re.search(r"\\d|[“\"']", opening):
        score += 1
    if re.search(r"\\b(i|my|we|our)\\b", lowered):
        score += 1
    if any(lowered.startswith(prefix) for prefix in _GENERIC_OPENERS):
        score = max(0, score - 2)
    return min(4, score)
