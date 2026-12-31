"""The checkout diffmage runs from, and whether its install still has what that needs.

`uv tool install --editable` takes new code at once but keeps the packages of the day it was
installed, so a dependency added later is missing until it is installed again. `./diffmage`, which
the plugin runs, syncs them on every start and never lacks one. Only the names are compared: a
missing package is what breaks; a version that moved on is uv's business.

When some are missing, the reader asks in the terminal before its screen is drawn, where the
command would be run by hand and uv's output reads as usual; then starts again, with them. Run as
`./diffmage` from a checkout with no `diffmage` on the PATH, it offers once to put one there.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

from diffmage.store import data_home

CHECKOUT = Path(__file__).resolve().parents[2]  # The folder holding pyproject.toml, if any
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # A requirement's name, before [extras] or >=
AGAIN = "DIFFMAGE_INSTALLED_AGAIN"  # Set for the restart: never asked twice in a row
DECLINED = "path-declined"  # In the data folder: "n" to the PATH, asked once and never again


def checkout_project() -> dict[str, Any]:
    """The [project] table of the checkout's pyproject.toml, or {} when not run from one."""
    project: dict[str, Any] = {}
    with contextlib.suppress(OSError, ValueError):
        source = (CHECKOUT / "pyproject.toml").read_text(encoding="utf-8")
        project = tomllib.loads(source).get("project", {})
    return project if project.get("name") == "diffmage" else {}


def missing() -> list[str]:
    """The checkout's dependencies this install does not have, in its order."""
    names = [m.group() for r in checkout_project().get("dependencies", []) if (m := NAME.match(r))]
    absent: list[str] = []
    for name in names:
        try:
            version(name)
        except PackageNotFoundError:
            absent.append(name)
    return absent


def missing_text(absent: list[str]) -> str:
    """What is missing, three names then how many more, and the command that installs them."""
    names = ", ".join(absent[:3]) + (f" and {len(absent) - 3} more" if len(absent) > 3 else "")
    count = f"{len(absent)} package{'s' * (len(absent) != 1)}"
    release = checkout_project().get("version", "")
    who = f"diffmage {release}" if release else "diffmage"
    return f"{who} needs {count} this install lacks: {names}.\n  {shlex.join(reinstall_command())}"


def reinstall_command() -> list[str]:
    return ["uv", "tool", "install", "--editable", str(CHECKOUT), "--force"]


def _run(command: list[str]) -> int:
    return subprocess.run(command, check=False).returncode  # Its output in the terminal, as usual


def _restart(argv: Sequence[str]) -> None:
    os.execvp(argv[0], list(argv))  # The same command again: now with the new packages


def offer(
    ask: Callable[[str], str] = input,
    run: Callable[[list[str]], int] = _run,
    restart: Callable[[Sequence[str]], None] = _restart,
    interactive: bool | None = None,
) -> None:
    """Before the reader starts: when this install lacks a package, offer to install it, then
    start again with the same arguments. "n" starts without it; files whose grammar is missing
    then stay whole. Without a terminal to ask in, it only says so. Exits when uv fails."""
    absent = missing()
    if not absent:
        return
    said = missing_text(absent)
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not interactive or os.environ.get(AGAIN):  # Installed, and still lacking: say, not loop
        print(said, file=sys.stderr)
        return
    print(said)
    try:
        answer = ask("Install them now? [Y/n] ").strip().lower()
    except EOFError:
        answer = "n"
    except KeyboardInterrupt:
        print()
        raise SystemExit(130) from None
    if answer in ("n", "no"):
        print("Starting without them: files in those languages are not split into functions.")
        return
    try:
        status = run(reinstall_command())
    except OSError as error:  # No uv on the PATH
        raise SystemExit(f"Not installed: {error}. diffmage did not start.") from None
    if status != 0:
        raise SystemExit(f"Not installed: uv exited with {status}. diffmage did not start.")
    os.environ[AGAIN] = "1"
    restart(sys.argv)


def path_command() -> list[str]:
    return ["uv", "tool", "install", "--editable", str(CHECKOUT)]


def from_checkout() -> bool:
    """Whether this runs in the checkout's own environment, as `./diffmage` runs it."""
    return Path(sys.prefix).resolve() == (CHECKOUT / ".venv").resolve()


def on_path() -> bool:
    """Whether a `diffmage` is on the PATH, not counting the checkout's own, which `uv run`
    puts there for the run."""
    own = (CHECKOUT / ".venv" / "bin").resolve()
    folders = [f for f in os.environ.get("PATH", "").split(os.pathsep) if f]
    others = [f for f in folders if Path(f).resolve() != own]
    return shutil.which("diffmage", path=os.pathsep.join(others)) is not None


def offer_path(
    ask: Callable[[str], str] = input,
    run: Callable[[list[str]], int] = _run,
    interactive: bool | None = None,
) -> None:
    """Run as `./diffmage` with no `diffmage` on the PATH: offer, once, to put one there, then
    go on to the reader either way. "n" is remembered outside the repository."""
    declined = data_home() / DECLINED
    if not from_checkout() or on_path() or declined.exists():
        return
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    if not interactive:
        return  # Asked the next time there is a terminal to ask in
    print("diffmage is not on your PATH, so it runs only as ./diffmage from here.")
    print(f"  {shlex.join(path_command())}")
    try:
        answer = ask("Put it on your PATH? [Y/n] ").strip().lower()
    except EOFError:
        answer = "n"
    except KeyboardInterrupt:
        print()
        raise SystemExit(130) from None
    if answer in ("n", "no"):
        with contextlib.suppress(OSError):
            declined.parent.mkdir(parents=True, exist_ok=True)
            declined.write_text("Not asked again whether to put diffmage on the PATH.\n")
        print("Not asked again. The command above does it any time.")
        return
    try:
        status = run(path_command())
    except OSError as error:  # No uv on the PATH
        print(f"Not installed: {error}. Starting from here.")
        return
    if status != 0:  # The reader still starts: the PATH is a convenience
        print(f"Not installed: uv exited with {status}. Starting from here.")
