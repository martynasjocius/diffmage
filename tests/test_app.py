import tomllib
from pathlib import Path

import pytest
from textual.containers import VerticalScroll
from textual.pilot import Pilot
from textual.widgets import Rule, Static, TextArea
from textual.worker import WorkerCancelled

from diffmage import commit
from diffmage.app import DiffmageApp
from diffmage.code_view import CodeView, first_change
from diffmage.config import Config, View
from diffmage.file_panel import FilePanel, FileTree
from diffmage.header import (
    ABOUT,
    MARK_WIDTH,
    VERSION,
    credits_text,
    header_end,
    help_keys,
    tabs_label,
)
from diffmage.keys import KEY_STYLE, hint_text
from diffmage.layout import Fold
from diffmage.model import Line, LineKind, SourceFile
from diffmage.overlays import MarkDialog, MarksOverlay, TextOverlay
from diffmage.sample import SampleWorkspace, sample_workspace
from diffmage.workspace import LocalWorkspace

from .conftest import Git

SIZE = (65, 28)


def make_app(workspace: SampleWorkspace | None = None) -> DiffmageApp:
    return DiffmageApp(workspace or sample_workspace())


def reader(pilot: Pilot[None]) -> CodeView:
    return pilot.app.screen_stack[0].query_one(CodeView)


def screen_row(view: CodeView) -> int:
    return view._cursor_row - round(view.scroll_y)  # pyright: ignore[reportPrivateUsage]


async def test_hjkl_and_arrows_move() -> None:
    async with make_app().run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("j", "down", "l", "k")
        assert reader(pilot).line == 1
        await pilot.press("G", "g", "g")
        assert reader(pilot).line == 0


