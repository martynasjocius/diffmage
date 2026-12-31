"""Reviewing a branch as it would be merged, apart from skimming local changes."""

from pathlib import Path

import pytest
from rich.text import Text
from textual.widgets import Static

from diffmage.app import DiffmageApp
from diffmage.config import Config, Review
from diffmage.file_panel import FilePanel, FileTree
from diffmage.overlays import CompareOverlay
from diffmage.workspace import BranchWorkspace, LocalWorkspace, side_of

from .conftest import Git
from .test_app import poll, reader, tree_paths


def plain(title: object) -> str:
    """A border title as shown: Textual keeps it as markup."""
    return Text.from_markup(str(title)).plain


@pytest.fixture
def feature(workspace: LocalWorkspace, root: Path, git: Git) -> LocalWorkspace:
    """main with one commit; feature with two more; main moved on after feature left it."""
    (root / "a.py").write_text("a = 1\n")
    (root / "b.py").write_text("b = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    git("branch", "-M", "main")
    git("switch", "-qc", "feature")
    (root / "a.py").write_text("a = 2\n")
    git("commit", "-qam", "change a")
    (root / "c.py").write_text("c = 1\n")
    git("add", "c.py")
    git("commit", "-qm", "add c")
    git("switch", "-q", "main")
    (root / "b.py").write_text("b = 2\n")
    git("commit", "-qam", "main moves on")
    git("switch", "-q", "feature")
    return workspace


def test_a_branch_is_compared_from_where_it_left_its_base(
    feature: LocalWorkspace, root: Path
) -> None:
    assert feature.repo.default_base() == "main"
    (root / "a.py").write_text("a = 3\n")  # Uncommitted: not part of what is merged
    branch = BranchWorkspace(feature.repo, feature.store, "main")
    snapshot = branch.scan()
    assert list(snapshot.changed) == ["a.py", "c.py"]  # Not b.py: main changed that later
    assert [line.text for line in snapshot.changed["a.py"].lines] == ["a = 1", "a = 2"]
    assert snapshot.comparison is not None
    assert (snapshot.comparison.commits, snapshot.comparison.uncommitted) == (2, 1)
    assert not snapshot.has_index


def test_a_new_commit_shows_at_once(feature: LocalWorkspace, root: Path, git: Git) -> None:
    branch = BranchWorkspace(feature.repo, feature.store, "main")
    token = branch.token()
    (root / "d.py").write_text("d = 1\n")
    assert branch.token() != token  # The uncommitted count changes
    git("add", "d.py")
    git("commit", "-qm", "add d")
    assert "d.py" in branch.scan().changed


def test_the_origin_default_branch_comes_first(
    feature: LocalWorkspace, git: Git, tmp_path: Path
) -> None:
    git("init", "-q", "--bare", str(tmp_path / "remote"))
    git("remote", "add", "origin", str(tmp_path / "remote"))
    git("push", "-q", "origin", "main")
    git("fetch", "-q", "origin")
    assert feature.repo.default_base() == "origin/main"
    git("remote", "set-head", "origin", "main")
    assert feature.repo.default_base() == "origin/main"


def test_no_base_by_that_name(feature: LocalWorkspace) -> None:
    with pytest.raises(ValueError):
        BranchWorkspace(feature.repo, feature.store, "--output=x")
    with pytest.raises(ValueError):
        BranchWorkspace(feature.repo, feature.store, "nothing")


def test_skimming_is_not_reviewing_but_survives_a_rebase(
    feature: LocalWorkspace, root: Path, git: Git
) -> None:
    git("switch", "-qc", "skim", "main~1")
    (root / "c.py").write_text("c = 1\n")  # The same code, still uncommitted
    local_c = feature.scan().changed["c.py"]
    feature.set_reviewed(local_c, frozenset({0}))
    git("add", "c.py")
    git("commit", "-qm", "c")
    git("switch", "-q", "feature")
    branch = BranchWorkspace(feature.repo, feature.store, "main")
    c = branch.scan().changed["c.py"]
    assert branch.reviewed(c) == frozenset()  # Skimmed locally, not reviewed on the branch
    branch.set_reviewed(c, frozenset({0}))
    git("rebase", "-q", "main")  # New commits, the same code
    assert branch.reviewed(branch.scan().changed["c.py"]) == frozenset({0})


def test_summaries_of_local_changes_carry_over_only_for_the_same_code(
    feature: LocalWorkspace, root: Path
) -> None:
    branch = BranchWorkspace(feature.repo, feature.store, "main")
    c = branch.scan().changed["c.py"]
    feature.store.set_summary("local", "c.py", "Adds c.", side_of(c, "new").digest)
    assert branch.file("c.py").summary == "Adds c."
    feature.store.set_summary("local", "c.py", "Adds c.", "other code")
    assert branch.file("c.py").summary == ""


async def test_a_clean_tree_stays_on_uncommitted(feature: LocalWorkspace, root: Path) -> None:
    """Uncommitted stays open, so new changes show as they come; the branch is a key away."""
    async with DiffmageApp(feature).run_test(size=(65, 28)) as pilot:
        assert tree_paths(pilot) == []
        assert plain(pilot.app.query_one(FilePanel).border_title) == "Uncommitted 0 - Branch"
        (root / "a.py").write_text("a = 3\n")
        await poll(pilot)
        assert tree_paths(pilot) == ["a.py"]  # Seen at once, on the tab you chose
        assert plain(pilot.app.query_one(FilePanel).border_title) == "Uncommitted 1 - Branch"
        await pilot.press("]")
        assert tree_paths(pilot) == ["a.py", "c.py"]  # The branch: the next tab
        await pilot.resize_terminal(90, 28)  # At 65 the tabs at the right shorten the status
        await pilot.pause()
        header = str(pilot.app.query_one("#header", Static).render())
        assert "feature vs main  ○ no agent  0/2 reviewed" in header


async def test_local_changes_come_first(feature: LocalWorkspace, root: Path) -> None:
    (root / "a.py").write_text("a = 3\n")
    async with DiffmageApp(feature).run_test(size=(65, 28)) as pilot:
        assert plain(pilot.app.query_one(FilePanel).border_title) == "Uncommitted 1 - Branch"


async def test_space_reviews_a_whole_file_on_a_branch(feature: LocalWorkspace) -> None:
    async with DiffmageApp(feature).run_test(size=(120, 28)) as pilot:
        await pilot.press("]")  # To the branch
        tree = pilot.app.query_one(FileTree)
        await pilot.press("space")
        assert str(tree.root.children[0].label).startswith("✓ a.py")
        assert "1/2 reviewed" in str(pilot.app.query_one("#header", Static).render())
        assert reader(pilot).file.path == "a.py"
        await pilot.press("a")  # Not every file at once
        assert str(tree.root.children[1].label).startswith("  c.py")
        await pilot.press("space")  # Again: not reviewed
        assert str(tree.root.children[0].label).startswith("  a.py")
        await pilot.press("c")  # Nothing to commit from a branch
        assert not feature.repo.staged(feature.repo.base())


async def test_b_switches_what_is_compared(feature: LocalWorkspace, root: Path, git: Git) -> None:
    (root / "a.py").write_text("a = 3\n")
    async with DiffmageApp(feature).run_test(size=(65, 28)) as pilot:
        panel = pilot.app.query_one(FilePanel)
        await pilot.press("B")
        assert isinstance(pilot.app.screen, CompareOverlay)
        await pilot.press("enter")  # The cursor starts on the other choice
        assert plain(panel.border_title) == "Uncommitted - Branch 2"
        assert str(panel.border_subtitle) == "+1 uncommitted, not shown"
        git("add", "a.py")
        git("commit", "-qm", "a again")
        await poll(pilot)
        assert [x.text for x in reader(pilot).file.lines] == ["a = 1", "a = 3"]
        assert panel.border_subtitle is None
        await pilot.press("B", "enter")
        assert plain(panel.border_title) == "Uncommitted 0 - Branch"
        await pilot.press("B", "j", "enter")  # Other base…
        await pilot.press(*"main~1", "enter")
        header = str(pilot.app.query_one("#header", Static).render())
        assert "vs main~1" in header
        assert tree_paths(pilot) == ["a.py", "c.py"]


async def test_the_base_can_be_set(feature: LocalWorkspace, git: Git) -> None:
    git("branch", "develop", "feature~1")
    settings = Config(review=Review(base="develop"))
    async with DiffmageApp(feature, settings).run_test(size=(65, 28)) as pilot:
        await pilot.press("]")  # To the branch
        assert tree_paths(pilot) == ["c.py"]


async def test_brackets_switch_tabs_atop_the_files(feature: LocalWorkspace, root: Path) -> None:
    (root / "a.py").write_text("a = 3\n")
    async with DiffmageApp(feature).run_test(size=(65, 28)) as pilot:
        panel = pilot.app.query_one(FilePanel)
        title = Text.from_markup(str(panel.border_title))
        grey = [title.plain[s.start : s.end] for s in title.spans if "bright_black" in str(s.style)]
        assert "".join(grey) == " - Branch"  # The tab not in use
        await pilot.press("right_square_bracket")
        assert plain(panel.border_title) == "Uncommitted - Branch 2"
        await pilot.press("tab", "left_square_bracket")  # From the code too
        assert plain(panel.border_title) == "Uncommitted 1 - Branch"
        assert panel.has_class("active")  # Choosing from the new list comes next
