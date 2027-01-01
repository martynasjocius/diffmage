"""Committing what is staged, pushing, and reading commits and pull requests."""

import shutil
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widgets import OptionList, Static

from diffmage import commit, mcp_server, pull_request, spinner
from diffmage.app import DiffmageApp
from diffmage.code_view import CodeView
from diffmage.commit import CommitError
from diffmage.commit_overlays import CommitDialog, ConfirmPull, ConfirmPush, StageAll
from diffmage.config import Commit, Config
from diffmage.git import GitError, Repo, Tracking
from diffmage.header import tracking_label
from diffmage.model import SourceFile
from diffmage.overlays import VimList, Working
from diffmage.sample import sample_workspace
from diffmage.store import Store, moved_from, write_entry
from diffmage.workspace import LocalWorkspace, open_commit
from tests.conftest import Git


@pytest.fixture(autouse=True)
def identity(git: Git) -> None:
    git("config", "user.name", "t")
    git("config", "user.email", "t@example.com")


@pytest.fixture
def base(root: Path, git: Git) -> None:
    for name in ("a.py", "b.py"):
        (root / name).write_text("one\ntwo\nthree\n")
    git("add", "-A")
    git("commit", "-qm", "base")


def out(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def review(workspace: LocalWorkspace, *paths: str) -> None:
    for path in paths:
        file = workspace.file(path)
        workspace.set_reviewed(file, frozenset(range(len(file.lines))))


def ready(workspace: LocalWorkspace) -> dict[str, SourceFile]:
    return commit.ready_files(commit.candidates(workspace, workspace.scan().changed))


def commit_staged(workspace: LocalWorkspace, root: Path, message: str = "x") -> commit.Committed:
    return commit.commit(workspace, message, runner(root), workspace.scan().changed)


def runner(root: Path) -> commit.Runner:
    return commit.runner(root)


def test_what_is_staged_is_committed(
    workspace: LocalWorkspace, root: Path, git: Git, base: None
) -> None:
    (root / "a.py").write_text("one\n2\nthree\n")
    (root / "b.py").write_text("one\n2\nthree\n")
    (root / "a b.py").write_text("space\n")
    git("add", "a.py", "a b.py")
    done = commit_staged(workspace, root, "Message")
    assert done.differs == ()
    assert out(root, "log", "-1", "--format=%B") == "Message"
    assert set(out(root, "show", "--name-only", "--format=").splitlines()) == {"a.py", "a b.py"}
    assert out(root, "status", "--porcelain") == "M b.py"


def test_no_review_is_needed_and_only_the_staged_part_goes(
    workspace: LocalWorkspace, root: Path, git: Git, base: None
) -> None:
    (root / "a.py").write_text("one\n2\nthree\n")
    git("add", "a.py")
    (root / "a.py").write_text("one\n2\n3\n")  # Edited again after staging
    commit_staged(workspace, root)
    assert out(root, "show", "HEAD:a.py") == "one\n2\nthree"
    assert out(root, "status", "--porcelain") == "M a.py"


def test_deleting_a_file(workspace: LocalWorkspace, root: Path, git: Git, base: None) -> None:
    git("rm", "-q", "a.py")
    commit_staged(workspace, root)
    assert out(root, "ls-files") == "b.py"


@pytest.mark.parametrize("edited_first", [False, True])
def test_staging_a_folder_replaced_by_a_link(
    workspace: LocalWorkspace, root: Path, git: Git, base: None, edited_first: bool
) -> None:
    """`git add` refuses the old path: it is "beyond a symbolic link"."""
    for folder in ("old", "shared"):
        (root / folder / "deep").mkdir(parents=True)
        (root / folder / "deep/c*.py").write_text(f"{folder}\n")
    git("add", "-A")
    git("commit", "-qm", "folders")
    if edited_first:  # Then the index differs from both the commit and the link's target
        (root / "old/deep/c*.py").write_text("staged\n")
        git("add", "-A")
    shutil.rmtree(root / "old")
    (root / "old").symlink_to("shared")
    (root / "a.py").unlink()
    (root / "b.py").write_text("new\n")

    unstaged = list(workspace.scan().unstaged)
    assert "old/deep/c*.py" in unstaged
    commit.stage(workspace.repo, unstaged)
    assert not workspace.scan().unstaged
    commit_staged(workspace, root)
    assert out(root, "ls-files") == "b.py\nold\nshared/deep/c*.py"
    assert (root / "shared/deep/c*.py").read_text() == "shared\n"
    assert out(root, "status", "--porcelain") == ""


def test_first_commit(workspace: LocalWorkspace, root: Path, git: Git) -> None:
    (root / "a.py").write_text("x\n")
    git("add", "a.py")
    commit_staged(workspace, root)
    assert out(root, "rev-list", "--count", "HEAD") == "1"


def test_nothing_staged_or_no_message(workspace: LocalWorkspace, root: Path, base: None) -> None:
    (root / "a.py").write_text("one\n2\nthree\n")
    with pytest.raises(CommitError, match="Nothing staged"):
        commit_staged(workspace, root)
    with pytest.raises(CommitError, match="empty"):
        commit_staged(workspace, root, " ")


def test_what_stands_in_the_way(workspace: LocalWorkspace, root: Path, base: None) -> None:
    (root / "a.py").write_text("1\n2\nthree\n")
    (root / "b.py").write_text("one\ntwo\n3\n")
    (root / "binary").write_bytes(b"\0")
    workspace.set_reviewed(workspace.file("a.py"), frozenset({0}))
    review(workspace, "b.py")
    workspace.add_mark(workspace.file("b.py"), 0, 0, "hm")
    found = {
        c.file.path: c.problems for c in commit.candidates(workspace, workspace.scan().changed)
    }
    assert "not reviewed" in found["a.py"][0]
    assert found["b.py"] == ("open marks",)
    assert found["binary"] == ("cannot be reviewed here",)
    (mark,) = workspace.all_marks()
    workspace.store.set_handled(mark.id)
    assert list(ready(workspace)) == ["b.py"]


def test_a_refusing_hook_changes_nothing(
    workspace: LocalWorkspace, root: Path, git: Git, base: None
) -> None:
    hook = root / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho 'lint: 2 problems'\nexit 1\n")
    hook.chmod(0o755)
    (root / "a.py").write_text("one\n2\nthree\n")
    git("add", "a.py")
    with pytest.raises(CommitError, match=r"(?s)did not commit.*lint: 2 problems"):  # Says why
        commit_staged(workspace, root)
    assert out(root, "diff", "--cached", "--name-only") == "a.py"
    assert (root / "a.py").read_text() == "one\n2\nthree\n"


def test_a_hook_that_changes_code_is_reported(
    workspace: LocalWorkspace, root: Path, git: Git, base: None
) -> None:
    hook = root / ".git/hooks/pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho formatted >> a.py\ngit add a.py\n")
    hook.chmod(0o755)
    (root / "a.py").write_text("one\n2\nthree\n")
    git("add", "a.py")
    done = commit_staged(workspace, root)
    assert done.differs == ("a.py",)


