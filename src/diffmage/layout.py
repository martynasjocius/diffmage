"""Turning a file, its explanations and its marks into screen rows.

Pure functions: the same input always gives the same rows, at any width. The one exception is
the age on an explanation's date line, which follows the clock.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum

from rich.cells import cell_len

from diffmage.model import Block, Explanation, Mark, SourceFile
from diffmage.text import one_line, sanitize, sanitize_lines, split_code, truncate, wrap_words

GUTTER_WIDTH = 9  # "✓▌1234 + "
MAX_INDENT = 24
MIN_PROSE_WIDTH = 24
CONTEXT_LINES = 3


class Fold(Enum):
    FULL = "full"
    ONE_LINE = "one-line"
    HIDDEN = "hidden"

    def next(self) -> Fold:
        order = list(Fold)
        return order[(order.index(self) + 1) % len(order)]

    def toggled(self) -> Fold:
        return Fold.ONE_LINE if self is Fold.FULL else Fold.FULL


@dataclass(frozen=True, slots=True)
class CodeRow:
    """Part of a code line: characters `start` to `end` of its sanitized text."""

    line: int
    start: int
    end: int

    @property
    def is_continuation(self) -> bool:
        return self.start > 0


@dataclass(frozen=True, slots=True)
class NoteRow:
    """One row of an explanation. `quiet` rows, such as when it was written, are drawn dimmer."""

    block: int
    text: str
    quiet: bool = False


@dataclass(frozen=True, slots=True)
class MarkRow:
    """One row of a mark's comment."""

    text: str
    is_first: bool


@dataclass(frozen=True, slots=True)
class SpaceRow:
    """An empty row above an explanation, so each block stands apart."""


@dataclass(frozen=True, slots=True)
class GapRow:
    """Stands in for unchanged lines that are not shown."""

    hidden: int


Row = CodeRow | NoteRow | MarkRow | SpaceRow | GapRow


def written(created: str, now: datetime | None = None) -> str:
    """When an explanation was written, in local time, and how long ago: "Written 16:59 · 3h ago",
    "Written 3 Dec 16:59 · 4d ago", "Written 2 Mar 2025 · 1y ago". Empty when unknown."""
    try:
        when = datetime.fromisoformat(created).replace(tzinfo=UTC).astimezone()
    except ValueError:
        return ""
    now = now or datetime.now().astimezone()
    if when.date() == now.date():
        date = f"{when:%H:%M}"
    elif when.year == now.year:
        date = f"{when.day} {when:%b %H:%M}"
    else:
        date = f"{when.day} {when:%b %Y}"
    return f"Written {date} · {_age(now - when)}"


