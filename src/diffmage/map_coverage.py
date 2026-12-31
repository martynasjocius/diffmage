"""Coverage reports on disk, read for the Map: one the project's tools left at the root, or one
diffmage's own run wrote into its folder for the repository (`map_tests`, only on the user's yes).
Reading runs nothing.

Two formats, which most tools can write: Cobertura XML (`pytest --cov --cov-report=xml`, Jest's
`cobertura` reporter, many others) and LCOV (`lcov.info`, from Jest, c8, cargo-llvm-cov, gcov).
Only line coverage: whether each executable line ran at least once.

A file changed after the report was written has no coverage here. Its line numbers may have moved,
and a line marked covered that is not is worse than no mark.
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

# Where tools write them by default, relative to the repository's root. The newest is read.
REPORTS = (
    "coverage.xml",
    "lcov.info",
    "coverage/lcov.info",
    "coverage/cobertura-coverage.xml",
)
MAX_BYTES = 256 * 1024 * 1024  # Larger is not a coverage report of a repository one can read


@dataclass(frozen=True, slots=True)
class FileCoverage:
    executable: frozenset[int]  # Lines the tool could run, from 1
    covered: frozenset[int]  # Of those, the ones that ran

    def share(self, first: int = 1, last: int | None = None) -> tuple[int, int]:
        """Covered and executable lines between two lines, both included."""
        if last is None:
            return len(self.covered), len(self.executable)
        executable = [n for n in self.executable if first <= n <= last]
        return sum(1 for n in executable if n in self.covered), len(executable)

    def missing(self) -> list[tuple[int, int]]:
        """Runs of lines not covered, joined across lines that cannot run, as coverage.py does."""
        runs: list[tuple[int, int]] = []
        open_run: list[int] = []
        for line in sorted(self.executable):
            if line in self.covered:
                if open_run:
                    runs.append((open_run[0], open_run[-1]))
                    open_run = []
            else:
                open_run.append(line)
        if open_run:
            runs.append((open_run[0], open_run[-1]))
        return runs


@dataclass(frozen=True, slots=True)
class Report:
    name: str  # Its path from the root, as said in the border
    written: float  # When, as a file time
    files: dict[str, FileCoverage]  # By path from the root, as Git names them
    changed: frozenset[str]  # Paths changed on disk since: not to be trusted


class ReportError(Exception):
    """A report was found but could not be read: said, never guessed around."""


OWN = "the last test run"  # What a report diffmage's own run wrote is called


def read_report(root: Path, paths: Iterable[str], own: Path | None = None) -> Report | None:
    """The newest report: one the project's tools left under the root, or one diffmage's own
    run wrote into `own`, its folder for the repository. None when there is none. `paths` are the
    files on the map: those changed since the report was written are marked so."""
    found: list[tuple[float, str, Path]] = []
    places = [(name, root / name) for name in REPORTS]
    if own is not None:
        places += [(OWN, own / "coverage.xml"), (OWN, own / "lcov.info")]
    for name, place in places:
        try:
            found.append((os.stat(place).st_mtime, name, place))
        except OSError:
            continue
    if not found:
        return None
    written, name, path = max(found)
    try:
        if path.stat().st_size > MAX_BYTES:
            raise ReportError(f"{name} is too large to read")
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        raise ReportError(f"{name} could not be read: {error.strerror or error}") from error
    parse = parse_lcov if path.name.endswith(".info") else parse_cobertura
    files = parse(text, root)
    if not files:  # Written elsewhere, or for another checkout: say so rather than show grey
        raise ReportError(f"{name} names no file in this repository")
    changed: set[str] = set()
    for file in paths:
        if file in files:
            try:
                if os.stat(root / file).st_mtime > written:
                    changed.add(file)
            except OSError:
                changed.add(file)  # Gone or unreadable: nothing to trust
    return Report(name, written, files, frozenset(changed))


def parse_cobertura(text: str, root: Path) -> dict[str, FileCoverage]:
    """Cobertura XML: a <class> per file, named relative to one of the <source> folders."""
    try:
        tree = ElementTree.fromstring(text)  # Entities are not fetched; expat limits expansion
    except ElementTree.ParseError as error:
        raise ReportError(f"Coverage report is not valid XML: {error}") from error
    if tree.tag != "coverage":
        raise ReportError("Coverage report is not Cobertura XML")
    sources = [s.text.strip() for s in tree.iter("source") if s.text and s.text.strip()]
    lines: dict[str, tuple[set[int], set[int]]] = {}
    for element in tree.iter("class"):
        filename = element.get("filename")
        if not filename:
            continue
        path = _in_root(filename, sources, root)
        if path is None:
            continue  # Outside the repository: a dependency, or another checkout
        executable, covered = lines.setdefault(path, (set(), set()))
        for line in element.findall("lines/line"):  # Not the copies under <methods>
            number, hits = _int(line.get("number")), _int(line.get("hits"))
            if number is None or hits is None:
                continue
            executable.add(number)
            if hits > 0:
                covered.add(number)
    return {p: FileCoverage(frozenset(e), frozenset(c)) for p, (e, c) in lines.items()}


def parse_lcov(text: str, root: Path) -> dict[str, FileCoverage]:
    """LCOV: `SF:` a file, `DA:line,hits` each line, `end_of_record`."""
    lines: dict[str, tuple[set[int], set[int]]] = {}
    current: tuple[set[int], set[int]] | None = None
    for raw in text.splitlines():
        if raw.startswith("SF:"):
            path = _in_root(raw[3:].strip(), [], root)
            current = None if path is None else lines.setdefault(path, (set(), set()))
        elif raw.startswith("DA:") and current is not None:
            fields = raw[3:].split(",")
            number = _int(fields[0])
            hits = _int(fields[1]) if len(fields) > 1 else None
            if number is None or hits is None:
                continue
            current[0].add(number)
            if hits > 0:
                current[1].add(number)
        elif raw.strip() == "end_of_record":
            current = None
    return {p: FileCoverage(frozenset(e), frozenset(c)) for p, (e, c) in lines.items()}


def _in_root(name: str, sources: Sequence[str], root: Path) -> str | None:
    """A report's file name as a path from the root, or None when it is not in the repository.

    Tried against each source folder, then as it stands (relative to the root, where tools are
    usually run). Only a file that exists is taken: a near match would be a wrong file.
    """
    resolved = root.resolve()
    for base in [*sources, str(resolved)]:
        candidate = Path(base) / name if not Path(name).is_absolute() else Path(name)
        try:
            relative = candidate.resolve().relative_to(resolved)
        except (ValueError, OSError):
            continue
        if (resolved / relative).is_file():
            return PurePosixPath(relative).as_posix()
    return None


def _int(text: str | None) -> int | None:
    try:
        return int(text) if text is not None else None
    except ValueError:
        return None