# Push


def test_push(workspace: LocalWorkspace, root: Path, git: Git, base: None, tmp_path: Path) -> None:
    with pytest.raises(CommitError, match="no remote"):
        commit.outgoing(workspace.repo)
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "r.git")], check=True)
    git("remote", "add", "origin", str(tmp_path / "r.git"))
    git("switch", "-qc", "feat/x")
    push = commit.outgoing(workspace.repo)
    assert (push.remote, push.branch, len(push.commits), push.is_new_branch) == (
        "origin",
        "feat/x",
        1,
        True,
    )
    assert runner(root)(push.command).status == 0
    push = commit.outgoing(workspace.repo)
    assert (push.commits, push.is_new_branch) == ((), False)
    # Rewritten history would need force, which is never used.
    git("commit", "-q", "--amend", "-m", "rewritten")
    assert runner(root)(commit.outgoing(workspace.repo).command).status != 0
    git("switch", "-q", "--detach")
    with pytest.raises(CommitError, match="Not on a branch"):
        commit.outgoing(workspace.repo)


def test_ahead_and_behind(
    workspace: LocalWorkspace, root: Path, git: Git, base: None, tmp_path: Path
) -> None:
    repo = workspace.repo
    assert repo.tracking().ahead is None  # No remote yet
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "r.git")], check=True)
    git("remote", "add", "origin", str(tmp_path / "r.git"))
    git("push", "-q", "-u", "origin", "HEAD")
    branch = repo.tracking().branch
    assert repo.tracking() == Tracking(branch, 0, 0)
    git("commit", "-q", "--allow-empty", "-m", "mine")
    assert repo.tracking() == Tracking(branch, 1, 0)
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "r.git"), str(other)], check=True)
    for args in (["config", "user.name", "o"], ["config", "user.email", "o@example.com"]):
        subprocess.run(["git", *args], cwd=other, check=True)
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "theirs"], cwd=other, check=True)
    subprocess.run(["git", "push", "-q"], cwd=other, check=True)
    assert repo.tracking() == Tracking(branch, 1, 0)  # Not fetched yet
    git("fetch", "-q")
    assert repo.tracking() == Tracking(branch, 1, 1)
    assert workspace.scan().tracking == Tracking(branch, 1, 1)
    git("switch", "-q", "--detach")
    assert repo.tracking() == Tracking("")