def _age(elapsed: timedelta) -> str:
    seconds = max(0, int(elapsed.total_seconds()))
    for unit, size in (("y", 365 * 86400), ("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit} ago"
    return "just now"


def note_lines(
    note: Explanation, width: int, fold: Fold, outdated: bool = False, asks_why: bool = True
) -> tuple[str, ...]:
    """The text of an explanation, wrapped to `width`. Without a reason it says "Reason unknown.",
    but only where one could have been given (`asks_why`): not for unchanged code or a PR."""
    if fold is Fold.HIDDEN:
        return ()
    stale = "(may be outdated) " if outdated else ""
    if fold is Fold.ONE_LINE:
        what = one_line(stale + note.what)
        has_more = bool(note.how or note.why)
        if not has_more:
            return (truncate(what, width),)
        if cell_len(what) + 2 <= width:
            return (f"{what} …",)
        return (f"{truncate(what, width - 1).rstrip('…').rstrip()}…",)
    # What, how and why each start a line, without labels: their order says which is which.
    parts = [stale + note.what]
    if note.how:
        parts.append(note.how)
    if note.why or asks_why:
        parts.append(note.why or "Reason unknown.")
    # An agent may break its own lines: each starts a row, and empty ones are dropped.
    return tuple(
        row for part in parts for line in sanitize_lines(part) for row in wrap_words(line, width)
    )


def visible_lines(file: SourceFile, changes_only: bool, context: int = CONTEXT_LINES) -> list[bool]:
    """Which lines to show. Every change, and the first line of every block, stays visible,
    with `context` lines around each."""
    if not changes_only or not file.is_changed:
        return [True] * len(file.lines)
    shown = [False] * len(file.lines)
    anchors = [i for i, line in enumerate(file.lines) if line.is_change]
    anchors.extend(block.start for block in file.blocks)
    for i in anchors:
        for near in range(max(0, i - context), min(len(shown), i + context + 1)):
            shown[near] = True
    return shown


def _by_line(
    file: SourceFile, marks: Sequence[Mark]
) -> tuple[defaultdict[int, list[tuple[int, Block]]], defaultdict[int, list[Mark]]]:
    """Each block, with its index, by the line it starts on; each mark by the line it ends on."""
    blocks_at: defaultdict[int, list[tuple[int, Block]]] = defaultdict(list)
    for i, block in enumerate(file.blocks):
        blocks_at[block.start].append((i, block))
    marks_at: defaultdict[int, list[Mark]] = defaultdict(list)
    for mark in marks:
        marks_at[mark.end].append(mark)
    return blocks_at, marks_at


def _explanation_rows(
    file: SourceFile,
    index: int,
    block: Block,
    lead: str,
    code_width: int,
    fold: Fold,
    asks_why: bool,
    after_code: bool,
) -> list[Row]:
    """A block's explanation above its code, indented as the code is. Unfolded, after code, it
    has a blank row before it, and the date it was written as its own last line."""
    room = code_width - cell_len(lead)
    changed = any(file.lines[j].is_change for j in range(block.start, block.end + 1))
    notes = note_lines(block.explanation, room, fold, block.outdated, asks_why and changed)
    rows: list[Row] = []
    if fold is Fold.FULL and notes and after_code:
        rows.append(SpaceRow())
    rows.extend(NoteRow(index, lead + part) for part in notes)
    if fold is Fold.FULL and (date := written(block.explanation.created)):
        # Its own last line, so older explanations stand out
        rows.extend(NoteRow(index, lead + part, True) for part in wrap_words(date, room))
    return rows


def build_rows(
    file: SourceFile,
    marks: Sequence[Mark],
    width: int,
    default_fold: Fold,
    folds: Mapping[int, Fold],
    changes_only: bool = False,
    wrap: bool = True,
    asks_why: bool = True,
) -> list[Row]:
    """Lay out a whole file for a view that is `width` cells wide. `asks_why`: whether agents
    may give reasons here, as they may not in a pull request."""
    code_width = max(width - GUTTER_WIDTH, 2)
    blocks_at, marks_at = _by_line(file, marks)
    shown = visible_lines(file, changes_only)

    rows: list[Row] = []
    for mark in marks:
        if mark.whole_file:
            rows.extend(_mark_rows(mark, "", code_width))
    hidden = 0
    for i, line in enumerate(file.lines):
        # A marked line is never hidden, or its comment would float without code.
        if not shown[i] and not any(i in mark for mark in marks):
            hidden += 1
            continue
        if hidden:
            rows.append(GapRow(hidden))
            hidden = 0
        text = sanitize(line.text)
        indent = _indent(text, code_width)
        # Outer blocks first, so a nested explanation sits next to its own code.
        for index, block in sorted(blocks_at[i], key=lambda item: -item[1].end):
            fold = folds.get(block.id, default_fold)
            after_code = bool(rows) and not isinstance(rows[-1], NoteRow)
            lead = " " * indent
            rows.extend(
                _explanation_rows(file, index, block, lead, code_width, fold, asks_why, after_code)
            )
        parts = split_code(text, code_width) if wrap else [(0, len(text))]
        rows.extend(CodeRow(i, start, end) for start, end in parts)
        for mark in marks_at[i]:
            lead = " " * indent
            rows.extend(_mark_rows(mark, lead, code_width - indent))
    if hidden:
        rows.append(GapRow(hidden))
    return rows


def _mark_rows(mark: Mark, lead: str, width: int) -> list[MarkRow]:
    text = mark.comment or "(no comment)"
    if mark.whole_file:
        text = f"Whole file: {text}"
    if mark.handled:
        text = f"(handled) {text}"
    room = max(width - 2, 1)  # The reader pads a comment by one cell each side
    # Its own lines are kept, an empty one included: a quote or a list reads as written.
    parts: list[str] = []
    for line in sanitize_lines(text):
        parts.extend(wrap_words(line, room) or [""])
    return [MarkRow(lead + part, n == 0) for n, part in enumerate(parts)]


def _indent(text: str, code_width: int) -> int:
    """Follow the code's indentation, but always leave room to read prose."""
    own = len(text) - len(text.lstrip(" "))
    return max(0, min(own, MAX_INDENT, code_width - MIN_PROSE_WIDTH))
