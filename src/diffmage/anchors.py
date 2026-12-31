"""Keeping a note attached to the right code while the code moves.

A missing link is acceptable; a wrong one is a bug. So a range is found again only if it
is exact, or if exactly one place matches.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass

CONTEXT = 3


def digest(lines: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(lines).encode("utf-8", "surrogatepass")).hexdigest()[:24]


@dataclass(frozen=True, slots=True)
class Anchor:
    """A range of lines, remembered by its content. `start` is a zero-based index."""

    side: str  # "new" or "old" for code, "diff" for lines including their +/- sign.
    start: int
    lines: tuple[str, ...]
    before: tuple[str, ...]
    after: tuple[str, ...]
    whole: str  # Digest of everything, to recognise unchanged content.
    # Deleted lines just above a "new" range that it replaces, as the agent said. Matched exactly.
    replaced: tuple[str, ...] = ()

    @classmethod
    def make(cls, side: str, content: Sequence[str], start: int, end: int) -> Anchor:
        return cls(
            side,
            start,
            tuple(content[start : end + 1]),
            tuple(content[max(0, start - CONTEXT) : start]),
            tuple(content[end + 1 : end + 1 + CONTEXT]),
            digest(content),
        )

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, text: str) -> Anchor:
        raw = json.loads(text)
        for key in ("lines", "before", "after", "replaced"):
            raw[key] = tuple(raw.get(key, ()))  # Anchors saved before `replaced` have none
        return cls(**raw)


@dataclass(frozen=True, slots=True)
class Found:
    start: int
    end: int
    outdated: bool = False


def locate(anchor: Anchor, content: Sequence[str], content_digest: str) -> Found | None:
    """Find an anchor in the current content. `content_digest` is its `digest`."""
    size = len(anchor.lines)
    if content_digest == anchor.whole:
        return Found(anchor.start, anchor.start + size - 1)
    if not any(line.strip() for line in anchor.lines):
        return None  # Blank lines identify nothing.
    matches = _find(content, anchor.lines)
    if len(matches) > 1:
        matches = [i for i in matches if _surrounded(anchor, content, i)]
    if len(matches) == 1:
        return Found(matches[0], matches[0] + size - 1)
    return None if matches else _between_context(anchor, content)


def _find(content: Sequence[str], wanted: Sequence[str]) -> list[int]:
    size = len(wanted)
    return [
        i
        for i in range(len(content) - size + 1)
        if content[i] == wanted[0] and tuple(content[i : i + size]) == tuple(wanted)
    ]


def _surrounded(anchor: Anchor, content: Sequence[str], start: int) -> bool:
    end = start + len(anchor.lines)
    before = tuple(content[max(0, start - len(anchor.before)) : start])
    after = tuple(content[end : end + len(anchor.after)])
    return before == anchor.before and after == anchor.after


def _between_context(anchor: Anchor, content: Sequence[str]) -> Found | None:
    """Edited code is still recognisable when its surroundings are intact and unique."""
    if not any(map(str.strip, anchor.before)) or not any(map(str.strip, anchor.after)):
        return None
    above, below = _find(content, anchor.before), _find(content, anchor.after)
    if len(above) != 1 or len(below) != 1:
        return None
    start, end = above[0] + len(anchor.before), below[0] - 1
    return Found(start, end, outdated=True) if start <= end else None
