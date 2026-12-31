"""The Map: files to units, units to squares, what each square says, and the tab itself."""

import os
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from rich.text import Text
from textual.pilot import Pilot
from textual.widgets import Static

from diffmage import map_findings, map_syntax, mcp_server
from diffmage.app import DiffmageApp
from diffmage.code_view import CodeView
from diffmage.config import ConfigError, load
from diffmage.keys import ACTION_STYLE
from diffmage.map_coverage import FileCoverage, Report, ReportError, read_report
from diffmage.map_data import (
    Coverage,
    FileSize,
    FunctionSize,
    Item,
    Level,
    Limits,
    MapFile,
    combine,
    read_files,
    views,
)
from diffmage.map_grid import MapGrid, colors
from diffmage.map_layout import Cell, lay_out, next_finding
from diffmage.map_run import ConfirmTests
from diffmage.map_tests import Plan, Unsupported, plan
from diffmage.map_units import Unit, UnitKind, split_file
from diffmage.map_view import MapPane, MapSidebar
from diffmage.workspace import LocalWorkspace

from .conftest import Git

SIZE = (65, 28)

PYTHON = """\
\"\"\"A module.\"\"\"

import os

LIMIT = 3


# The first function, with a comment above it
def first() -> int:
    return 1


class Thing:
    size = 2

    @property
    def value(self) -> int:
        return self.size

    def other(self) -> None:
        pass


"""


def test_python_is_split_into_functions_and_the_code_between() -> None:
    units = split_file("a.py", PYTHON.splitlines())
    names = [(u.name, u.kind, u.start, u.end) for u in units]
    assert names == [
        ("module code", UnitKind.CODE, 1, 5),
        ("first", UnitKind.FUNCTION, 6, 10),  # With the comment and blank lines above it
        ("Thing", UnitKind.CODE, 11, 14),  # The class's own lines
        ("Thing.value", UnitKind.FUNCTION, 15, 18),  # From the blank line above its decorator
        ("Thing.other", UnitKind.FUNCTION, 19, 23),  # And the blank lines at the end
    ]
    assert units[1].opens_at == 9  # At the def, past the comment above it
    assert units[3].opens_at == 16  # At the decorator


SCRIPT = """\
import { x } from "y";

// Adds them
export function add(a: number, b: number): number {
  return a + b;
}
export const double = (n: number) => n * 2;

export default class Cart {
  items: number[] = [];

  @logged()
  total(): number {
    return this.items.reduce((a, b) => a + b, 0);
  }
  clear = () => {
    this.items = [];
  };
}
"""


def test_javascript_and_typescript_are_split_as_python_is() -> None:
    """Top-level functions, functions assigned to a name, and the methods of top-level classes,
    from their first decorator; a callback stays in the function it is in."""
    units = split_file("cart.ts", SCRIPT.splitlines())
    names = [(u.name, u.kind, u.start, u.end) for u in units]
    assert names == [
        ("module code", UnitKind.CODE, 1, 1),
        ("add", UnitKind.FUNCTION, 2, 6),  # With the blank line and comment above, from `export`
        ("double", UnitKind.FUNCTION, 7, 7),
        ("Cart", UnitKind.CODE, 8, 10),  # The class's own lines
        ("Cart.total", UnitKind.FUNCTION, 11, 15),  # From the blank line above its decorator
        ("Cart.clear", UnitKind.FUNCTION, 16, 18),  # A field holding a function
        ("Cart", UnitKind.CODE, 19, 19),  # Its closing brace: the class's own line too
    ]
    assert units[1].opens_at == 4  # At `export function`, past the comment
    assert units[4].opens_at == 12  # At the decorator
    plain = "function add(a, b) {\n  return a + b;\n}\nmodule.exports = { add };\n"
    assert [u.name for u in split_file("a.cjs", plain.splitlines())] == ["add", "module code"]
    jsx = "export const App = () => {\n  return <div>hi</div>;\n};\n"
    assert [u.name for u in split_file("app.tsx", jsx.splitlines())] == ["App"]


