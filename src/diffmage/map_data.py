"""What the Map colours: files read into units, and each view's verdict on them.

Only deterministic sources: line counts and coverage reports now; Git and linters later. Nothing
here asks an LLM, because a verdict on code that nothing checks would be a guess drawn as a fact.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import IntEnum

from diffmage.git import GitError, NotReadable
from diffmage.map_coverage import FileCoverage, Report
from diffmage.map_units import Unit, UnitKind, is_code, is_split, split_file


class Level(IntEnum):
    """A square's colour. Above NONE is a finding."""

    UNCHECKED = -1  # Grey: nothing looked here
    NONE = 0  # Blue: looked, found nothing
    OVER = 1  # Yellow
    FAR = 2  # Red


@dataclass(frozen=True, slots=True)
class MapFile:
    path: str
    lines: int
    units: tuple[Unit, ...]


Reader = Callable[[str], Sequence[str]]  # A path to its lines; raises when it is not shown


def read_files(
    paths: Iterable[str], read: Reader, progress: Callable[[int], None] | None = None
) -> list[MapFile]:
    """Every readable, non-empty text file, split into units. Binary, very large and unreadable
    files are left out, as in browsing: the reader raises for them."""
    files: list[MapFile] = []
    for count, path in enumerate(paths, 1):
        try:
            lines = read(path)
        except (NotReadable, GitError, OSError, ValueError):  # Binary, too large, gone, unreadable
            lines = ()
        if units := split_file(path, lines):
            files.append(MapFile(path, len(lines), tuple(units)))
        if progress is not None:
            progress(count)
    return files


def combine(levels: Iterable[Level]) -> Level:
    """The level of a folder's square: its worst finding, so none is hidden in a folder.

    Without findings, green (or blue) only if everything in it was checked: that promises all of
    it was looked at, so one unchecked file makes it grey.
    """
    seen = list(levels)
    worst = max(seen, default=Level.UNCHECKED)
    if worst > Level.NONE:
        return worst
    return Level.UNCHECKED if Level.UNCHECKED in seen else worst


@dataclass(frozen=True, slots=True)
class Item:
    """One square's worth: a file, or a function in it."""

    parts: tuple[str, ...]  # The path's parts, and for a function its name after them
    file: MapFile
    unit: Unit | None = None  # The function, in a view of functions

    @property
    def path(self) -> str:
        return self.file.path

    @property
    def opens_at(self) -> int:
        """The line Review opens at: a function's def, or a file's top."""
        return self.unit.opens_at if self.unit is not None else 1


@dataclass(frozen=True, slots=True)
class Limits:
    """Yellow over the first number of lines, red over the second."""

    function_lines: tuple[int, int] = (50, 100)
    file_lines: tuple[int, int] = (1000, 2000)  # Pylint's default, then Checkstyle's
    coverage: tuple[int, int] = (50, 90)  # Percent: red under the first, yellow under the second


SIZE_LEGEND = ((Level.NONE, "ok"), (Level.OVER, "large"), (Level.FAR, "too large"))


class FileSize:
    """Each file a square, coloured by its length. Files that are not code are not checked."""

    name = "File size"
    says_good = True  # Within the limit is measured: green, not just "nothing found"
    action = "Rescan"  # What r does on this map
    nouns = ("file", "files")

    def __init__(self, limits: Limits) -> None:
        self.limits = limits

    def items(self, files: Sequence[MapFile]) -> list[Item]:
        return [Item(tuple(f.path.split("/")), f) for f in files]

    def level(self, item: Item) -> Level:
        if not is_code(item.path):
            return Level.UNCHECKED
        return _over(item.file.lines, self.limits.file_lines)

    def describe(self, item: Item) -> list[tuple[Level, str]]:
        """What was found, a line each, with the level each line is about."""
        file = item.file
        if not is_code(file.path):
            return [(Level.UNCHECKED, f"{_lines(file.lines)} · not checked: not a code file")]
        said = [(self.level(item), _against(file.lines, self.limits.file_lines))]
        functions = [u for u in file.units if u.kind is UnitKind.FUNCTION]
        if functions:  # What Function size would show inside it
            levels = [_over(u.size, self.limits.function_lines) for u in functions]
            said.append((max(levels), f"{_count(len(functions), 'function')}: {_tally(levels)}"))
        return said

    def legend(self) -> list[tuple[Level, str]]:
        return [*SIZE_LEGEND, (Level.UNCHECKED, "not code")]

    def note(self, files: Sequence[MapFile]) -> str:
        return ""

    def opens_at(self, item: Item) -> int:
        return item.opens_at