def test_the_tracking_label() -> None:
    assert str(tracking_label(Tracking("main", 0, 0))) == "  main ✓"
    assert str(tracking_label(Tracking("main", 2, 1))) == "  main ↑2 ↓1"
    assert str(tracking_label(Tracking("main", 0, 3))) == "  main ↓3"
    assert str(tracking_label(Tracking("feat/x"))) == "  feat/x no upstream"
    assert str(tracking_label(Tracking(""))) == "  detached no upstream"
    assert str(tracking_label(Tracking("b" * 41, 1, 0))) == f"  {'b' * 41} ↑1"  # Whole, at 41
    assert str(tracking_label(Tracking("b" * 50, 1, 0))) == f"  {'b' * 40}… ↑1"


# Messages


def test_proposed_messages(
    workspace: LocalWorkspace, root: Path, base: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    (root / "a.py").write_text("one\n2\nthree\n")
    (root / "b.py").write_text("secret\n")
    mark = mcp_server.get_commit()["fingerprint"]
    with pytest.raises(ValueError, match="not reviewed"):
        mcp_server.propose_messages(mark, ["a", "b", "c"])
    review(workspace, "a.py")
    offer = mcp_server.get_commit()
    assert [f["path"] for f in offer["files"]] == ["a.py"]
    assert offer["recent_messages_for_style"] == ["base"]
    with pytest.raises(ValueError, match="3 to 5"):
        mcp_server.propose_messages(offer["fingerprint"], ["a"])
    with pytest.raises(ValueError, match="different now"):
        mcp_server.propose_messages("old", ["a", "b", "c"])
    mcp_server.propose_messages(offer["fingerprint"], ["a", "b", "c"])
    assert workspace.store.proposal(root) == (offer["fingerprint"], ["a", "b", "c"])


def fake_model(tmp_path: Path, reply: str = "First\\nSecond\\nThird", wait: float = 0) -> Config:
    """A stand-in for claude: checks it was given the staged diff, and answers."""
    script = tmp_path / "model.py"
    script.write_text(
        "import sys, time\n"
        f"time.sleep({wait})\n"
        "text = sys.stdin.read()\n"
        "assert '<diff>' in text and 'a.py' in text\n"
        f"print('{reply}')\n"
    )
    return Config(commit=Commit(suggest=f"{sys.executable} {script}"))


async def settle(pilot: Pilot[None]) -> None:
    await pilot.pause()
    await pilot.app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
    await pilot.pause()


async def test_committing_with_a_suggested_message(
    workspace: LocalWorkspace,
    root: Path,
    git: Git,
    base: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (root / "a.py").write_text("one\n2\nthree\n")
    (root / "b.py").write_text("one\n2\nthree\n")
    git("add", "a.py")
    app = DiffmageApp(workspace, fake_model(tmp_path, wait=1))
    async with app.run_test(size=(65, 28)) as pilot:
        await pilot.press("c")
        await settle(pilot)
        assert isinstance(app.screen, StageAll)  # b.py is not staged
        await pilot.press("j", "enter")  # No: only what is staged
        await pilot.pause()
        assert isinstance(app.screen, CommitDialog)
        status = app.screen.query_one("#status", Static)
        assert not status.display  # Nothing is asked until the user chooses to
        await pilot.press("enter")  # Suggest messages
        await pilot.pause()
        listing = app.screen.query_one(OptionList)
        row = str(listing.get_option_at_index(0).prompt)
        assert "Suggesting messages… 0 s" in row  # The chosen row itself waits, visibly
        assert row[0] == " " and row[1] in spinner.FRAMES  # The one spinner, off the edge
        assert not status.display
        await settle(pilot)
        assert not status.display
        assert listing.get_option_at_index(0).id == "m0"  # Suggestions take its place
        await pilot.press("escape", "c")  # The same staged content: offered at once
        await settle(pilot)
        assert isinstance(app.screen, StageAll)
        await pilot.press("j", "enter")
        await pilot.pause()
        listing = app.screen.query_one(OptionList)
        assert listing.get_option_at_index(0).id == "m0"
        await pilot.press("down", "enter")
        await settle(pilot)
        assert out(root, "log", "-1", "--format=%s") == "Third"  # Shortest first: First, Third
        assert out(root, "status", "--porcelain") == "M b.py"


async def test_the_spinner_is_drawn_like_the_row_it_replaces() -> None:
    app = DiffmageApp(sample_workspace())
    async with app.run_test(size=(65, 28)) as pilot:
        app.push_screen(CommitDialog(["a.py"], 1, lambda: [], ""))
        await pilot.pause()
        listing = app.screen.query_one(VimList)

        def styles() -> set[str]:
            return {str(s.style) for s in listing.render_line(0) if s.text.strip()}

        offer = styles()
        app.screen._tick()  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType]
        await pilot.pause()
        assert "Suggesting" in "".join(s.text for s in listing.render_line(0))
        assert styles() == offer  # The highlight's colours, not cyan on white


async def test_stage_all_and_write_my_own(
    workspace: LocalWorkspace,
    root: Path,
    base: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (root / "a.py").write_text("one\n2\nthree\n")
    (root / "new.py").write_text("new\n")
    app = DiffmageApp(workspace, fake_model(tmp_path))
    async with app.run_test(size=(65, 28)) as pilot:
        await pilot.press("c")
        await settle(pilot)
        await pilot.press("enter")  # Yes, stage all
        await settle(pilot)
        assert out(root, "diff", "--cached", "--name-only").split() == ["a.py", "new.py"]
        await pilot.press("G", "enter", *"Mi", "escape", "escape")  # Cancelled: the draft stays
        await settle(pilot)
        await pilot.press("c")
        await settle(pilot)
        assert isinstance(app.screen, CommitDialog)  # Everything is staged: no question
        await pilot.press("G", "enter", "n", "e", "enter")
        await settle(pilot)
        assert out(root, "log", "-1", "--format=%s") == "Mine"
        assert out(root, "status", "--porcelain") == ""
        view = app.query_one(CodeView)
        assert view.file.path == ""  # Not the last file
        assert view.file.summary == "No changes · B compares"
        (root / "a.py").write_text("one\n3\nthree\n")
        app._poll()  # pyright: ignore[reportPrivateUsage]
        await settle(pilot)
        assert view.file.path == "a.py"  # A new change shows at once


async def test_without_suggestions_one_writes_ones_own(
    workspace: LocalWorkspace,
    root: Path,
    git: Git,
    base: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (root / "a.py").write_text("one\n2\nthree\n")
    git("add", "a.py")
    app = DiffmageApp(workspace, Config(commit=Commit(suggest="no-such-model-command")))
    async with app.run_test(size=(65, 28)) as pilot:
        await pilot.press("c")
        await settle(pilot)
        await pilot.press("enter")  # Suggest messages
        await settle(pilot)
        status = app.screen.query_one("#status", Static)
        assert "No suggestions: no-such-model-command is not installed" in str(status.render())
        await pilot.press("G", "enter", *"Own", "enter")  # One's own still works
        await settle(pilot)
        assert out(root, "log", "-1", "--format=%s") == "Own"


async def test_push_needs_a_deliberate_choice(
    workspace: LocalWorkspace,
    root: Path,
    git: Git,
    base: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "r.git")], check=True)
    git("remote", "add", "origin", str(tmp_path / "r.git"))
    ran: list[Sequence[str]] = []

    def record(command: Sequence[str]) -> commit.Ran:
        ran.append(command)
        return commit.Ran(0, "To r.git\n * [new branch] main")

    app = DiffmageApp(workspace)
    app.run_git = record
    async with app.run_test(size=(65, 28)) as pilot:
        await pilot.press("tab")  # From the files into the code
        await pilot.press("escape", "P")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmPush)
        await pilot.press("j", "enter")  # Cancel, the second choice
        await pilot.pause()
        assert ran == []
        await pilot.press("P")
        await pilot.pause()
        await pilot.press("enter")  # Push is the first choice
        await settle(pilot)
        assert len(ran) == 1 and "push" in ran[0]
        view = app.query_one(CodeView)  # What Git said, in the code pane, without leaving
        assert view.file.summary == "Pushed"
        assert view.file.lines[1].text == " * [new branch] main"