LANGUAGES = {  # Each language's own shapes, and what stays inside a function
    "a.go": (
        "package main\n\n// Dist is a method\nfunc (p *Point) Dist() float64 {\n\treturn 0\n}\n\n"
        "func main() {\n\tf := func() {}\n\tf()\n}\n",
        [("Point.Dist", 2, 6), ("main", 7, 11)],  # With its receiver type; not the closure
    ),
    "a.rs": (
        "use std::fmt;\n\nimpl fmt::Display for Point {\n    #[inline]\n    fn fmt(&self) -> u8 {\n"
        "        let c = |x: u8| x;\n        0\n    }\n}\n\nmod tests {\n    #[test]\n"
        "    fn it_works() {}\n}\n",
        [("Point.fmt", 4, 8), ("it_works", 12, 13)],  # From the attribute; a module only holds
    ),
    "a.c": (
        "#include <stdio.h>\n\nstatic int *make(void) {\n    return 0;\n}\n\n#ifdef X\n"
        "int add(int a) { return a; }\n#endif\n",
        [("make", 2, 5), ("add", 8, 8)],  # Named by its declarator, not its return type
    ),
    "a.cpp": (
        "namespace geo {\nclass Point {\n  double dist() const { return 0; }\n};\n\n"
        "double Point::area() const {\n  auto f = [](int x) { return x; };\n  return 1;\n}\n"
        "template <typename T>\nT twice(T x) { return x + x; }\n}\n",
        [("Point.dist", 3, 3), ("Point::area", 5, 9), ("twice", 10, 11)],  # With `template`
    ),
    "A.java": (
        'public class A {\n    @Override\n    public String toString() {\n        return "";\n'
        "    }\n    A() {}\n    interface I { default void hi() {} }\n}\n",
        [("A.toString", 2, 5), ("A.A", 6, 6), ("A.I.hi", 7, 7)],
    ),
    "a.cs": (
        "namespace X;\n\npublic class A\n{\n    [Obsolete]\n"
        "    public int Add(int a) { return a; }\n    public int P { get { return 1; } }\n}\n",
        [("A.Add", 5, 6)],  # A property's accessors are not functions
    ),
    "a.rb": (
        "module Shop\n  class Cart\n    # Total\n    def total\n      items.sum { |i| i }\n"
        "    end\n\n    def self.make\n    end\n  end\nend\n",
        [("Shop.Cart.total", 3, 6), ("Shop.Cart.make", 7, 9)],  # Its # comment is its heading
    ),
    "a.php": (
        "<?php\nnamespace App;\n\nfunction helper() {\n    return 1;\n}\n\nclass Cart {\n"
        "    public function total(): int {\n"
        "        return array_sum(array_map(fn($x) => $x, []));\n    }\n}\n",
        [("helper", 3, 6), ("Cart.total", 9, 11)],
    ),
}


@pytest.mark.parametrize("path", LANGUAGES)
def test_every_language_is_split_by_the_same_rule(path: str) -> None:
    """Functions not inside another function, with the classes they are in, from their first
    decorator or attribute, and the blank lines and comments above them."""
    text, expected = LANGUAGES[path]
    units = split_file(path, text.splitlines())
    functions = [(u.name, u.start, u.end) for u in units if u.kind is UnitKind.FUNCTION]
    assert functions == expected
    covered = [n for u in units for n in range(u.start, u.end + 1)]
    assert covered == list(range(1, len(text.splitlines()) + 1))  # Every line, once


def test_a_compiled_file_named_like_code_is_not_parsed() -> None:
    lines = ["\x7fELF\0\0func main() {", "}"]  # Guile's compiled .go files, for one
    assert [u.kind for u in split_file("a.go", lines)] == [UnitKind.FILE]


def test_a_missing_grammar_leaves_the_file_whole(monkeypatch: pytest.MonkeyPatch) -> None:
    """An editable install made before a grammar was added has no package for it."""
    missing = replace(map_syntax.GRAMMARS[".go"], module="tree_sitter_not_installed")
    monkeypatch.setitem(map_syntax.GRAMMARS, ".go", missing)
    assert [u.kind for u in split_file("a.go", ["func main() {", "}"])] == [UnitKind.FILE]


def test_every_line_has_exactly_one_unit() -> None:
    lines = PYTHON.splitlines()
    units = split_file("a.py", lines)
    covered = [n for u in units for n in range(u.start, u.end + 1)]
    assert covered == list(range(1, len(lines) + 1))


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("a.py", "def broken(:\n    pass\n"),  # Does not parse: never a guessed boundary
        ("a.py", "x = 1\ny = 2\n"),  # Nothing to split
        ("a.js", "function f( {\n  return 1\n}\n"),  # Does not parse: tree-sitter's errors
        ("a.ts", "const x = 1;\nlet y = [1].map((n) => n);\n"),  # A callback is not one
        ("a.kt", "fun f() {\n}\n"),  # No parser for it yet
        ("README.md", "# Title\n\ntext\n"),
    ],
)
def test_what_cannot_be_split_is_one_unit(path: str, text: str) -> None:
    units = split_file(path, text.splitlines())
    assert [(u.kind, u.start, u.end) for u in units] == [(UnitKind.FILE, 1, len(text.splitlines()))]


def test_empty_files_have_no_units() -> None:
    assert split_file("a.py", []) == []


FILES = [
    ("README.md",),
    ("src", "a.py"),
    ("src", "b.py"),
    ("src", "deep", "c.py"),
    ("src", "deep", "d.py"),
    ("x.py",),
]
LENGTHS = [len(p) for p in FILES]


def test_one_square_each_when_they_fit() -> None:
    assert lay_out(FILES, LENGTHS, 0, 6) == [Cell(i, i) for i in range(6)]


def test_files_that_do_not_fit_become_folders_as_deep_as_fits() -> None:
    assert lay_out(FILES, LENGTHS, 0, 5) == [
        Cell(0, 0),  # A file in the folder in view stays a file
        Cell(1, 1),
        Cell(2, 2),
        Cell(3, 4, ("src", "deep")),  # Two levels down still fits
        Cell(5, 5),
    ]
    assert lay_out(FILES, LENGTHS, 0, 3) == [Cell(0, 0), Cell(1, 4, ("src",)), Cell(5, 5)]


def test_inside_a_folder_its_own_files_come_first() -> None:
    inside = FILES[1:5]
    cells = lay_out(inside, [len(p) for p in inside], 1, 3)
    assert cells == [Cell(0, 0), Cell(1, 1), Cell(2, 3, ("src", "deep"))]


def test_functions_that_do_not_fit_become_their_files_never_a_mix() -> None:
    functions = [("src", "a.py", "f"), ("src", "a.py", "g"), ("t.py", "h"), ("t.py", "i")]
    cells = lay_out(functions, [len(p) - 1 for p in functions], 0, 3)
    # Not t.py's functions alone beside src as a folder: both are files
    assert cells == [Cell(0, 1, ("src", "a.py")), Cell(2, 3, ("t.py",))]


