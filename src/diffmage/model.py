"""The domain model. Immutable, and free of any I/O or UI."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class LineKind(Enum):
    CONTEXT = " "
    ADDED = "+"
    DELETED = "-"


@dataclass(frozen=True, slots=True)
class Line:
    """One line of a file. A deleted line has no new number, an added one no old number."""

    kind: LineKind
    old_number: int | None
    new_number: int | None
    text: str

    @property
    def is_change(self) -> bool:
        return self.kind is not LineKind.CONTEXT


@dataclass(frozen=True, slots=True)
class Explanation:
    """What an agent wrote about a block. An empty `why` means the reason is unknown."""

    what: str
    how: str = ""
    why: str = ""
    learn: str = ""
    session: str = ""
    created: str = ""  # When it was written, UTC, as SQLite gives it: "2026-12-07 14:05:09"


@dataclass(frozen=True, slots=True)
class Block:
    """A meaningful piece of code: an inclusive range of line indices in one file."""

    start: int
    end: int
    explanation: Explanation
    id: int = 0
    outdated: bool = False

    def __contains__(self, line: int) -> bool:
        return self.start <= line <= self.end


@dataclass(frozen=True, slots=True)
class SourceFile:
    path: str
    summary: str
    lines: tuple[Line, ...]
    blocks: tuple[Block, ...] = ()

    @property
    def is_changed(self) -> bool:
        return any(line.is_change for line in self.lines)

    def changed_lines(self) -> frozenset[int]:
        return frozenset(i for i, line in enumerate(self.lines) if line.is_change)

    def unexplained(self) -> list[tuple[int, int]]:
        """Runs of changed lines that no up-to-date block covers. Blank runs do not count."""
        covered = {i for b in self.blocks if not b.outdated for i in range(b.start, b.end + 1)}
        runs: list[tuple[int, int]] = []
        for i, line in enumerate(self.lines):
            if not line.is_change or i in covered:
                continue
            if runs and runs[-1][1] == i - 1:
                runs[-1] = (runs[-1][0], i)
            else:
                runs.append((i, i))
        return [run for run in runs if any(x.text.strip() for x in self.lines[run[0] : run[1] + 1])]

    def units(self) -> list[tuple[int, int]]:
        """What a reader goes through: every block, and every change without one."""
        blocks = {(block.start, block.end) for block in self.blocks}
        return sorted({*blocks, *(r for r in self.unexplained() if r not in blocks)})

    def stops(self) -> list[tuple[int, int]]:
        """Where the arrows stop: the units holding a change. Explanations stay on code after it is
        committed, but reading a change means going through what changed. A file without
        changes, opened from all files, stops at every block."""
        changed = self.changed_lines()
        if not changed:
            return self.units()
        return [(a, b) for a, b in self.units() if any(i in changed for i in range(a, b + 1))]

    def needs_review(self, start: int, end: int) -> frozenset[int]:
        """The lines of a range that reviewing it is about: its changes. Unchanged code a block
        also covers needs none, as the commit check agrees; without changes, all of it."""
        lines = range(start, end + 1)
        return frozenset([i for i in lines if self.lines[i].is_change] or lines)

    def is_reviewed(self, unit: tuple[int, int], reviewed: frozenset[int]) -> bool:
        return self.needs_review(*unit) <= reviewed

    def unit_at(self, line: int) -> tuple[int, int]:
        """The smallest unit containing `line`, or just the line."""
        found = [unit for unit in self.units() if unit[0] <= line <= unit[1]]
        return min(found, key=lambda unit: unit[1] - unit[0], default=(line, line))

    def place(self, start: int, end: int) -> str:
        """Line numbers for people and agents, such as "24-26" or "old 16"."""
        first, last = (self._number(i) for i in (start, end))
        return first if first == last else f"{first}-{last}"

    def _number(self, index: int) -> str:
        line = self.lines[index]
        return f"old {line.old_number}" if line.new_number is None else str(line.new_number)

    def block_at(self, line: int) -> Block | None:
        """The innermost block containing `line`."""
        found = [block for block in self.blocks if line in block]
        return min(found, key=lambda block: block.end - block.start, default=None)


@dataclass(frozen=True, slots=True)
class Mark:
    """A personal "come back to this" on an inclusive range of line indices."""

    path: str
    start: int
    end: int
    place: str  # The lines as a person would name them.
    comment: str
    id: int = 0
    old_code: str = ""  # Set when the code changed, so the mark has no place now.
    handled: bool = False  # An agent says it dealt with this. Only the user clears a mark.
    whole_file: bool = False
    scope: str = "local"  # Where it was made: "local" or "pr:125".

    def __contains__(self, line: int) -> bool:
        return self.start <= line <= self.end