async def test_help_names_the_app_its_version_author_site_and_motto() -> None:
    async with make_app().run_test(size=SIZE) as pilot:
        await pilot.press("question_mark")
        assert isinstance(pilot.app.screen, TextOverlay)
        assert not pilot.app.screen.query("#title")  # The credits say what it is
        credits, body = (str(s.render()) for s in pilot.app.screen.query(Static)[:2])
        assert body.startswith(" j k, up down ")  # The credits first, then the keys
        assert [line[MARK_WIDTH:].rstrip() for line in credits.splitlines()] == [
            f"diffmage {VERSION}",  # Beside the hat
            f"by {ABOUT.author} · {ABOUT.homepage}",
            "",  # The licence is in LICENSE, not here
        ]
        assert (
            pilot.app.screen.query_one(".before").region.y - 1
            == pilot.app.screen.query_one(VerticalScroll).region.y
        )  # A blank row above, as the rule leaves one below
        rule = pilot.app.screen.query_one(Rule)  # Between them, across the whole width
        assert rule.size.width == pilot.app.screen.query_one(VerticalScroll).size.width - 1
        # Read from pyproject.toml itself in a checkout: an editable install's metadata goes stale
        project = tomllib.loads(
            (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
        )["project"]
        assert (VERSION, ABOUT.author) == (project["version"], "Martynas Jocius")
        screen = pilot.app.screen
        assert isinstance(screen, TextOverlay)
        screen._next_frame()  # pyright: ignore[reportPrivateUsage]
        twinkled = str(screen.query_one(".before", Static).render())
        assert twinkled == credits.replace("✦", "✧")  # The star twinkles; nothing else moves


def test_credits_name_is_bright_and_version_quiet_beside_the_hat() -> None:
    text = credits_text()
    styles = {text.plain[s.start : s.end]: str(s.style) for s in text.spans}
    assert (styles["diffmage"], styles[f" {VERSION}"], styles["✦"]) == (
        "bold",
        "bright_black",
        "yellow",
    )
    # Both credit lines start in the same column, right of the hat
    assert [line[MARK_WIDTH - 2 : MARK_WIDTH + 1] for line in text.plain.splitlines()] == [
        "  d",
        "  b",
        "",
    ]


def test_help_keys_stand_out_from_what_they_do() -> None:
    text = help_keys("gg  G             top, bottom\n\nKeys can be changed\n")
    spans = [(text.plain[s.start : s.end], str(s.style)) for s in text.spans]
    assert text.plain.startswith(" gg   G " + " " * 16 + "top, bottom")  # A keycap each
    assert spans == [
        (" gg ", KEY_STYLE),
        (" G ", KEY_STYLE),
        ("top, bottom", "bright_black"),
        ("Keys can be changed", "bright_black"),  # Not a key line
    ]


@pytest.mark.parametrize("key", ["x", "X"])
async def test_toggling_keeps_the_line_in_place(key: str) -> None:
    async with make_app().run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press(*["right"] * 4, "j", "z", "z")
        view = reader(pilot)
        before = (view.line, screen_row(view))
        for _ in range(3):
            await pilot.press(key)
            assert (view.line, screen_row(view)) == before


async def test_the_top_line_and_footer_say_only_what_helps() -> None:
    async with make_app().run_test(size=SIZE) as pilot:
        app = pilot.app
        assert isinstance(app, DiffmageApp)
        header = app.query_one("#header", Static)
        footer = app.query_one("#footer", Static)
        assert "[full]" not in str(header.render())  # The configured default needs no label
        assert app.query_one(FilePanel).border_subtitle is None  # b is in the footer
        assert " b  all   ?  help" in str(footer.render())
        hint = hint_text([("a", "stage all")])  # Keys stand out from what they do
        assert [(hint.plain[s.start : s.end], str(s.style)) for s in hint.spans] == [
            (" a ", KEY_STYLE),
            (" stage all", "bright_black"),
        ]
        await pilot.press("b")
        assert " b  changed" in str(footer.render())  # Names what b switches to
        await pilot.press("tab", "X")
        tabs = " 1  Review   2  Map │ "  # Each after its key, and first
        assert str(header.render()).startswith(tabs)
        await pilot.resize_terminal(90, 28)
        await pilot.pause()
        assert "[one-line]" in str(header.render())  # Changed with X: now worth saying


async def test_x_shows_a_hidden_explanation() -> None:
    async with make_app().run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("right", "X", "X")
        view = reader(pilot)
        assert view.default_fold is Fold.HIDDEN
        hidden = view.virtual_size.height
        await pilot.press("x")
        assert view.virtual_size.height > hidden


async def test_mark_with_comment_and_q_as_a_letter() -> None:
    workspace = sample_workspace()
    async with make_app(workspace).run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("j", "v", "j", "m", "q", "u", "i", "t", "question_mark")
        app = pilot.app
        assert isinstance(app.screen, MarkDialog)
        await pilot.press("enter", "s", "e", "e", "ctrl+s")  # enter is a new line
        (mark,) = workspace.all_marks()
        assert (mark.start, mark.end, mark.comment) == (1, 2, "quit?\nsee")
        await pilot.press("M")
        assert isinstance(app.screen, MarksOverlay)
        await pilot.press("D", "escape")
        await pilot.pause()
        assert workspace.all_marks() == []


async def test_cancelled_comment_is_offered_again() -> None:
    async with make_app().run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("m", "h", "i", "escape")
        assert not isinstance(pilot.app.screen, MarkDialog)
        await pilot.press("m")
        assert pilot.app.screen.query_one(TextArea).text == "hi"


async def test_back_unwinds_one_level_at_a_time() -> None:
    async with make_app().run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("v", "question_mark")
        assert isinstance(pilot.app.screen, TextOverlay)
        await pilot.press("q")
        assert reader(pilot).is_selecting
        await pilot.press("escape")
        assert not reader(pilot).is_selecting
        await pilot.press("escape")  # Back to the files
        assert pilot.app.query_one(FilePanel).display
        await pilot.press("escape", "escape")  # Never quits
        assert pilot.app.is_running
        await pilot.press("tab", "q")  # q quits from either pane
        await pilot.pause()
        assert pilot.app._exit  # pyright: ignore[reportPrivateUsage]


async def test_browsing_opens_an_unchanged_file() -> None:
    workspace = sample_workspace()
    async with make_app(workspace).run_test(size=SIZE) as pilot:
        await pilot.press("b")  # All files
        await pilot.press("slash", *"paym", "enter")
        await pilot.pause()
        await pilot.press("l")
        await pilot.pause()
        assert reader(pilot).file.path == "db/001_payments.sql"
        await pilot.press("d", "x", "enter", "right", "space", "m", "a", "ctrl+s")
        assert len(workspace.all_marks()) == 1


async def test_reviewed_follows_the_block() -> None:
    workspace = sample_workspace()
    async with make_app(workspace).run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("right", "space")
        file = reader(pilot).file
        start, end = file.unit_at(reader(pilot).line)
        assert workspace.reviewed(file) == frozenset(range(start, end + 1))
        await pilot.press("space")
        assert workspace.reviewed(file) == frozenset()


@pytest.mark.parametrize("size", [(20, 8), (60, 14), (131, 28)])
async def test_every_screen_draws_at_any_size(size: tuple[int, int]) -> None:
    async with make_app().run_test(size=size) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        for key in ["M", "question_mark"]:
            await pilot.press(key, "j", "k", "q")
        await pilot.press("b", "j", "k", "b", "tab", "g", "g")
        await pilot.press("right", "d", "G")
        assert pilot.app.is_running


async def test_shift_arrows_go_only_to_what_is_not_reviewed() -> None:
    workspace = sample_workspace()
    changed = workspace.scan().changed
    client, errors = changed["src/http/client.py"], changed["src/http/errors.py"]
    tests = changed["tests/test_retry.py"]
    workspace.set_reviewed(client, frozenset(range(0, 23)))  # Its first four stops
    workspace.set_reviewed(errors, frozenset(range(len(errors.lines))))  # All of it
    async with make_app(workspace).run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("shift+right")
        assert reader(pilot).line == 24  # Past the reviewed ones
        await pilot.press("shift+right", "shift+right", "shift+right")
        # On past the file with nothing left, to the next one's first
        assert (reader(pilot).file.path, reader(pilot).line) == (tests.path, 0)
        await pilot.press("shift+left")  # And back: the last one not reviewed
        assert (reader(pilot).file.path, reader(pilot).line) == (client.path, 37)


async def test_search_wraps_around() -> None:
    async with make_app().run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("slash", *"backoff", "enter")
        first = reader(pilot).line
        await pilot.press("n", "n", "N", "N")
        assert reader(pilot).line == first


async def test_resizing_under_an_overlay() -> None:
    async with make_app().run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("question_mark")
        await pilot.resize_terminal(131, 28)
        await pilot.pause()
        await pilot.press("q")
        panel = pilot.app.query_one(FilePanel)
        assert panel.display  # Wide enough for both panes now
        assert panel.outer_size.width + reader(pilot).outer_size.width == 131


async def test_marking_a_whole_file_from_the_tree() -> None:
    workspace = sample_workspace()
    async with make_app(workspace).run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("b")
        await pilot.pause()
        await pilot.press("m")
        await pilot.pause()
        await pilot.press("tab", "t", "o", "o", "ctrl+s")
        (mark,) = workspace.all_marks()
        assert mark.whole_file
        assert mark.comment == "too"  # tab does nothing while writing


async def test_keys_can_be_changed() -> None:
    app = DiffmageApp(sample_workspace(), Config(keys={"down": "w", "help": "H"}))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("w", "w")
        assert reader(pilot).line == 2
        await pilot.press("H")
        assert isinstance(app.screen, TextOverlay)


async def test_long_lines_scroll_when_not_wrapped() -> None:
    app = DiffmageApp(sample_workspace(), Config(view=View(wrap=False)))
    async with app.run_test(size=(40, 20)) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("right", *["l"] * 66)
        view = reader(pilot)
        assert "DELETE" in view.render_line(screen_row(view)).text


def large_workspace(functions: int) -> SampleWorkspace:
    """A file of five lines per function."""
    lines: list[Line] = []
    for n in range(functions):
        code = (
            f"def step_{n}(value):",
            f"    if value > {n}:",
            f'        return "{n}"',
            "    return 0",
        )
        lines += [
            Line(LineKind.ADDED, None, n * 5 + i, text) for i, text in enumerate((*code, ""), 1)
        ]
    return SampleWorkspace("large-app", (SourceFile("src/large.py", "", tuple(lines)),))


async def test_large_files_are_coloured_in_the_background() -> None:
    app = DiffmageApp(large_workspace(500))
    async with app.run_test(size=SIZE) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        for _ in range(100):
            await pilot.pause(0.02)
            if any(reader(pilot)._spans):  # pyright: ignore[reportPrivateUsage]
                break
        assert any(reader(pilot)._spans)  # pyright: ignore[reportPrivateUsage]


def test_the_version_gives_way_to_the_status_and_the_tabs() -> None:
    assert VERSION  # Installed, as uv does
    full = header_end(40, 80)
    assert full.plain.endswith(f"diffmage {VERSION}") and full.cell_len == 40
    assert header_end(70, 80).plain.endswith(f"v{VERSION}")  # Shortened
    assert header_end(78, 80).plain == ""  # Left out
    tabs = tabs_label(on_map=False)
    lit = [s for s in tabs.spans if s.style == "bold bright_yellow"]
    assert [tabs.plain[s.start : s.end] for s in lit] == ["Review"]  # The tab in use


@pytest.mark.parametrize("size", [(60, 14), (65, 28), (131, 28)])
async def test_screens_look_as_before(size: tuple[int, int]) -> None:
    """After an intended change: delete tests/screens and run again, then read the diff."""
    async with make_app().run_test(size=size) as pilot:
        await pilot.press("tab", "g", "g")  # Into the code, at the top
        await pilot.press("right", "right")
        await pilot.pause()
        view = reader(pilot)
        drawn = "\n".join(view.render_line(y).text.rstrip() for y in range(view.size.height))
    path = Path(__file__).parent / "screens" / f"{size[0]}x{size[1]}.txt"
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        path.write_text(drawn)
    assert drawn == path.read_text()


# Live updates, against a real repository


async def poll(pilot: Pilot[None]) -> None:
    """What the timer does every POLL_SECONDS."""
    app = pilot.app
    assert isinstance(app, DiffmageApp)
    app._poll()  # pyright: ignore[reportPrivateUsage]
    for _ in range(5):  # The timer's own poll may replace this one; it does the same.
        try:
            await app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
            break
        except WorkerCancelled:
            continue
    await pilot.pause()


def tree_paths(pilot: Pilot[None]) -> list[str]:
    tree = pilot.app.screen.query_one(FileTree)
    found: list[str] = []
    nodes = list(tree.root.children)
    while nodes:
        node = nodes.pop(0)
        if node.data is not None:
            found.append(node.data)
        nodes.extend(node.children)
    return found


async def test_the_list_of_changed_files_follows_the_repository(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    (root / "a.py").write_text("a = 1\n")
    (root / "b.py").write_text("b = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    async with DiffmageApp(workspace).run_test(size=SIZE) as pilot:
        assert not pilot.app.query_one(FilePanel).all_files  # Changed files, even with none
        assert tree_paths(pilot) == []
        view = pilot.app.query_one(CodeView)
        assert view.file.summary == "No changes · B compares"  # Not the file read last time
        await pilot.press("b", "j")  # All files: moving opens one
        await pilot.pause()
        assert view.file.path
        await pilot.press("b")  # Back on changed files, it is not left open
        assert view.file.summary == "No changes · B compares"
        (root / "a.py").write_text("a = 2\n")
        (root / "new.py").write_text("n = 1\n")
        await poll(pilot)
        assert tree_paths(pilot) == ["a.py", "new.py"]


async def test_the_open_file_shows_new_code_on_the_same_row(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    lines = [f"x{i} = {i}\n" for i in range(40)]
    (root / "a.py").write_text("".join(lines))
    git("add", ".")
    git("commit", "-qm", "first")
    lines[20] = "x20 = 'changed'\n"
    (root / "a.py").write_text("".join(lines))
    async with DiffmageApp(workspace).run_test(size=SIZE) as pilot:
        await pilot.press("tab")  # From the files into the code
        view = reader(pilot)
        await pilot.press(*["j"] * 25)
        before = view.file.lines[view.line].text, screen_row(view)
        (root / "a.py").write_text("".join(["top = 0\n", *lines]))
        await poll(pilot)
        assert any(line.text == "top = 0" for line in view.file.lines)
        assert (view.file.lines[view.line].text, screen_row(view)) == before


async def test_a_selection_waits_for_r(workspace: LocalWorkspace, root: Path, git: Git) -> None:
    (root / "a.py").write_text("a = 1\nb = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    (root / "a.py").write_text("a = 2\nb = 1\n")
    async with DiffmageApp(workspace).run_test(size=SIZE) as pilot:
        await pilot.press("tab")  # From the files into the code
        view = reader(pilot)
        await pilot.press("v")
        (root / "a.py").write_text("a = 3\nb = 1\n")
        await poll(pilot)
        assert view.is_selecting
        assert not any(line.text == "a = 3" for line in view.file.lines)
        await pilot.press("r")
        assert any(line.text == "a = 3" for line in view.file.lines)


async def test_with_changes_it_opens_on_them(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    (root / ".gitignore").write_text("dist/\n")
    (root / "a.py").write_text("a = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    workspace.set_place(".gitignore", 0)  # Left there on a visit with nothing changed
    (root / "a.py").write_text("a = 2\n")
    async with DiffmageApp(workspace).run_test(size=SIZE) as pilot:
        assert reader(pilot).file.path == "a.py"
        assert tree_paths(pilot) == ["a.py"]  # Changed files only; b shows all
        await pilot.press("b")
        assert tree_paths(pilot) == [".gitignore", "a.py"]


async def test_the_code_follows_the_cursor_in_the_files(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    (root / "a.py").write_text("a = 1\n")
    (root / "b.py").write_text("b = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    (root / "a.py").write_text("a = 2\n")
    (root / "b.py").write_text("b = 2\n")
    async with DiffmageApp(workspace).run_test(size=(120, 28)) as pilot:
        panel, view = pilot.app.query_one(FilePanel), reader(pilot)
        assert panel.display and view.display  # Side by side when wide
        assert view.file.path == "a.py"
        await pilot.press("j")
        assert view.file.path == "b.py"
        assert pilot.app.focused is not view
        await pilot.press("enter")
        assert pilot.app.focused is view
        await pilot.press("escape")
        assert pilot.app.focused is not view
    async with DiffmageApp(workspace).run_test(size=SIZE) as pilot:
        panel, view = pilot.app.query_one(FilePanel), reader(pilot)
        assert panel.display and not view.display  # One at a time when narrow
        await pilot.press("tab")
        assert view.display and not panel.display
        await pilot.resize_terminal(131, 28)
        await pilot.pause()
        assert view.display and panel.display  # Follows the terminal both ways
        await pilot.resize_terminal(*SIZE)
        await pilot.pause()
        assert view.display and not panel.display


async def test_only_the_focused_pane_has_its_border_lit(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    (root / "a.py").write_text("a = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    (root / "a.py").write_text("a = 2\n")
    async with DiffmageApp(workspace).run_test(size=(120, 28)) as pilot:
        panel = pilot.app.query_one(FilePanel)
        view = pilot.app.query_one(CodeView)
        assert panel.has_class("active") and not view.has_class("active")
        await pilot.press("enter")
        assert view.has_class("active") and not panel.has_class("active")
        assert "a.py" in str(view.border_title)
        tree = panel.query_one(FileTree)  # The open file is drawn as when the files have the keys
        blurred = tree.get_component_rich_style("tree--cursor")
        await pilot.press("escape")
        assert panel.has_class("active") and not view.has_class("active")
        assert tree.get_component_rich_style("tree--cursor") == blurred


async def test_space_stages_and_unstages(workspace: LocalWorkspace, root: Path, git: Git) -> None:
    (root / "a.py").write_text("a = 1\n")
    (root / "b.py").write_text("b = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    (root / "a.py").write_text("a = 2\n")
    (root / "b.py").write_text("b = 2\n")
    (root / "new.py").write_text("n = 1\n")
    repo = workspace.repo
    async with DiffmageApp(workspace).run_test(size=(120, 28)) as pilot:
        tree = pilot.app.query_one(FileTree)
        assert reader(pilot).file.path == "a.py"
        await pilot.press("space")
        await poll(pilot)
        assert repo.index(repo.base())[0] == {"a.py": "M"}
        # The tree stays as it is: same files, same order, cursor on the same file.
        assert tree_paths(pilot) == ["a.py", "b.py", "new.py"]
        assert reader(pilot).file.path == "a.py"
        assert str(tree.root.children[0].label).startswith("✓")
        await pilot.press("j", "space")
        await poll(pilot)
        await pilot.press("space")  # Unstage again
        await poll(pilot)
        assert repo.index(repo.base()) == ({"a.py": "M"}, {"b.py": "M", "new.py": "?"})
        await pilot.press("space")
        git("add", "new.py")  # Staging elsewhere shows too
        await poll(pilot)
        signs = [str(node.label)[0] for node in tree.root.children]
        assert signs == ["✓", "✓", "✓"]


def test_a_file_staged_and_edited_again_is_in_both(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    (root / "a.py").write_text("a = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    (root / "a.py").write_text("a = 2\n")
    git("add", "a.py")
    (root / "a.py").write_text("a = 3\n")
    repo = workspace.repo
    assert repo.index(repo.base()) == ({"a.py": "M"}, {"a.py": "M"})
    commit.unstage(repo, ["a.py"])
    assert repo.index(repo.base()) == ({}, {"a.py": "M"})
    assert (root / "a.py").read_text() == "a = 3\n"  # Unstaging never touches the file


def test_staging_before_the_first_commit(workspace: LocalWorkspace, root: Path) -> None:
    (root / "a.py").write_text("a = 1\n")
    repo = workspace.repo
    commit.stage(repo, ["a.py"])
    assert repo.index(repo.base()) == ({"a.py": "A"}, {})
    commit.unstage(repo, ["a.py"])
    assert repo.index(repo.base()) == ({}, {"a.py": "?"})


async def test_a_file_opens_at_its_first_change(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    lines = [f"x{i} = {i}\n" for i in range(60)]
    (root / "a.py").write_text("".join(lines))
    (root / "b.py").write_text("".join(lines))
    git("add", ".")
    git("commit", "-qm", "first")
    lines[40] = "x40 = 'changed'\n"
    (root / "a.py").write_text("".join(lines))
    (root / "b.py").write_text("".join(lines))
    async with DiffmageApp(workspace).run_test(size=(120, 28)) as pilot:
        view = reader(pilot)
        assert view.file.lines[view.line].is_change  # On start
        await pilot.press("j")
        assert view.file.path == "b.py"
        assert view.file.lines[view.line].is_change  # And when opened
        assert screen_row(view) <= 6  # Near the top, after a few lines of context


async def test_block_jumps_go_on_to_the_next_file(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    for name in ("a.py", "b.py", "c.py"):
        (root / name).write_text("x = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    (root / "a.py").write_text("x = 2\n")
    (root / "c.py").write_text("x = 2\n")  # b.py has nothing to read
    async with DiffmageApp(workspace).run_test(size=(120, 28)) as pilot:
        await pilot.press("tab")
        view = reader(pilot)
        assert view.file.path == "a.py"
        await pilot.press("right")
        assert view.file.path == "c.py"
        assert view.line == first_change(view.file)
        assert tree_paths(pilot) == ["a.py", "c.py"]
        await pilot.press("right")  # The last one: nothing more, and it stays
        assert view.file.path == "c.py"
        await pilot.press("left")
        assert view.file.path == "a.py"


@pytest.mark.parametrize("pushed", [False, True])
async def test_new_changes_after_none_are_chosen_in_the_files(
    workspace: LocalWorkspace, root: Path, git: Git, pushed: bool
) -> None:
    """After a commit (the code pane says No changes) or a push (it shows Git's output)."""
    (root / "a.py").write_text("a = 1\n")
    (root / "b.py").write_text("b = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    (root / "a.py").write_text("a = 2\n")
    async with DiffmageApp(workspace).run_test(size=SIZE) as pilot:
        app = pilot.app
        assert isinstance(app, DiffmageApp)
        await pilot.press("enter")  # Reading the code
        git("commit", "-qam", "second")
        await poll(pilot)
        if pushed:
            app._show_output("Pushed", "To the remote")  # pyright: ignore[reportPrivateUsage]
        await pilot.pause()
        (root / "b.py").write_text("b = 2\n")
        await poll(pilot)
        tree = app.query_one(FileTree)
        assert tree.cursor_node is not None and tree.cursor_node.data == "b.py"
        assert reader(pilot).file.path == "b.py"
        assert app.focused is tree  # The files have the keys, and are shown at 65 columns
        assert app.query_one(FilePanel).display


async def test_gits_output_stays_while_changes_are_left(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    (root / "a.py").write_text("a = 1\n")
    (root / "b.py").write_text("b = 1\n")
    git("add", ".")
    git("commit", "-qm", "first")
    (root / "a.py").write_text("a = 2\n")
    (root / "b.py").write_text("b = 2\n")
    async with DiffmageApp(workspace).run_test(size=SIZE) as pilot:
        app = pilot.app
        assert isinstance(app, DiffmageApp)
        app._show_output("Committed abc1234", "a hook said this")  # pyright: ignore[reportPrivateUsage]
        git("commit", "-qm", "only a", "a.py")
        await poll(pilot)
        assert reader(pilot).file.summary == "Committed abc1234"  # b.py was listed all along