@given(st.lists(st.lists(st.sampled_from("abc"), min_size=1, max_size=4), max_size=80))
def test_every_thing_is_in_exactly_one_square_in_order(paths: list[list[str]]) -> None:
    parts = sorted({tuple(p) for p in paths})
    parts = [p for p in parts if not any(q[: len(p)] == p and q != p for q in parts)]  # Files
    for capacity in (1, 3, 10, 100):
        cells = lay_out(parts, [len(p) for p in parts], 0, capacity)
        covered = [n for c in cells for n in range(c.first, c.last + 1)]
        assert covered == list(range(len(parts)))
        assert len(cells) <= capacity


def test_no_room_no_squares() -> None:
    assert lay_out([("a",), ("b",)], [1, 1], 0, 0) == []  # As while the grid is hidden


def test_shift_arrows_jump_to_findings() -> None:
    levels = [0, 0, 2, 0, 1, -1]
    assert next_finding(levels, 0, 1) == 2
    assert next_finding(levels, 2, 1) == 4
    assert next_finding(levels, 4, 1) is None
    assert next_finding(levels, 5, -1) == 4
    assert next_finding(levels, 2, -1) is None


def test_blue_promises_every_line_was_checked() -> None:
    assert combine([Level.NONE, Level.NONE]) is Level.NONE
    assert combine([Level.NONE, Level.UNCHECKED]) is Level.UNCHECKED  # Partly checked: grey
    assert combine([Level.UNCHECKED, Level.OVER, Level.NONE]) is Level.OVER  # A finding shows
    assert combine([Level.OVER, Level.FAR]) is Level.FAR


def test_file_size_colours_code_files_by_length() -> None:
    view = FileSize(Limits((50, 100), (500, 1000)))
    small = Unit("a.py", "f", UnitKind.FUNCTION, 1, 40)
    long = Unit("a.py", "g", UnitKind.FUNCTION, 41, 160)
    item = Item(("a.py",), MapFile("a.py", 600, (small, long)))
    assert view.level(item) is Level.OVER
    assert view.describe(item) == [
        (Level.OVER, "600 lines, recommended 500"),  # The size to aim for
        (Level.FAR, "2 functions: 1 too large, 1 ok"),
    ]
    doc = MapFile("README.md", 5000, (Unit("README.md", "", UnitKind.FILE, 1, 5000),))
    assert view.level(Item(("README.md",), doc)) is Level.UNCHECKED  # Not code: grey


def test_function_size_has_a_square_per_function_only() -> None:
    view = FunctionSize(Limits((50, 100), (500, 1000)))
    code = Unit("a.py", "module code", UnitKind.CODE, 1, 3)
    f = Unit("a.py", "f", UnitKind.FUNCTION, 4, 160)
    files = [
        MapFile("a.py", 160, (code, f)),
        MapFile("b.js", 10, (Unit("b.js", "", UnitKind.FILE, 1, 10),)),
    ]
    items = view.items(files)
    assert [i.parts for i in items] == [("a.py", "f")]
    assert view.level(items[0]) is Level.FAR
    assert view.describe(items[0]) == [(Level.FAR, "157 lines, recommended 50")]
    assert view.note(files) == ""  # JavaScript is split; b.js has no functions
    kotlin = MapFile("c.kt", 10, (Unit("c.kt", "", UnitKind.FILE, 1, 10),))
    assert view.note([*files, kotlin]) == "1 code file not split: no parser for the language yet"


def test_a_function_is_measured_as_linters_do() -> None:
    """From the decorator to the last line: not the blank lines and comment above it, nor the
    blank lines after the last function, which made a 49-line function read 52 and yellow."""
    body = [f"    x{n} = {n}" for n in range(47)]
    text = ["import os", "", "", "# A comment", "@cache", "def f() -> None:", *body, "", ""]
    unit = next(u for u in split_file("a.py", text) if u.kind is UnitKind.FUNCTION)
    assert (unit.start, unit.opens_at, unit.end) == (2, 5, 55)  # Still opened at the decorator
    assert unit.size == 49
    view = FunctionSize(Limits((50, 100), (500, 1000)))
    item = view.items([MapFile("a.py", len(text), tuple(split_file("a.py", text)))])[0]
    assert view.level(item) is Level.NONE


def test_files_that_cannot_be_read_are_left_out() -> None:
    def read(path: str) -> list[str]:
        if path == "secret.bin":
            raise OSError("no")
        return {"a.py": ["x = 1"], "empty.py": []}[path]

    seen: list[int] = []
    files = read_files(["a.py", "secret.bin", "empty.py"], read, seen.append)
    assert [f.path for f in files] == ["a.py"]
    assert seen == [1, 2, 3]


def test_limits_are_set_in_the_config(tmp_path: Path) -> None:
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "config.toml").write_text("[map]\nfunction_lines = [30, 60]\n")
    assert load(folder).map.function_lines == (30, 60)
    (folder / "config.toml").write_text("[map]\nfile_lines = [600, 300]\n")
    with pytest.raises(ConfigError, match="two growing line counts"):
        load(folder)


# The tab


def grid(pilot: Pilot[None]) -> MapGrid:
    return pilot.app.screen_stack[0].query_one(MapGrid)