async def test_pushing_waits_in_its_dialog_with_the_spinner(
    workspace: LocalWorkspace, root: Path, git: Git, base: None, tmp_path: Path
) -> None:
    """In place of a "Pushing…" notice: the dialog stays, its answers one spinner row, and
    every key waits until Git is done."""
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "r.git")], check=True)
    git("remote", "add", "origin", str(tmp_path / "r.git"))
    gate = threading.Event()

    def slow(command: Sequence[str]) -> commit.Ran:
        gate.wait(10)
        return commit.Ran(0, "To r.git")

    app = DiffmageApp(workspace)
    app.run_git = slow
    async with app.run_test(size=(65, 28)) as pilot:
        await pilot.press("P")
        await pilot.pause()
        await pilot.press("enter")  # Push
        await pilot.pause()
        assert isinstance(app.screen, Working)
        assert str(app.screen.query_one("#title", Static).render()).startswith("Push 1 commit")
        row = str(app.screen.query_one(OptionList).get_option_at_index(0).prompt)
        assert row[0] == " " and row[1] in spinner.FRAMES and "Pushing… 0 s" in row
        await pilot.press("escape", "q", "c", "P", "f")  # All wait
        assert isinstance(app.screen, Working) and len(app.screen_stack) == 2
        gate.set()
        await settle(pilot)
        assert len(app.screen_stack) == 1  # Closed by the app when Git is done
        assert app.query_one(CodeView).file.summary == "Pushed"


