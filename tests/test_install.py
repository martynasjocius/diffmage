"""An editable install keeps the packages of the day it was made: diffmage says what it lacks."""

from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from diffmage import install


def test_a_checkout_s_dependencies_are_all_installed_here() -> None:
    assert install.checkout_project()["name"] == "diffmage"
    assert install.missing() == []  # The test run's own environment, synced by uv


def test_a_dependency_added_after_installing_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    project: dict[str, Any] = {
        "name": "diffmage",
        "dependencies": ["textual>=8.2,<9", "tree-sitter-cobol>=1", "mcp[cli]>=2"],
    }
    monkeypatch.setattr(install, "checkout_project", lambda: project)
    assert install.missing() == ["tree-sitter-cobol"]  # Names only, without extras or versions
    said = install.missing_text(["a", "b", "c", "d", "e"])
    assert "needs 5 packages this install lacks: a, b, c and 2 more." in said


def test_not_from_a_checkout_nothing_is_compared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install, "CHECKOUT", install.CHECKOUT / "nowhere")
    assert install.checkout_project() == {} and install.missing() == []


class Terminal:
    """What the question was answered, what ran, and what started again."""

    def __init__(self, answer: str = "", status: int = 0) -> None:
        self.answer, self.status = answer, status
        self.asked: list[str] = []
        self.ran: list[list[str]] = []
        self.restarted: list[list[str]] = []

    def ask(self, prompt: str) -> str:
        self.asked.append(prompt)
        return self.answer

    def run(self, command: list[str]) -> int:
        self.ran.append(command)
        return self.status

    def restart(self, argv: Sequence[str]) -> None:
        self.restarted.append(list(argv))

    def offer(self, interactive: bool = True) -> None:
        install.offer(self.ask, self.run, self.restart, interactive)


@pytest.fixture
def lacking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install, "missing", lambda: ["tree-sitter-go"])
    monkeypatch.delenv(install.AGAIN, raising=False)
    monkeypatch.setattr(sys, "argv", ["diffmage", "review"])


@pytest.mark.usefixtures("lacking")
@pytest.mark.parametrize("answer", ["", "y", "Yes"])
def test_enter_installs_them_and_starts_again(
    answer: str, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal = Terminal(answer)
    terminal.offer()
    said = capsys.readouterr().out
    assert "needs 1 package this install lacks: tree-sitter-go." in said
    assert f"  uv tool install --editable {install.CHECKOUT} --force" in said  # To run by hand
    assert terminal.asked == ["Install them now? [Y/n] "]
    assert terminal.ran == [install.reinstall_command()]
    assert terminal.restarted == [["diffmage", "review"]]  # The same command, with them now
    assert os.environ[install.AGAIN] == "1"


@pytest.mark.usefixtures("lacking")
def test_no_starts_without_them(capsys: pytest.CaptureFixture[str]) -> None:
    terminal = Terminal("n")
    terminal.offer()
    assert terminal.ran == [] and terminal.restarted == []
    assert "Starting without them" in capsys.readouterr().out


@pytest.mark.usefixtures("lacking")
def test_when_uv_fails_diffmage_does_not_start() -> None:
    terminal = Terminal("", status=2)
    with pytest.raises(SystemExit, match=r"uv exited with 2\. diffmage did not start"):
        terminal.offer()
    assert terminal.restarted == []


@pytest.mark.usefixtures("lacking")
def test_without_a_terminal_or_after_installing_it_only_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    terminal = Terminal()
    terminal.offer(interactive=False)  # A script, or output piped elsewhere
    monkeypatch.setenv(install.AGAIN, "1")
    terminal.offer()  # Installed and started again, and still lacking: never a loop
    assert terminal.asked == [] and terminal.ran == []
    assert capsys.readouterr().err.count("lacks: tree-sitter-go") == 2


def test_with_nothing_missing_nothing_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install, "missing", list[str])
    terminal = Terminal()
    terminal.offer()
    assert terminal.asked == []


@pytest.fixture
def unlisted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Run as ./diffmage, with no diffmage on the PATH, and nothing remembered yet."""
    monkeypatch.setattr(install, "from_checkout", lambda: True)
    monkeypatch.setattr(install, "on_path", lambda: False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))


@pytest.mark.usefixtures("unlisted")
def test_run_from_a_checkout_it_offers_the_path_once(capsys: pytest.CaptureFixture[str]) -> None:
    terminal = Terminal("")
    install.offer_path(terminal.ask, terminal.run, interactive=True)
    said = capsys.readouterr().out
    assert "diffmage is not on your PATH" in said
    assert f"  uv tool install --editable {install.CHECKOUT}\n" in said  # Not --force
    assert terminal.asked == ["Put it on your PATH? [Y/n] "]
    assert terminal.ran == [install.path_command()]


@pytest.mark.usefixtures("unlisted")
def test_no_to_the_path_is_remembered(tmp_path: Path) -> None:
    terminal = Terminal("n")
    install.offer_path(terminal.ask, terminal.run, interactive=True)
    install.offer_path(terminal.ask, terminal.run, interactive=True)
    assert len(terminal.asked) == 1 and terminal.ran == []  # Asked once, never again
    assert (tmp_path / "diffmage" / install.DECLINED).exists()  # Outside the repository


@pytest.mark.usefixtures("unlisted")
def test_a_failed_path_install_still_starts(capsys: pytest.CaptureFixture[str]) -> None:
    terminal = Terminal("y", status=1)
    install.offer_path(terminal.ask, terminal.run, interactive=True)  # Returns: no SystemExit
    assert "uv exited with 1. Starting from here." in capsys.readouterr().out


@pytest.mark.usefixtures("unlisted")
def test_the_path_is_not_offered_when_it_is_not_needed(monkeypatch: pytest.MonkeyPatch) -> None:
    terminal = Terminal()
    install.offer_path(terminal.ask, terminal.run, interactive=False)  # No terminal: next time
    monkeypatch.setattr(install, "on_path", lambda: True)  # Any diffmage there already
    install.offer_path(terminal.ask, terminal.run, interactive=True)
    monkeypatch.setattr(install, "on_path", lambda: False)
    monkeypatch.setattr(install, "from_checkout", lambda: False)  # A tool install itself
    install.offer_path(terminal.ask, terminal.run, interactive=True)
    assert terminal.asked == []


def test_the_checkout_s_own_diffmage_does_not_count_as_on_the_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """uv run puts .venv/bin on the PATH for the run: that is not one the user has."""
    monkeypatch.setenv("PATH", str(install.CHECKOUT / ".venv" / "bin"))
    assert not install.on_path()
    assert install.from_checkout()  # The tests run in the checkout's environment
