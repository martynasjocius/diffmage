"""Things to squares: one square for each file or function, or, when they do not all fit, for each
folder at the deepest level where the folders fit. Pure.

A square is always one thing you can name: a file, a function, a folder, or (only when a single
folder holds more files than fit) a run of files in it. Nothing is scaled or shared: a square never
holds part of something.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

Parts = tuple[str, ...]  # A path's parts, and for a function its name after them


@dataclass(frozen=True, slots=True)
class Cell:
    first: int  # The first thing in the square, by index
    last: int  # The last, included
    group: Parts | None = None  # The folder (or file) the things are in, when there are several

    @property
    def is_one(self) -> bool:
        return self.first == self.last and self.group is None

    @property
    def is_run(self) -> bool:
        """Several things in a row, cut from a folder too big to show them one a square."""
        return self.group is None and self.last > self.first


def lay_out(
    parts: Sequence[Parts], file_parts: Sequence[int], depth: int, capacity: int
) -> list[Cell]:
    """Squares for things in path order, all under the same first `depth` parts. `file_parts`
    says how many of each thing's parts are its file's path: all of them for a file, all but the
    last for a function.

    Each step makes every square the same kind of thing, so a grid never mixes functions with
    files: one square each when they fit; else functions by their file; else by folder, as deep
    as still fits, files directly in the folder in view staying files, as in a file browser.
    """
    count = len(parts)
    if capacity <= 0:
        return []  # No room yet, as while the grid is hidden
    if count <= capacity:
        return [Cell(i, i) for i in range(count)]
    by_file = _grouped(parts, file_parts, None)
    if len(by_file) < count and len(by_file) <= capacity:  # Functions, as their files
        return by_file
    best: list[Cell] | None = None
    deepest = max(file_parts) - 1  # Past this, folders hold one file each
    for level in range(depth + 1, deepest + 1):
        cells = _grouped(parts, file_parts, level)
        if len(cells) > capacity:
            break
        best = cells
    return best if best is not None else _runs(count, capacity)


def _grouped(parts: Sequence[Parts], file_parts: Sequence[int], folders: int | None) -> list[Cell]:
    """Things grouped by their file, or, with `folders`, by their folder that many parts deep.

    A file not that deep stays itself: one square, or its functions' square. So does a folder
    holding a single file: the file is the thing worth naming.
    """
    keys: list[Parts] = []
    for thing, length in zip(parts, file_parts, strict=True):
        if folders is not None and length > folders:
            keys.append(thing[:folders])  # Its folder
        else:
            keys.append(thing[:length])  # Its file
    cells: list[Cell] = []
    i = 0
    while i < len(parts):
        j = i
        while j + 1 < len(parts) and keys[j + 1] == keys[i]:
            j += 1
        files = {parts[n][: file_parts[n]] for n in range(i, j + 1)}
        if len(files) == 1:  # One file: itself, or its functions
            is_file = len(parts[i]) == file_parts[i]
            cells.append(
                Cell(i, i) if is_file and i == j else Cell(i, j, parts[i][: file_parts[i]])
            )
        else:
            cells.append(Cell(i, j, keys[i]))
        i = j + 1
    return cells


def _runs(count: int, capacity: int) -> list[Cell]:
    """Equal runs in order: only for a single folder holding more things than fit."""
    size = -(-count // capacity)  # Rounded up, so they fit
    return [Cell(i, min(i + size, count) - 1) for i in range(0, count, size)]


def next_finding(levels: Sequence[int], index: int, direction: int) -> int | None:
    """The next or previous square with a finding (level above 0), or None."""
    steps = range(index + 1, len(levels)) if direction > 0 else range(index - 1, -1, -1)
    return next((i for i in steps if levels[i] > 0), None)