def panel(pilot: Pilot[None]) -> str:
    return str(pilot.app.screen_stack[0].query_one("#map-panel", Static).render())


def bar(pilot: Pilot[None]) -> str:
    """The action bar's text, keycaps and all, without their colours."""
    return str(pilot.app.screen_stack[0].query_one("#map-action", Static).render()).strip()


def pane(pilot: Pilot[None]) -> MapPane:
    return pilot.app.screen_stack[0].query_one(MapPane)


def paths(pilot: Pilot[None]) -> set[str]:
    return {item.path for item in grid(pilot).items}


async def open_map(pilot: Pilot[None], into_grid: bool = True) -> None:
    await pilot.press("2")
    await pilot.app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
    await pilot.pause()
    if into_grid:
        await pilot.press("enter")  # From the list of maps, as from the files into the code


@pytest.fixture
def project(workspace: LocalWorkspace, root: Path, git: Git) -> LocalWorkspace:
    (root / "src").mkdir()
    body = "\n".join(f"    x{n} = {n}" for n in range(120))
    (root / "src" / "big.py").write_text(f"import os\n\n\ndef big() -> None:\n{body}\n")
    (root / "src" / "small.py").write_text("def small() -> int:\n    return 1\n")
    (root / "notes.md").write_text("# Notes\n" * 30)
    git("add", "-A")
    git("commit", "-qm", "x")
    return workspace


async def test_a_square_for_each_file(project: LocalWorkspace) -> None:
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot, into_grid=False)
        assert app.screen_stack[0].query_one(MapPane).display
        assert not app.screen_stack[0].query_one("#main").display
        assert app.screen_stack[0].query_one(MapSidebar).has_focus  # First, choose a map
        await pilot.press("enter")
        assert [c.is_one for c in grid(pilot).cells] == [True] * 3  # One square, one file
        assert paths(pilot) == {"notes.md", "src/big.py", "src/small.py"}
        await pilot.press("1")
        assert app.screen_stack[0].query_one("#main").display


async def test_every_arrow_moves_one_square(project: LocalWorkspace) -> None:
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot)
        await pilot.press("right")
        assert grid(pilot).index == 1
        await pilot.press("l", "left", "h")
        assert grid(pilot).index == 0


async def test_shift_arrow_finds_the_big_function_and_enter_reads_it(
    project: LocalWorkspace,
) -> None:
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot, into_grid=False)
        await pilot.press("j", "enter")  # Function size
        assert grid(pilot).view.name == "Function size"
        await pilot.press("shift+right")
        item = grid(pilot).selected_item
        assert item is not None and item.unit is not None and item.unit.name == "big"
        await pilot.press("enter")  # Read it
        await pilot.pause()
        code = app.screen_stack[0].query_one(CodeView)
        assert code.file.path == "src/big.py"
        assert code.file.lines[code.line].text.startswith("def big")
        assert code.has_focus
        await pilot.press("2")  # Back on the same square
        item = grid(pilot).selected_item
        assert item is not None and item.unit is not None and item.unit.name == "big"
        await pilot.press("escape")  # Nothing to leave: back to the list of maps
        assert app.screen_stack[0].query_one(MapSidebar).has_focus
        await pilot.press("escape")  # There it does nothing, and never quits
        assert app.is_running


async def test_too_many_to_show_become_folders_and_enter_opens_one(
    project: LocalWorkspace, root: Path
) -> None:
    (root / "many").mkdir()
    for n in range(600):  # More files than squares at 65x28
        (root / "many" / f"f{n:03}.py").write_text("x = 1\n")
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot)
        kinds = [grid(pilot).kind(c) for c in grid(pilot).cells]
        assert kinds == ["folder", "one", "folder"]  # many/, notes.md, src/
        assert grid(pilot).grouping() == "folder"
        line = grid(pilot).render_line(0).text  # The selection covers many/
        assert line[3:6] == "■ ▣"  # notes.md, and src/ as a box: more inside
        assert "■ one file  ▣ a folder" in panel(pilot)
        await pilot.press("slash", *"many", "enter")
        await pilot.press("enter")  # Into many/: still too many, so runs of files
        assert grid(pilot).prefix == ("many",)
        assert {grid(pilot).kind(c) for c in grid(pilot).cells} == {"run"}
        await pilot.press("enter")  # A run: one square a file now
        assert all(c.is_one for c in grid(pilot).cells)
        assert "▣" not in grid(pilot).render_line(0).text and "▣" not in panel(pilot)
        await pilot.press("escape", "escape")
        assert grid(pilot).prefix == ()


async def test_reviews_keys_do_nothing_on_the_map(project: LocalWorkspace) -> None:
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot)
        await pilot.press("m", "s", "b", "c")
        assert len(app.screen_stack) == 1  # No mark dialog, scan, or commit
        assert grid(pilot).has_focus


async def test_tab_and_brackets_choose_a_map(project: LocalWorkspace) -> None:
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot)
        await pilot.press("right_square_bracket")
        assert grid(pilot).view.name == "Function size"
        await pilot.press("tab")
        assert app.screen_stack[0].query_one(MapSidebar).has_focus
        await pilot.press("k")  # Moving in the list shows each map at once
        assert grid(pilot).view.name == "File size"


