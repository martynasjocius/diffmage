"""Running the project's tests for a coverage report: where reports are, finding one, the
question asked first, and following and stopping a run. The run itself is a worker of the Map's
pane, which shows its progress.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path

from rich.text import Text

from diffmage.map_coverage import Report, ReportError, read_report
from diffmage.map_tests import UNKNOWN, Plan, Unsupported, plan
from diffmage.overlays import ListOverlay
from diffmage.text import sanitize

TESTS_TIMEOUT = 30 * 60  # Seconds; longer is a run that is stuck


@dataclass(frozen=True, slots=True)
class Place:
    """Where the working tree is, and diffmage's own folder for its reports."""

    root: Path
    own: Path


@dataclass(frozen=True, slots=True)
class Found:
    report: Report | None
    problem: str  # A report found and not read, or a run that went wrong
    is_local: bool
    plan: Plan | None
    how: str  # How to get a report, as the panel says it


def find_report(place: Place | None, paths: list[str]) -> Found:
    """The report, and how a new one would be made. Only reads files: nothing is run."""
    if place is None:
        return Found(None, "", False, None, "")
    report, problem = None, ""
    try:
        report = read_report(place.root, paths, place.own)
    except ReportError as error:
        problem = str(error)
    try:
        found_plan = plan(place.root, place.own)
    except Unsupported as error:
        return Found(report, problem, True, None, str(error))
    if found_plan is None:
        return Found(report, problem, True, None, UNKNOWN)
    how = "" if found_plan.is_ready else "tools are missing: r says which"
    return Found(report, problem, True, found_plan, how)


def stop(process: subprocess.Popen[bytes]) -> None:
    """The run and everything it started."""
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        with contextlib.suppress(OSError):
            os.killpg(process.pid, signal.SIGKILL)


PERCENT = re.compile(r"\[\s*(\d{1,3})%\]")  # pytest's "[ 45%]" at the end of its lines


def how_far(log: Path | None) -> tuple[int | None, str]:
    """From the end of the tests' output so far: the percent done, where the runner says it
    (pytest does), and its last line, whatever the runner."""
    if log is None:
        return None, ""
    try:
        with log.open("rb") as output:
            output.seek(max(0, output.seek(0, os.SEEK_END) - 4096))
            tail = output.read().decode(errors="replace")
    except OSError:
        return None, ""
    lines = [x.strip() for x in tail.splitlines() if x.strip()]
    percent = next((int(m.group(1)) for x in reversed(lines) if (m := PERCENT.search(x))), None)
    return percent, sanitize(lines[-1])[:200] if lines else ""


def last_line(log: Path) -> str:
    try:
        lines = [x for x in log.read_text(errors="replace").splitlines() if x.strip()]
    except OSError:
        return "no output"
    return sanitize(lines[-1].strip())[:200] if lines else "no output"


class ConfirmTests(ListOverlay[Plan]):
    """The stack, the tools it needs and whether each is installed, and the exact command."""

    def __init__(self, plan: Plan, root: Path) -> None:
        self._plan = plan
        text = Text()
        text.append(f"{plan.stack}\n", "bold")
        for tool in plan.tools:
            if tool.found:
                text.append("  ✓ ", "green").append(f"{tool.name} installed\n")
            else:
                text.append("  ✗ ", "red").append(f"{tool.name} not found")
                text.append(f" · install: {tool.install}\n" if tool.install else "\n", "dim")
        text.append("\nRuns, in ").append(sanitize(_home(str(root))), "cyan").append(":\n")
        text.append(f"  {sanitize(_home(shlex.join(plan.command)))}\n", "cyan")
        text.append("The report is kept with diffmage's data, not in the repository. ", "dim")
        text.append("The tests may write what they always do, such as caches.", "dim")
        if plan.note:
            text.append(f"\n{plan.note}", "dim")
        ready = plan.is_ready
        super().__init__(
            "Run the tests for coverage?" if ready else "Coverage needs tools that are missing",
            [Text("Run"), Text("Not now")] if ready else [Text("OK")],
            "enter choose   q back",
            text,
        )

    def on_mount(self) -> None:
        super().on_mount()
        self.query_one(".panel").add_class("commit", "tests")  # As tall as what it says

    def choose(self, index: int) -> None:
        self.dismiss(self._plan if index == 0 and self._plan.is_ready else None)


def _home(text: str) -> str:
    """The home folder as ~, only as shown: diffmage's data folder is long, and the command is
    run as it is, never through a shell."""
    home = str(Path.home())
    return text.replace(home + os.sep, "~" + os.sep) if len(home) > 1 else text