class FunctionSize:
    """Each function and method a square, coloured by its length, in the languages `map_units`
    splits."""

    name = "Function size"
    says_good = True  # Within the limit is measured: green, not just "nothing found"
    action = "Rescan"  # What r does on this map
    nouns = ("function", "functions")

    def __init__(self, limits: Limits) -> None:
        self.limits = limits

    def items(self, files: Sequence[MapFile]) -> list[Item]:
        return [
            Item((*f.path.split("/"), u.name), f, u)
            for f in files
            for u in f.units
            if u.kind is UnitKind.FUNCTION
        ]

    def level(self, item: Item) -> Level:
        unit = item.unit
        return Level.UNCHECKED if unit is None else _over(unit.size, self.limits.function_lines)

    def describe(self, item: Item) -> list[tuple[Level, str]]:
        unit = item.unit
        if unit is None:
            return []
        return [(self.level(item), _against(unit.size, self.limits.function_lines))]

    def legend(self) -> list[tuple[Level, str]]:
        return list(SIZE_LEGEND)

    def opens_at(self, item: Item) -> int:
        return item.opens_at

    def note(self, files: Sequence[MapFile]) -> str:
        """Code that is not split into functions, which this view cannot show: said, not hidden."""
        unsplit = sum(
            1
            for f in files
            if is_code(f.path)
            and not any(u.kind is UnitKind.FUNCTION for u in f.units)
            and not is_split(f.path)
        )
        if not unsplit:
            return ""
        return f"{_count(unsplit, 'code file')} not split: no parser for the language yet"