async def test_the_chosen_map_looks_like_the_open_file(project: LocalWorkspace) -> None:
    """The label alone in the theme's cursor colours, whichever pane has the keys."""
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot, into_grid=False)
        sidebar = app.screen_stack[0].query_one(MapSidebar)

        def styles() -> list[str]:
            prompts = [sidebar.get_option_at_index(i).prompt for i in range(2)]
            return [
                str(p.spans[-1].style) if isinstance(p, Text) and p.spans else "" for p in prompts
            ]

        assert styles()[0] == "bold black on white" and "on white" not in styles()[1]
        await pilot.press("j")
        assert "on white" not in styles()[0] and styles()[1] == "bold black on white"
        await pilot.press("tab")  # The squares have the keys: the chosen map looks the same
        assert styles()[1] == "bold black on white"


async def test_find_a_file(project: LocalWorkspace) -> None:
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot)
        await pilot.press("slash", *"small", "enter")
        item = grid(pilot).selected_item
        assert item is not None and item.path == "src/small.py"


async def test_changes_wait_for_r(project: LocalWorkspace, root: Path) -> None:
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot)
        pane = app.screen_stack[0].query_one(MapPane)
        (root / "src" / "new.py").write_text("x = 1\n")
        app._poll()  # pyright: ignore[reportPrivateUsage]
        await app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
        await pilot.pause()
        assert pane.is_stale  # Said, and nothing moved
        assert "src/new.py" not in paths(pilot)
        await pilot.press("r")
        await app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
        await pilot.pause()
        assert "src/new.py" in paths(pilot)
        assert not pane.is_stale


@pytest.mark.parametrize("size", [(60, 14), (65, 28), (131, 28)])
async def test_the_map_draws_at_any_size(project: LocalWorkspace, size: tuple[int, int]) -> None:
    app = DiffmageApp(project)
    async with app.run_test(size=size) as pilot:
        await open_map(pilot)
        await pilot.press("j", "l", "G", "g", "g", "right", "left", "enter", "2", "escape")
        await pilot.press("tab", "j", "enter", "shift+right", "question_mark", "q")
        assert app.is_running


# Coverage

COBERTURA = """<?xml version="1.0" ?>
<coverage version="7.0">
  <sources><source>{root}/src</source></sources>
  <packages><package name="pkg"><classes>
    <class name="big.py" filename="big.py">
      <methods><method name="big"><lines><line number="4" hits="0"/></lines></method></methods>
      <lines>
        <line number="1" hits="1"/><line number="4" hits="1"/>
        <line number="5" hits="0"/><line number="6" hits="0"/><line number="8" hits="0"/>
        <line number="9" hits="1"/>
      </lines>
    </class>
    <class name="elsewhere.py" filename="/usr/lib/python3/elsewhere.py">
      <lines><line number="1" hits="1"/></lines>
    </class>
  </classes></package></packages>
</coverage>
"""


def _tree(root: Path) -> None:
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "big.py").write_text("x\n" * 10)
    (root / "src" / "small.py").write_text("x\n" * 3)


def test_cobertura_is_read_relative_to_its_sources(tmp_path: Path) -> None:
    _tree(tmp_path)
    (tmp_path / "coverage.xml").write_text(COBERTURA.format(root=tmp_path))
    os.utime(tmp_path / "src" / "big.py", (1, 1))  # Older than the report
    report = read_report(tmp_path, ["src/big.py"])
    assert report is not None and report.name == "coverage.xml"
    assert set(report.files) == {"src/big.py"}  # Not a file outside the repository
    big = report.files["src/big.py"]
    assert big.share() == (3, 6)  # The <methods> copy of line 4 is not counted again
    assert big.missing() == [(5, 8)]  # 7 cannot run: one run, as coverage.py says it
    assert not report.changed


def test_lcov_is_read_and_a_file_changed_since_is_not_trusted(tmp_path: Path) -> None:
    _tree(tmp_path)
    lcov = f"SF:{tmp_path}/src/big.py\nDA:1,3\nDA:2,0\nend_of_record\nSF:src/small.py\nDA:1,1\n"
    (tmp_path / "lcov.info").write_text(lcov + "end_of_record\n")
    os.utime(tmp_path / "lcov.info", (1000, 1000))
    os.utime(tmp_path / "src" / "big.py", (10, 10))
    report = read_report(tmp_path, ["src/big.py", "src/small.py"])
    assert report is not None
    assert report.files["src/big.py"].share() == (1, 2)
    assert report.changed == {"src/small.py"}  # Written after the report


def test_a_report_that_cannot_be_used_is_said(tmp_path: Path) -> None:
    assert read_report(tmp_path, []) is None  # None at all: the panel says how to make one
    (tmp_path / "coverage.xml").write_text("<coverage")
    with pytest.raises(ReportError, match="not valid XML"):
        read_report(tmp_path, [])
    (tmp_path / "coverage.xml").write_text(COBERTURA.format(root="/somewhere/else"))
    with pytest.raises(ReportError, match="names no file in this repository"):
        read_report(tmp_path, [])


def _covered(executable: range, covered: set[int]) -> FileCoverage:
    return FileCoverage(frozenset(executable), frozenset(covered))