def upstream_with_news(root: Path, git: Git, tmp_path: Path) -> Path:
    """An upstream on disk, and a commit pushed there by someone else, not yet fetched here."""
    subprocess.run(["git", "init", "-q", "--bare", str(tmp_path / "r.git")], check=True)
    git("remote", "add", "origin", str(tmp_path / "r.git"))
    git("push", "-q", "-u", "origin", "HEAD")
    other = tmp_path / "other"
    subprocess.run(["git", "clone", "-q", str(tmp_path / "r.git"), str(other)], check=True)
    for args in (["config", "user.name", "o"], ["config", "user.email", "o@example.com"]):
        subprocess.run(["git", *args], cwd=other, check=True)
    (other / "a.py").write_text("one\ntheirs\nthree\n")
    subprocess.run(["git", "commit", "-qam", "Their change"], cwd=other, check=True)
    subprocess.run(["git", "push", "-q"], cwd=other, check=True)
    return other


async def test_fetch_and_pull(
    workspace: LocalWorkspace, root: Path, git: Git, base: None, tmp_path: Path
) -> None:
    other = upstream_with_news(root, git, tmp_path)
    app = DiffmageApp(workspace, Config(commit=Commit(fetch_every=0)))  # Fetched by hand here
    async with app.run_test(size=(65, 28)) as pilot:
        assert workspace.scan().tracking.behind == 0  # pyright: ignore[reportOptionalMemberAccess]
        await pilot.press("p")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmPull)  # Nothing known to pull yet
        await pilot.press("f")
        await settle(pilot)
        assert workspace.scan().tracking.behind == 1  # pyright: ignore[reportOptionalMemberAccess]
        assert (root / "a.py").read_text() == "one\ntwo\nthree\n"  # Fetching changes no file
        await pilot.press("p")
        await pilot.pause()
        assert isinstance(app.screen, ConfirmPull)
        await pilot.press("j", "enter")  # Cancel, the second choice
        await pilot.pause()
        assert (root / "a.py").read_text() == "one\ntwo\nthree\n"
        await pilot.press("p")
        await pilot.pause()
        await pilot.press("enter")  # Pull is the first choice
        await settle(pilot)
        assert (root / "a.py").read_text() == "one\ntheirs\nthree\n"
        assert app.query_one(CodeView).file.summary == "Pulled"
        # Diverged: a fast-forward is impossible, so nothing is merged or rebased.
        (other / "a.py").write_text("again\n")
        subprocess.run(["git", "commit", "-qam", "Again"], cwd=other, check=True)
        subprocess.run(["git", "push", "-q"], cwd=other, check=True)
        git("commit", "-q", "--allow-empty", "-m", "Mine")
        await pilot.press("f")
        await settle(pilot)
        await pilot.press("p")
        await pilot.pause()
        await pilot.press("enter")
        await settle(pilot)
        assert app.query_one(CodeView).file.summary == "Not pulled"
        assert out(root, "log", "-1", "--format=%s") == "Mine"


