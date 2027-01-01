import json
from pathlib import Path

import pytest

from diffmage import config, setup
from diffmage.commands import run_command
from diffmage.store import entries
from diffmage.workspace import LocalWorkspace
from tests.test_local import call


@pytest.fixture
def agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stand-ins that only record how they were called."""
    tools = tmp_path / "bin"
    tools.mkdir()
    for name in ("claude", "codex"):
        (tools / name).write_text(f'#!/bin/sh\necho "{name} $*" >> {tmp_path}/calls\n')
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    (tmp_path / "codex").mkdir()
    return tmp_path


def test_codex_setup_keeps_other_hooks_and_is_reversible(agents: Path) -> None:
    path = agents / "codex/hooks.json"
    other = {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "other"}]}]}}
    path.write_text(json.dumps(other))
    old = agents / "codex/skills/diffmage-messages/SKILL.md"  # From an earlier version
    old.parent.mkdir(parents=True)
    old.write_text("name: diffmage-messages")
    for _ in range(2):  # Twice must not add twice.
        setup.run("codex", remove=False, confirm=lambda _: True)
    added = json.loads(path.read_text())["hooks"]
    assert len(added["SessionStart"]) == 2 and len(added["Stop"]) == 1
    assert not old.parent.exists()
    skill = agents / "codex/skills/diffmage-on/SKILL.md"
    assert "name: diffmage-on" in skill.read_text()
    assert list((agents / "codex").glob("hooks.json.*.bak"))
    setup.run("codex", remove=True, confirm=lambda _: True)
    assert json.loads(path.read_text()) == other
    assert not skill.parent.exists()


def test_setup_asks_first(agents: Path) -> None:
    setup.run("claude", remove=False, confirm=lambda _: False)
    assert not (agents / "calls").exists()
    setup.run("claude", remove=False, confirm=lambda _: True)
    assert "plugin install diffmage@diffmage" in (agents / "calls").read_text()


def test_damaged_hooks_are_not_touched(agents: Path) -> None:
    path = agents / "codex/hooks.json"
    path.write_text("{damaged")
    with pytest.raises(setup.SetupError):
        setup.run("codex", remove=False, confirm=lambda _: True)
    assert path.read_text() == "{damaged"


def test_always_active_repositories(
    workspace: LocalWorkspace,
    root: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    start = {"hook_event_name": "SessionStart"}
    assert call(start, "session", capsys=capsys) is None
    path = tmp_path / "config/diffmage/config.toml"
    path.parent.mkdir(parents=True)
    path.write_text(f'[activate]\nalways = ["{root}"]\n')
    answer = call(start, "session", capsys=capsys)
    assert "s1" in answer["hookSpecificOutput"]["additionalContext"]
    # Turned off by hand, it stays off when the session resumes.
    call({"tool_name": "x__deactivate"}, "activation")
    assert call(start, "session", capsys=capsys) is None


def test_settings_of_one_repository(workspace: LocalWorkspace, tmp_path: Path) -> None:
    (workspace.store.folder / "config.toml").write_text('[explain]\ndetail = "brief"\n')
    assert config.load(workspace.store.folder).explain.detail == "brief"
    assert config.load().explain.detail == "normal"
    for bad in ('[keys]\nfly = "x"', "[keys]\ndown = 1", "[activate]\nalways = 1", "view = 1"):
        (workspace.store.folder / "config.toml").write_text(bad)
        with pytest.raises(config.ConfigError):
            config.load(workspace.store.folder)


def test_showing_and_forgetting_data(
    workspace: LocalWorkspace,
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (root / "a.py").write_text("x\n")
    workspace.add_mark(workspace.file("a.py"), 0, 0, "hm")

    def answer(text: str) -> None:
        def reply(_question: str) -> str:
            return text

        monkeypatch.setattr("builtins.input", reply)

    monkeypatch.chdir(root)
    run_command(["data"])
    assert "1 mark" in capsys.readouterr().out
    answer("n")
    run_command(["forget"])
    assert len(entries()) == 1
    answer("y")
    run_command(["forget"])
    assert entries() == []


def test_errors_are_short(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit):
        run_command([])
    assert capsys.readouterr().err.startswith("diffmage: ")