def test_coverage_colours_files_by_the_share_of_lines_run() -> None:
    view = Coverage(Limits())
    f = Unit("a.py", "f", UnitKind.FUNCTION, 1, 10, 2, 10)
    file = MapFile("a.py", 20, (f, Unit("a.py", "g", UnitKind.FUNCTION, 11, 20, 11, 20)))
    files = {"a.py": _covered(range(1, 21), {*range(1, 11), 12, 13, 14, 15, 16, 17, 18})}
    view.use(Report("coverage.xml", 0, files, frozenset()), "", True)
    item = Item(("a.py",), file)
    assert view.level(item) is Level.OVER  # 85%
    assert view.describe(item) == [
        (Level.OVER, "85% covered: 17 of 20 lines"),
        (Level.OVER, "2 functions: 1 under 90%, 1 90%+"),
        (Level.OVER, "not run: 11, 19–20"),  # Last, as it can be long
    ]
    assert view.opens_at(item) == 11  # Enter goes to what did not run
    readme = Item(("README.md",), MapFile("README.md", 5, ()))
    assert view.level(readme) is Level.UNCHECKED


def test_coverage_is_grey_where_the_report_says_nothing() -> None:
    view = Coverage(Limits())
    item = Item(("a.py",), MapFile("a.py", 3, ()))
    assert view.level(item) is Level.UNCHECKED
    view.how = "t runs the tests for one"  # From the project's stack, as the pane finds it
    assert view.describe(item) == [
        (Level.UNCHECKED, "no coverage report: t runs the tests for one")
    ]
    view.use(
        Report("coverage.xml", 0, {"a.py": _covered(range(1, 3), {1, 2})}, frozenset({"a.py"})),
        "",
        True,
    )
    assert view.describe(item) == [(Level.UNCHECKED, "not checked: changed since coverage.xml")]
    view.use(None, "", False)
    assert "working tree only" in view.describe(item)[0][1]


def test_coverage_bounds_are_set_in_the_config(tmp_path: Path) -> None:
    folder = tmp_path / "repo"
    folder.mkdir()
    (folder / "config.toml").write_text("[map]\ncoverage = [60, 80]\n")
    assert load(folder).map.coverage == (60, 80)
    (folder / "config.toml").write_text("[map]\ncoverage = [60, 120]\n")
    with pytest.raises(ConfigError, match="two growing percentages"):
        load(folder)


async def test_enter_reads_the_first_line_not_run(project: LocalWorkspace, root: Path) -> None:
    """Also after another file was read from the map: the file list, filled again, passed over
    other files on its way and reopened this one at its first change."""
    (root / "coverage.xml").write_text(COBERTURA.format(root=root))
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot, into_grid=False)
        await pilot.press("j", "j", "enter")
        assert grid(pilot).view.name == "Coverage"
        await pilot.press("slash", *"notes", "enter", "enter")  # Another file first
        await pilot.pause()
        await pilot.press("2", "slash", *"big.py", "enter")
        item = grid(pilot).selected_item
        assert item is not None and grid(pilot).view.level(item) is Level.OVER  # 3 of 6: 50%
        await pilot.press("enter")
        await pilot.pause()
        code = app.screen_stack[0].query_one(CodeView)
        assert code.file.path == "src/big.py"
        assert code.file.lines[code.line].new_number == 5


# Running the tests for a report


def _which(*found: str) -> Callable[[str], str | None]:
    return lambda name: f"/usr/bin/{name}" if name in found else None