async def test_the_timer_fetches_only_with_an_upstream(
    workspace: LocalWorkspace, root: Path, git: Git, base: None, tmp_path: Path
) -> None:
    ran: list[Sequence[str]] = []

    def record(command: Sequence[str]) -> commit.Ran:
        ran.append(command)
        return commit.Ran(0, "")

    app = DiffmageApp(workspace)  # Every 20 s by default, and once at the start
    app.run_git = record
    async with app.run_test(size=(65, 28)) as pilot:
        await settle(pilot)
        assert ran == []  # No upstream: nothing to count ↓ against
        upstream_with_news(root, git, tmp_path)
        app._poll()  # pyright: ignore[reportPrivateUsage]
        await settle(pilot)
        app._auto_fetch()  # pyright: ignore[reportPrivateUsage]
        await settle(pilot)
        assert ran == [commit.FETCH]


# Commits and pull requests


def test_a_commit_keeps_its_reasons(
    workspace: LocalWorkspace, root: Path, git: Git, base: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    (root / "a.py").write_text("one\n2\nthree\n")
    workspace.store.activate("s1", "claude", root, "")
    version = mcp_server.get_change(["a.py"])["files"][0]["version"]
    note = mcp_server.ExplanationInput(start=2, end=2, what="Two.", why="Because.")
    mcp_server.put_explanations("s1", "a.py", version, "", [note], "All of it.")
    assert workspace.scan().summary == "All of it."
    git("add", "a.py")
    commit_staged(workspace, root)
    (root / "a.py").write_text("one\nsomething else\nthree\n")
    git("commit", "-qam", "later")
    shown = open_commit(workspace.repo, workspace.store, "HEAD~1")
    (block,) = shown.file("a.py").blocks
    assert block.explanation.why == "Because."
    assert open_commit(workspace.repo, workspace.store, "HEAD").file("a.py").blocks == ()
    assert len(open_commit(workspace.repo, workspace.store, "HEAD~2").scan().changed) == 2


@pytest.fixture
def pull(
    workspace: LocalWorkspace,
    root: Path,
    git: Git,
    base: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> LocalWorkspace:
    """A repository with a pull request on a stand-in for GitHub."""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    remote = tmp_path / "github.com/owner/name.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    git("branch", "-M", "main")
    git("remote", "add", "fork", "https://github.com/other/name.git")
    git("remote", "add", "origin", str(remote))
    git("push", "-q", "origin", "main")
    git("switch", "-qc", "theirs")
    (root / "a.py").write_text("one\n2\nthree\n")
    git("commit", "-qam", "their change")
    git("push", "-q", "origin", "HEAD:refs/pull/7/head")
    git("switch", "-q", "main")
    git("branch", "-D", "theirs")
    tools = tmp_path / "bin"
    tools.mkdir()
    gh = tools / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        '[ "$3" = 7 ] || { echo "no such pull request" >&2; exit 1; }\n'
        'echo \'{"number":7,"title":"Two","baseRefName":"main","headRefOid":"x",'
        '"url":"https://github.com/owner/name/pull/7"}\'\n'
    )
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    return workspace


def test_pull_request(pull: LocalWorkspace, root: Path) -> None:
    (root / "b.py").write_text("my own work\n")
    before = out(root, "status", "--porcelain=v2", "--branch")
    work = pull_request.fetch(pull.repo, pull.store, 7)
    assert out(root, "status", "--porcelain=v2", "--branch") == before
    assert work.name == "PR 7 Two"
    assert list(work.scan().changed) == ["a.py"]
    file = work.file("a.py")
    work.set_reviewed(file, frozenset({1, 2}))
    assert pull.reviewed(pull.file("a.py")) == frozenset()

    pull.store.activate("s1", "claude", root, "")
    change = mcp_server.get_change(pull_request=7)
    assert any("pull request" in rule for rule in change["how_to_write"])
    version = change["files"][0]["version"]
    entry = mcp_server.ExplanationInput(start=2, end=2, what="Two.", why="A guess.")
    with pytest.raises(ValueError, match="pull request"):
        mcp_server.put_explanations("s1", "a.py", version, "", [entry], pull_request=7)
    entry = mcp_server.ExplanationInput(start=2, end=2, what="Two.", how="So.")
    mcp_server.put_explanations("s1", "a.py", version, "Sum", [entry], pull_request=7)
    assert work.file("a.py").blocks[0].explanation.how == "So."

    work.add_mark(file, 2, 2, "why?")
    (mark,) = mcp_server.get_marks(pull_request=7)["marks"]
    assert (mark["made_in"], mark["code"]) == ("pr:7", "2")


def test_pull_request_problems(pull: LocalWorkspace, root: Path, git: Git) -> None:
    with pytest.raises(GitError, match="no such"):
        pull_request.fetch(pull.repo, pull.store, 8)
    with pytest.raises(GitError, match="Open it first"):
        mcp_server.get_change(pull_request=7)
    git("remote", "remove", "origin")
    with pytest.raises(GitError, match="No Git remote"):
        pull_request.fetch(pull.repo, pull.store, 7)


async def test_reading_a_pull_request(pull: LocalWorkspace, root: Path) -> None:
    work = pull_request.fetch(pull.repo, pull.store, 7)
    app = DiffmageApp(work)
    async with app.run_test(size=(65, 28)) as pilot:
        await pilot.press("tab")  # From the files into the code
        await pilot.press("right", "space", "m", "x", "ctrl+s", "C", "P", "e", "s", "q")
        assert work.all_marks()[0].scope == "pr:7"


# Moving


def test_a_moved_repository_is_recognised(
    workspace: LocalWorkspace, root: Path, git: Git, base: None, tmp_path: Path
) -> None:
    workspace.add_mark(workspace.file("a.py"), 0, 0, "hm")
    store = Store.for_repo(workspace.repo)  # Records the first commit.
    assert store is not None
    root.rename(tmp_path / "elsewhere")
    repo = Repo.find(tmp_path / "elsewhere")
    entry = moved_from(repo)
    assert entry is not None
    write_entry(entry.folder, repo)
    again = Store.for_repo(repo, create=False)
    assert again is not None and len(again.marks()) == 1
    assert moved_from(repo) is None


def test_a_copy_is_not_a_move(
    workspace: LocalWorkspace, root: Path, git: Git, base: None, tmp_path: Path
) -> None:
    Store.for_repo(workspace.repo)
    subprocess.run(["cp", "-r", str(root), str(tmp_path / "copy")], check=True)
    assert moved_from(Repo.find(tmp_path / "copy")) is None