class Coverage:
    """Each file a square, coloured by the share of its lines that a coverage report says ran.

    Grey wherever the report cannot be trusted or says nothing: no report, a file not in it, or
    a file changed since it was written."""

    name = "Coverage"
    says_good = True  # Within the limit is measured: green, not just "nothing found"
    action = "Run tests"  # What r does on this map
    nouns = ("file", "files")

    def __init__(self, limits: Limits) -> None:
        self.limits = limits
        self.report: Report | None = None
        self.problem = ""  # Why there is no report to show, when one was found and not read
        self.is_local = True  # Reports are of the working tree: none for a pull request
        self.how = ""  # Why r cannot make one yet, or that the tests are running

    def use(self, report: Report | None, problem: str, is_local: bool) -> None:
        self.report, self.problem, self.is_local = report, problem, is_local

    def items(self, files: Sequence[MapFile]) -> list[Item]:
        return [Item(tuple(f.path.split("/")), f) for f in files]

    def _coverage(self, item: Item) -> FileCoverage | None:
        report = self.report
        if report is None or item.path in report.changed or not is_code(item.path):
            return None
        return report.files.get(item.path)

    def level(self, item: Item) -> Level:
        coverage = self._coverage(item)
        if coverage is None:
            return Level.UNCHECKED
        return self._level(*coverage.share())

    def _level(self, covered: int, executable: int) -> Level:
        if executable == 0:
            return Level.NONE  # Nothing that can run: nothing left untested
        low, high = self.limits.coverage
        percent = 100 * covered / executable
        return Level.FAR if percent < low else Level.OVER if percent < high else Level.NONE

    def describe(self, item: Item) -> list[tuple[Level, str]]:
        grey = Level.UNCHECKED
        report = self.report
        if not is_code(item.path):
            return [(grey, "not checked: not a code file")]
        if report is None:
            return [(grey, self._why_none())]
        if item.path in report.changed:
            return [(grey, f"not checked: changed since {report.name}")]
        coverage = report.files.get(item.path)
        if coverage is None:
            return [(grey, f"not checked: not in {report.name}")]
        covered, executable = coverage.share()
        if executable == 0:
            return [(Level.NONE, "nothing that can run")]
        level = self._level(covered, executable)
        said = [
            (level, f"{_percent(covered, executable)} covered: {covered:,} of {_lines(executable)}")
        ]
        functions = [u for u in item.file.units if u.kind is UnitKind.FUNCTION]
        levels = [
            self._level(*coverage.share(u.opens_at, u.opens_at + u.size - 1)) for u in functions
        ]
        if levels:
            names = dict(self.legend())
            tally = [
                f"{levels.count(x)} {names[x]}"
                for x in (Level.FAR, Level.OVER, Level.NONE)
                if x in levels
            ]
            said.append((max(levels), f"{_count(len(levels), 'function')}: {', '.join(tally)}"))
        # Last: a long list of lines would push the rest off a small panel
        if missing := coverage.missing():
            runs = ", ".join(f"{a}–{b}" if a != b else str(a) for a, b in missing)
            said.append((level, f"not run: {runs}"))
        return said

    def _why_none(self) -> str:
        if not self.is_local:
            return "not checked: coverage is read for the working tree only"
        if self.problem:
            return f"not checked: {self.problem}"
        return f"no coverage report: {self.how}" if self.how else "no coverage report"

    def legend(self) -> list[tuple[Level, str]]:
        low, high = self.limits.coverage
        return [
            (Level.NONE, f"{high}%+"),
            (Level.OVER, f"under {high}%"),
            (Level.FAR, f"under {low}%"),
            (Level.UNCHECKED, "not checked"),
        ]

    def note(self, files: Sequence[MapFile]) -> str:
        """Which report, and how old: a report is only as good as the code it was run on."""
        report = self.report
        if report is None:  # The panel says why, and how to make one
            return "not checked here" if not self.is_local else "no coverage report"
        said = f"{report.name}, {_ago(time.time() - report.written)}"
        if changed := len(report.changed):
            said += f", {_count(changed, 'file')} changed since"
        return said

    def opens_at(self, item: Item) -> int:
        """The first line that did not run, as that is what to look at."""
        coverage = self._coverage(item)
        missing = coverage.missing() if coverage is not None else []
        return missing[0][0] if missing else item.opens_at


View = FileSize | FunctionSize | Coverage


def views(limits: Limits) -> list[View]:
    """Every view, in the sidebar's order."""
    return [FileSize(limits), FunctionSize(limits), Coverage(limits)]


def _over(count: int, limits: tuple[int, int]) -> Level:
    if count > limits[1]:
        return Level.FAR
    return Level.OVER if count > limits[0] else Level.NONE


def _against(count: int, limits: tuple[int, int]) -> str:
    """ "120 lines, recommended 50": always the first number, the size to aim for. The
    second only makes it red; naming it read as a separate limit for some files."""
    return f"{_lines(count)}, recommended {limits[0]:,}"


def _tally(levels: Sequence[Level]) -> str:
    """ "1 too large, 3 large, 20 ok": the worst first, leaving out what is none."""
    names = {Level.FAR: "too large", Level.OVER: "large", Level.NONE: "ok"}
    parts = [f"{levels.count(level)} {name}" for level, name in names.items() if level in levels]
    return ", ".join(parts)


def _count(count: int, noun: str) -> str:
    return f"{count:,} {noun}{'s' * (count != 1)}"


def _lines(count: int) -> str:
    return _count(count, "line")


def _percent(part: int, whole: int) -> str:
    """Rounded down, so 99.6% is never shown as a full 100%."""
    return f"{100 * part // whole}%"


def age(seconds: float) -> str:
    """ "12 minutes", rounded down; empty under a minute."""
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            return _count(int(seconds // size), unit)
    return ""


def _ago(seconds: float) -> str:
    return f"{old} old" if (old := age(seconds)) else "just written"
