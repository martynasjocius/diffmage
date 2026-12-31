"""What the Map found, for a coding agent: every map's findings at once, worst first, with what a
plan needs (a large file's functions and their sizes, a function's lines, a file's lines not run).

The same views and limits as the Map tab, so the agent sees what the user sees. Read from the
working tree when asked: always current, whether or not the reader is open. Nothing is changed.
"""

from __future__ import annotations

import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from diffmage.map_coverage import Report, ReportError, read_report
from diffmage.map_data import (
    Coverage,
    FileSize,
    FunctionSize,
    Item,
    Level,
    Limits,
    MapFile,
    Reader,
    View,
    age,
    read_files,
    views,
)
from diffmage.map_units import Unit, UnitKind

MAX_FINDINGS = 100  # A map's findings, worst first; the rest are counted
MAX_OUTLINE = 30  # A large file's functions, largest first


def own_reports(data: Path) -> Path:
    """Where diffmage's own test runs write their reports: its data folder for the repository."""
    return data / "coverage"


def find(
    root: Path, paths: Sequence[str], read: Reader, limits: Limits, own: Path, prefix: str = ""
) -> dict[str, Any]:
    """Every map's summary and findings, for the files under `prefix` (all when empty)."""
    prefix = prefix.strip("/")
    if prefix:
        paths = [p for p in paths if p == prefix or p.startswith(f"{prefix}/")]
    files = read_files(paths, read)
    report, problem = None, ""
    try:
        report = read_report(root, [f.path for f in files], own)
    except ReportError as error:
        problem = str(error)
    maps: list[dict[str, Any]] = []
    for view in views(limits):
        if isinstance(view, Coverage):
            view.use(report, problem, is_local=True)
        maps.append(_map(view, files))
    return {
        "maps": maps,
        "note": (
            "Deterministic: line counts and the newest coverage report, as diffmage's Map "
            "shows them. Read now from the working tree; call again after changes to see what "
            "is left."
        ),
    }


def _map(view: View, files: Sequence[MapFile]) -> dict[str, Any]:
    items = view.items(files)
    levels = [view.level(item) for item in items]
    names = dict(view.legend())
    found = sorted(
        (item for item, level in zip(items, levels, strict=True) if level > Level.NONE),
        key=lambda item: _worst_first(view, item),
    )
    answer: dict[str, Any] = {"map": view.name}
    answer.update(_about(view, files))
    answer["summary"] = {
        names[level]: levels.count(level)
        for level in (Level.FAR, Level.OVER, Level.NONE, Level.UNCHECKED)
        if level in names and levels.count(level)
    }
    answer["findings"] = [_finding(view, item, names) for item in found[:MAX_FINDINGS]]
    if len(found) > MAX_FINDINGS:
        answer["more"] = f"{len(found) - MAX_FINDINGS} more, less severe; use path_prefix"
    return answer


def _about(view: View, files: Sequence[MapFile]) -> dict[str, Any]:
    """What the colours are measured against, and how far the map can be trusted."""
    limits = view.limits
    if isinstance(view, FileSize):
        low, high = limits.file_lines
        return {"recommended": f"at most {low:,} lines a file; too large over {high:,}"}
    if isinstance(view, FunctionSize):
        low, high = limits.function_lines
        about: dict[str, Any] = {
            "recommended": f"at most {low:,} lines a function; too large over {high:,}"
        }
        if note := view.note(files):
            about["note"] = note
        return about
    low, high = limits.coverage
    about = {"recommended": f"at least {high}% of lines run by tests; too low under {low}%"}
    report = view.report
    if report is None:
        about["report"] = f"none: {view.problem}" if view.problem else "none"
        about["note"] = (
            "Without a report nothing is checked. The user can run the tests from diffmage's "
            "Map (Coverage, r), or the project's own coverage command can write one."
        )
        return about
    about["report"] = f"{report.name}, {age(time.time() - report.written) or 'under a minute'} old"
    if report.changed:
        about["changed_since_report"] = sorted(report.changed)  # Not checked: not to be trusted
    return about


def _worst_first(view: View, item: Item) -> tuple[int, float]:
    level = -int(view.level(item))
    if isinstance(view, Coverage):
        coverage = view.report.files.get(item.path) if view.report is not None else None
        covered, executable = coverage.share() if coverage is not None else (0, 1)
        return level, covered / max(executable, 1)  # Least covered first
    size = item.unit.size if item.unit is not None else item.file.lines
    return level, -size  # Largest first


def _finding(view: View, item: Item, names: dict[Level, str]) -> dict[str, Any]:
    level = names[view.level(item)]
    if isinstance(view, FunctionSize) and item.unit is not None:
        unit = item.unit
        return {
            "path": item.path,
            "function": unit.name,
            "lines": _span(unit),
            "size": unit.size,
            "level": level,
        }
    if isinstance(view, Coverage):
        return _uncovered(view.report, item, level)
    functions = sorted(
        (u for u in item.file.units if u.kind is UnitKind.FUNCTION), key=lambda u: -u.size
    )
    finding: dict[str, Any] = {"path": item.path, "lines": item.file.lines, "level": level}
    if functions:  # Where it could be split, without reading it all first
        finding["functions"] = [f"{u.name} {_span(u)}: {u.size}" for u in functions[:MAX_OUTLINE]]
        if len(functions) > MAX_OUTLINE:
            finding["more_functions"] = len(functions) - MAX_OUTLINE
    return finding


def _uncovered(report: Report | None, item: Item, level: str) -> dict[str, Any]:
    finding: dict[str, Any] = {"path": item.path, "level": level}
    coverage = report.files.get(item.path) if report is not None else None
    if coverage is None:
        return finding
    covered, executable = coverage.share()
    finding["covered"] = f"{100 * covered // max(executable, 1)}%: {covered} of {executable} lines"
    runs = coverage.missing()
    finding["not_run"] = ", ".join(f"{a}-{b}" if a != b else str(a) for a, b in runs)
    return finding


def _span(unit: Unit) -> str:
    return f"{unit.opens_at}-{unit.opens_at + unit.size - 1}"
