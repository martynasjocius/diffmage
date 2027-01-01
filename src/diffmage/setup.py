"""Connecting diffmage to an agent, and disconnecting it.

Shows what it will do and asks first. Backs up every file it changes.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

SOURCE = Path(__file__).resolve().parents[2]
MARKER = "diffmage"
SKILLS = ("on", "off", "explain", "marks", "map")
RETIRED_SKILLS = ("messages",)  # Earlier versions added these; removed on setup too


class SetupError(Exception):
    """Nothing more was changed. The message says why."""


def run(agent: str, remove: bool, confirm: Callable[[str], bool] | None = None) -> None:
    steps = _claude(remove) if agent == "claude" else _codex(remove)
    print(f"{'Remove diffmage from' if remove else 'Connect diffmage to'} {agent}:\n")
    for text, _ in steps:
        print(f"  - {text}")
    print()
    if not (confirm or _ask)("Continue?"):
        print("Nothing changed.")
        return
    for _, action in steps:
        action()
    print("Done. Restart open agent sessions.")
    if agent == "codex" and not remove:
        print("In Codex, run /hooks once and trust the diffmage hooks.")


def launcher() -> str:
    path = SOURCE / "diffmage"
    if path.is_file():
        return str(path)
    found = shutil.which("diffmage")
    if found is None:
        raise SetupError("Cannot find the diffmage command")
    return found


_Step = tuple[str, Callable[[], None]]


def _claude(remove: bool) -> list[_Step]:
    if not (SOURCE / ".claude-plugin/marketplace.json").is_file():
        raise SetupError("The Claude plugin is only in a source checkout. Run ./diffmage there.")
    if remove:
        return [
            _command("claude", "plugin", "uninstall", "diffmage@diffmage"),
            _command("claude", "plugin", "marketplace", "remove", "diffmage"),
        ]
    return [
        _command("claude", "plugin", "marketplace", "add", str(SOURCE)),
        _command("claude", "plugin", "install", "diffmage@diffmage"),
    ]


def _codex(remove: bool) -> list[_Step]:
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if remove:
        return [
            _command("codex", "mcp", "remove", "diffmage"),
            (f"remove diffmage hooks from {home / 'hooks.json'}", lambda: _hooks(home, False)),
            (f"remove {home / 'skills'}/diffmage-*", lambda: _remove_skills(home)),
        ]
    return [
        _command("codex", "mcp", "add", "diffmage", "--", launcher(), "mcp"),
        (f"add hooks to {home / 'hooks.json'} (backed up)", lambda: _hooks(home, True)),
        (f"add skills to {home / 'skills'}/diffmage-*", lambda: _add_skills(home)),
    ]


def _command(*command: str) -> _Step:
    def action() -> None:
        try:
            done = subprocess.run(command, check=False)
        except FileNotFoundError as error:
            raise SetupError(f"{command[0]} is not installed") from error
        if done.returncode != 0:
            raise SetupError(f"Failed: {shlex.join(command)}")

    return f"run {shlex.join(command)}", action


def _hooks(home: Path, add: bool) -> None:
    path = home / "hooks.json"
    try:
        config: dict[str, Any] = json.loads(path.read_text()) if path.exists() else {}
    except ValueError as error:
        raise SetupError(f"{path} is not valid JSON; not touching it") from error
    if path.exists():
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        shutil.copy2(path, path.with_name(f"hooks.json.{stamp}.bak"))
    hooks: dict[str, Any] = config.setdefault("hooks", {})
    for event in list(hooks):
        hooks[event] = [group for group in hooks[event] if not _is_ours(group)]
        if not hooks[event]:
            del hooks[event]
    if add:
        for event, kind in (
            ("Stop", "stop"),
            ("SessionStart", "session"),
            ("SessionEnd", "session"),
        ):
            command = f"{shlex.quote(launcher())} hook {kind} codex"
            entry = {"type": "command", "command": command, "timeout": 20}
            hooks.setdefault(event, []).append({"hooks": [entry]})
    temporary = path.with_name("hooks.json.new")
    temporary.write_text(json.dumps(config, indent=2) + "\n")
    temporary.replace(path)


def _is_ours(group: Any) -> bool:
    text = json.dumps(group)
    return MARKER in text and " hook " in text


def _add_skills(home: Path) -> None:
    _remove_skills(home, RETIRED_SKILLS)
    for name in SKILLS:
        text = (SOURCE / "plugin/skills" / name / "SKILL.md").read_text()
        folder = home / "skills" / f"diffmage-{name}"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(text.replace(f"name: {name}", f"name: diffmage-{name}", 1))


def _remove_skills(home: Path, names: Sequence[str] = (*SKILLS, *RETIRED_SKILLS)) -> None:
    for name in names:
        folder = home / "skills" / f"diffmage-{name}"
        (folder / "SKILL.md").unlink(missing_ok=True)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()


def _ask(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}
    except (EOFError, KeyboardInterrupt):
        return False