def test_python_with_uv_runs_pytest_with_coverage_for_this_run_only(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[dependency-groups]\ndev = ['pytest']\n")
    (tmp_path / "uv.lock").write_text("")
    out = tmp_path / "own"
    found = plan(tmp_path, out, _which("uv"))
    assert found is not None and found.is_ready and found.stack == "Python · pytest · uv"
    assert found.command[:5] == ("uv", "run", "--with", "pytest-cov", "pytest")
    assert f"--cov-report=xml:{out}/coverage.xml" in found.command  # Not in the repository
    assert found.env["COVERAGE_FILE"] == str(out / ".coverage")
    missing = plan(tmp_path, out, _which())
    assert missing is not None and [t.name for t in missing.missing] == ["uv"]


def test_python_in_a_venv_needs_pytest_cov_installed(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").write_text("")
    found = plan(tmp_path, tmp_path / "own", _which())
    assert found is not None and not found.is_ready
    assert found.missing[0].install == ".venv/bin/python -m pip install pytest-cov"
    (tmp_path / ".venv" / "lib" / "python3.13" / "site-packages" / "pytest_cov").mkdir(parents=True)
    found = plan(tmp_path, tmp_path / "own", _which())
    assert found is not None and found.is_ready


def test_javascript_is_known_by_its_test_runner_and_lock_file(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text('{"devDependencies": {"vitest": "^3"}}')
    (tmp_path / "pnpm-lock.yaml").write_text("")
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    (tmp_path / "node_modules" / ".bin" / "vitest").write_text("")
    found = plan(tmp_path, tmp_path / "own", _which())
    assert found is not None and found.stack == "JavaScript · Vitest"
    assert [(t.name, t.install) for t in found.missing] == [
        ("@vitest/coverage-v8", "pnpm add -D @vitest/coverage-v8")
    ]
    (tmp_path / "package.json").write_text('{"devDependencies": {"jest": "^29"}}')
    found = plan(tmp_path, tmp_path / "own", _which())
    assert found is not None and found.stack == "JavaScript · Jest"
    assert found.missing[0].install == "pnpm add -D jest"


def test_rust_needs_cargo_llvm_cov_and_go_is_said_to_be_unsupported(tmp_path: Path) -> None:
    (tmp_path / "Cargo.toml").write_text("[package]\n")
    found = plan(tmp_path, tmp_path / "own", _which("cargo"))
    assert found is not None
    assert [t.install for t in found.missing] == ["cargo install cargo-llvm-cov"]
    (tmp_path / "Cargo.toml").unlink()
    (tmp_path / "go.mod").write_text("module x\n")
    with pytest.raises(Unsupported):
        plan(tmp_path, tmp_path / "own", _which())
    (tmp_path / "go.mod").unlink()
    assert plan(tmp_path, tmp_path / "own", _which()) is None  # Nothing says how


def test_a_report_from_diffmages_own_run_is_read(tmp_path: Path) -> None:
    _tree(tmp_path)
    own = tmp_path / "own"
    own.mkdir()
    (own / "coverage.xml").write_text(COBERTURA.format(root=tmp_path))
    report = read_report(tmp_path, [], own)
    assert report is not None and report.name == "the last test run"


@pytest.fixture
def tested(project: LocalWorkspace, root: Path) -> LocalWorkspace:
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (root / "uv.lock").write_text("")
    return project


async def test_coverage_asks_only_on_r(tested: LocalWorkspace) -> None:
    app = DiffmageApp(tested)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot, into_grid=False)
        await pilot.press("j", "j", "enter")  # Into Coverage's squares: nothing asked
        assert len(app.screen_stack) == 1
        assert "r  Run tests" in bar(pilot)
        await pilot.press("r")  # The command and its tools, before anything runs
        assert isinstance(app.screen, ConfirmTests)
        await pilot.press("j", "enter")  # Not now
        assert len(app.screen_stack) == 1 and not pane(pilot).tests_running


async def test_a_run_writes_its_report_outside_the_repository(
    tested: LocalWorkspace, root: Path
) -> None:
    app = DiffmageApp(tested)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot, into_grid=False)
        pane = app.screen_stack[0].query_one(MapPane)
        own = tested.store.folder / "coverage"
        report = own / "coverage.xml"
        text = COBERTURA.format(root=root)
        write = f"import pathlib; pathlib.Path({str(report)!r}).write_text({text!r})"
        pane.run_tests(Plan("Test", (sys.executable, "-c", write), report, ()))
        await app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
        await pilot.pause()
        coverage = pane.coverage
        assert coverage is not None and coverage.report is not None
        assert coverage.report.name == "the last test run"
        assert "src/big.py" in coverage.report.files
        assert not (root / "coverage.xml").exists()


async def test_each_map_has_its_action_in_the_bar(tested: LocalWorkspace, root: Path) -> None:
    app = DiffmageApp(tested)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot)
        assert bar(pilot).startswith("r  Rescan    read just now")
        (root / "src" / "new.py").write_text("x = 1\n")
        await pilot.press("r")  # Read again: the new file is a square
        await app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
        await pilot.pause()
        assert "src/new.py" in paths(pilot)
        await pilot.press("right_square_bracket", "right_square_bracket")  # Coverage
        assert bar(pilot).startswith("r  Run tests    no coverage report")


async def test_a_run_shows_it_is_going_and_how_far(tested: LocalWorkspace, root: Path) -> None:
    app = DiffmageApp(tested)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot, into_grid=False)
        await pilot.press("j", "j", "enter")  # Coverage's squares
        pane = app.screen_stack[0].query_one(MapPane)
        gate = root.parent / "gate"
        wait = f"import pathlib, time\nwhile not pathlib.Path({str(gate)!r}).exists():\n"
        wait += "    time.sleep(0.05)"
        say = f"print('........ [ 45%]', flush=True)\n{wait}"
        report = tested.store.folder / "coverage" / "coverage.xml"
        pane.run_tests(Plan("Test", (sys.executable, "-c", say), report, ()))
        for _ in range(100):  # Until the output is there to show
            await pilot.pause(0.05)
            if "45%" in bar(pilot):
                break
        assert "Running tests  ━" in bar(pilot) and "45% ·" in bar(pilot)
        assert bar(pilot).endswith("r  Stop")
        assert pane.spinner() in str(app.query_one("#header", Static).render())  # The Map tab
        await pilot.press("left_square_bracket")  # Another map: still seen, not stoppable there
        assert "Running tests on Coverage" in bar(pilot) and "Stop" not in bar(pilot)
        await pilot.press("r")  # One action at a time
        assert pane.tests_running
        await pilot.press("right_square_bracket")
        gate.write_text("")
        await app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
        await pilot.pause()
        assert not pane.tests_running
        assert bar(pilot).startswith("r  Run tests")


async def test_r_stops_the_tests(tested: LocalWorkspace, root: Path) -> None:
    app = DiffmageApp(tested)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot, into_grid=False)
        await pilot.press("j", "j", "enter")
        report = tested.store.folder / "coverage" / "coverage.xml"
        forever = (sys.executable, "-c", "import time; time.sleep(60)")
        pane(pilot).run_tests(Plan("Test", forever, report, ()))
        await pilot.pause(0.3)
        await pilot.press("r")
        for _ in range(100):  # A cancelled worker counts as done at once; its thread stops soon
            await pilot.pause(0.05)
            if not pane(pilot).tests_running:
                break
        assert not pane(pilot).tests_running
        assert bar(pilot).startswith("r  Run tests")


async def test_the_map_survives_widening_into_the_wide_layout(project: LocalWorkspace) -> None:
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot)
        await pilot.resize_terminal(131, 28)
        await pilot.pause()
        await pilot.resize_terminal(65, 28)
        await pilot.pause()
        assert app.is_running


