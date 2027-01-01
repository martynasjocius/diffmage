import contextlib
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from textual.app import App
from textual.worker import WorkerCancelled

from diffmage.git import Repo
from diffmage.store import Store
from diffmage.workspace import LocalWorkspace

Git = Callable[..., None]


async def work_done(app: App[None]) -> None:
    """Wait for what runs in the background. A look for changes that a newer one replaced ends as
    cancelled, as on a slow computer: the newer one is waited for too. A failure is still raised."""
    for worker in list(app.workers):
        with contextlib.suppress(WorkerCancelled):
            await worker.wait()


@pytest.fixture(autouse=True)
def private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never touch real data or settings."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    # No Git maintenance in the background after a commit: its lock file comes and goes meanwhile
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "maintenance.auto")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "false")
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)


@pytest.fixture(autouse=True)
def no_timer(monkeypatch: pytest.MonkeyPatch) -> None:
    """The reader looks for changes only when a test does something that makes it."""
    monkeypatch.setattr("diffmage.app.POLL_SECONDS", 3600)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


@pytest.fixture
def git(root: Path) -> Git:
    def run(*args: str) -> None:
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", *identity, *args], cwd=root, check=True, capture_output=True)

    run("init", "-q")
    return run


@pytest.fixture
def workspace(root: Path, git: Git) -> LocalWorkspace:
    repo = Repo.find(root)
    store = Store.for_repo(repo)
    assert store is not None
    return LocalWorkspace(repo, store)