async def test_a_stale_highlight_never_chooses_its_map_back(project: LocalWorkspace) -> None:
    """Keys that come fast leave an older highlight queued: it chose its row back, whose own
    event chose the other again, without end, at full CPU."""
    app = DiffmageApp(project)
    async with app.run_test(size=SIZE) as pilot:
        await open_map(pilot, into_grid=False)
        sidebar = app.screen_stack[0].query_one(MapSidebar)
        pane(pilot).choose(2)
        stale = MapSidebar.OptionHighlighted(sidebar, sidebar.get_option_at_index(0), 0)
        sidebar.post_message(stale)  # From before the choice
        await pilot.pause()
        assert grid(pilot).view.name == "Coverage" and sidebar.highlighted == 2


# For a coding agent: get_map


def test_an_agent_gets_every_maps_findings_worst_first(
    project: LocalWorkspace, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the Map shows, from the same views and limits, with what a plan needs."""
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    (root / "coverage.xml").write_text(COBERTURA.format(root=root))
    found = {m["map"]: m for m in mcp_server.get_map()["maps"]}
    assert list(found) == ["File size", "Function size", "Coverage"]
    files = found["File size"]
    assert files["summary"] == {"ok": 2, "not code": 2}  # notes.md, and coverage.xml
    assert files["findings"] == []
    functions = found["Function size"]
    assert functions["recommended"] == "at most 50 lines a function; too large over 100"
    assert functions["findings"] == [
        {
            "path": "src/big.py",
            "function": "big",
            "lines": "4-124",
            "size": 121,
            "level": "too large",
        }
    ]
    coverage = found["Coverage"]
    assert coverage["report"].startswith("coverage.xml, under a minute old")
    assert coverage["findings"] == [
        {
            "path": "src/big.py",
            "level": "under 90%",
            "covered": "50%: 3 of 6 lines",
            "not_run": "5-8",
        }
    ]
    only = mcp_server.get_map(path_prefix="src/small.py")["maps"][0]
    assert only["summary"] == {"ok": 1}  # Limited to a file or folder


def test_a_large_file_comes_with_its_functions_largest_first(tmp_path: Path) -> None:
    body = "\n".join(f"    x{n} = {n}" for n in range(60))
    text = f"def short() -> None:\n    pass\n\n\ndef long() -> None:\n{body}\n" + "y = 1\n" * 500
    lines = text.splitlines()
    limits = Limits(file_lines=(500, 1000))  # The default is 1,000 and 2,000
    found = map_findings.find(tmp_path, ["big.py"], lambda _: lines, limits, tmp_path)
    finding = found["maps"][0]["findings"][0]
    assert finding["path"] == "big.py" and finding["level"] == "large"
    assert finding["functions"] == ["long 5-65: 61", "short 1-2: 2"]
    assert found["maps"][2]["report"] == "none"  # Coverage: nothing to say without a report


def test_a_measured_pass_is_green_and_nothing_found_is_blue() -> None:
    """Green where the map measures against a limit; blue where it can only say it found
    nothing, as a security map would: that is no promise that all is well."""
    limits = Limits()
    assert all(colors(view)[Level.NONE] == "green" for view in views(limits))
    quiet = FileSize(limits)
    quiet.says_good = False  # As a lint or security map will be
    assert colors(quiet)[Level.NONE] == "blue"
    assert colors(quiet, lit=True)[Level.NONE] == "bright_blue"
    assert Limits().file_lines == (1000, 2000)  # Pylint's default, then Checkstyle's


async def test_the_panel_says_what_enter_and_esc_do_there(
    project: LocalWorkspace, root: Path
) -> None:
    """The footer's keys do not say that a box opens into what is in it: the panel does, above
    the legend, naming it. Facts come first, so a short panel leaves the hints out."""
    (root / "many").mkdir()
    for n in range(800):  # More files than squares, even at 131 columns
        (root / "many" / f"f{n:03}.py").write_text("x = 1\n")
    app = DiffmageApp(project)
    async with app.run_test(size=(131, 28)) as pilot:
        await open_map(pilot)
        assert "enter  show its 800 files" in panel(pilot)  # many/
        await pilot.press("tab")  # To the list of maps, where enter shows a map
        assert "enter " not in panel(pilot)
        await pilot.press("tab")
        assert "enter  show its 800 files" in panel(pilot)
        hint = pane(pilot)._hints(grid(pilot).cells[0])[0]  # pyright: ignore[reportPrivateUsage]
        assert hint.style == "" and hint.spans[-1].style == ACTION_STYLE  # Only the key on grey
        assert "esc " not in panel(pilot)  # At the top, esc goes to the list of maps
        await pilot.press("enter")  # Into many/: runs of files
        assert "enter  show these " in panel(pilot)
        assert "esc  back to all files" in panel(pilot)
        await pilot.press("enter")  # A run: one square a file
        assert "enter  read it in Review" in panel(pilot)
        assert "esc  back to many" in panel(pilot)
        await pilot.press("escape", "escape", "right_square_bracket")  # Function size
        await pilot.press("slash", *"big", "enter")
        assert "enter  read it in Review, at line 4" in panel(pilot)  # At its def
    async with DiffmageApp(project).run_test(size=SIZE) as pilot:  # Under the grid: no room
        await open_map(pilot)
        assert "enter " not in panel(pilot)
