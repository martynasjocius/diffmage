"""The Map's squares: one for each file or function, in a level's colour, the selected one a
white block twice as big.

A square is a space and "■", two cells: a cell is about twice as tall as it is wide, so the gap
beside a square is as wide as the one under it, and the squares read as a grid.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar

from rich.segment import Segment
from rich.style import Style
from textual.binding import Binding, BindingType
from textual.events import Key, Resize
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget

from diffmage.map_data import (
    Item,
    Level,
    MapFile,
    View,
    combine,
)
from diffmage.map_layout import Cell, lay_out, next_finding

COLORS = {
    Level.UNCHECKED: "bright_black",
    Level.NONE: "green",  # Measured and within the limit; blue on maps that cannot say "good"
    Level.OVER: "yellow",
    Level.FAR: "red",
}
LIT = {  # The other functions of the selected one's file, so the file's extent shows
    Level.UNCHECKED: "bright_black",
    Level.NONE: "bright_green",
    Level.OVER: "bright_yellow",
    Level.FAR: "bright_red",
}
NOTHING_FOUND = ("blue", "bright_blue")  # Level.NONE where it only means nothing was found


def colors(view: View, lit: bool = False) -> dict[Level, str]:
    """A level's colour on this map: green for a measured pass, blue where a map can only say
    that it found nothing (a lint or security map), which is no promise that all is well."""
    table = dict(LIT if lit else COLORS)
    if not view.says_good:
        table[Level.NONE] = NOTHING_FOUND[lit]
    return table


SQUARE = "■"  # One thing: a file, or a function
GROUP = "▣"  # Several, when not all fit: a box with more inside, which enter opens
CELLS = 2  # The gap before a square, and the square; one more gap closes the row
# The selected square: a block twice as big, over the gaps on both sides, so it stands out at once
SELECTED_CELLS = ("▐", "█", "▌")
SELECTED = "bright_white"
QUIET = Style(color="bright_black")


class MapGrid(Widget, can_focus=True):
    """The squares. Moving never changes the layout; only opening a folder, a resize or new
    data does."""

    DEFAULT_CSS = "MapGrid { height: 1fr; width: 1fr; }"

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j,down", "move_row(1)", show=False, id="down"),
        Binding("k,up", "move_row(-1)", show=False, id="up"),
        Binding("l,right", "move(1)", show=False, id="right"),
        Binding("h,left", "move(-1)", show=False, id="left"),
        Binding("G,end", "last", show=False, id="bottom"),
        Binding("home", "first", show=False, id="top"),
        # With shift, to what needs a look, as in the code to what is not reviewed.
        Binding("shift+right", "jump_finding(1)", show=False, id="next_unreviewed"),
        Binding("shift+left", "jump_finding(-1)", show=False, id="previous_unreviewed"),
        Binding("enter", "open", show=False, id="zoom"),
        Binding("n", "find_next(1)", show=False, id="search_next"),
        Binding("N", "find_next(-1)", show=False, id="search_previous"),
    ]

    class Moved(Message):
        """The selection, the layout or the data changed: the panel and title follow."""

    class OpenRequested(Message):
        """Enter on a file or function: read it in Review."""

        def __init__(self, path: str, line: int) -> None:
            super().__init__()
            self.path = path
            self.line = line  # From 1

    def __init__(self, view: View) -> None:
        super().__init__()
        self.view = view
        self.search = ""
        self.is_loaded = False  # Until then the panel says the files are being read
        self._files: list[MapFile] = []
        self._all: list[Item] = []  # Everything the view shows, at every depth
        # Where enter went: a folder's parts, and a run of a too-big folder's items, or None
        self._stack: list[tuple[tuple[str, ...], tuple[int, int] | None]] = []
        self.items: list[Item] = []  # Those in view
        self.cells: list[Cell] = []
        self.levels: list[Level] = []
        self.index = 0
        self._columns = 0
        self._pending_key = ""
        self._waiting: Item | None = None  # To select once there is room, while hidden

    # Data and layout

    def show(self, files: Sequence[MapFile], view: View | None = None) -> None:
        """New data or another view. The selected thing stays selected if it is still there, or
        the first thing of its file: so going from files to functions stays in the file."""
        keep = self._kept()
        self.is_loaded = True
        self._files = list(files)
        if view is not None and view is not self.view:
            self.view = view
            self._stack = []  # A folder may hold nothing in another view; start from the top
        self._all = self.view.items(self._files)
        self._lay_out(keep)

    @property
    def prefix(self) -> tuple[str, ...]:
        return self._stack[-1][0] if self._stack else ()

    @property
    def selected_cell(self) -> Cell | None:
        return self.cells[self.index] if self.cells else None

    @property
    def selected_item(self) -> Item | None:
        """The thing selected, when the square is one thing rather than a folder."""
        cell = self.selected_cell
        return self.items[cell.first] if cell is not None and cell.is_one else None

    def grouping(self) -> str:
        """ "file" or "folder" when the squares are groups because not everything fit; else ""."""
        kinds = {self.kind(c) for c in self.cells if not c.is_one}
        return "folder" if "folder" in kinds or "run" in kinds else "file" if kinds else ""

    def kind(self, cell: Cell) -> str:
        """What a square is: "one" thing, a "file" of functions, a "folder", or a "run"."""
        if cell.group is None:
            return "one" if cell.is_one else "run"
        return "file" if cell.group == tuple(self.items[cell.first].path.split("/")) else "folder"

    def cell_items(self, cell: Cell) -> list[Item]:
        return self.items[cell.first : cell.last + 1]

    def _kept(self) -> Item | None:
        """What to select again after the layout changes: the thing, or a folder's first."""
        cell = self.selected_cell
        return self._waiting if cell is None else self.items[cell.first]

    def _lay_out(self, keep: Item | None = None) -> None:
        self._columns = max(0, (self.size.width - 1) // CELLS)
        prefix = self.prefix
        self.items = [item for item in self._all if item.parts[: len(prefix)] == prefix]
        if self._stack and (run := self._stack[-1][1]) is not None:
            self.items = self.items[run[0] : run[1] + 1]
        levels = [self.view.level(item) for item in self.items]
        capacity = self._columns * self.size.height
        self.cells = lay_out(
            [item.parts for item in self.items],
            [len(item.parts) - (item.unit is not None) for item in self.items],
            len(prefix),
            capacity,
        )
        self.levels = [combine(levels[c.first : c.last + 1]) for c in self.cells]
        self.index = 0
        self._waiting = keep if not self.cells else None  # Hidden: laid out when shown
        if keep is not None:
            self._select_item(keep)
        self.refresh()
        self.post_message(self.Moved())

    def _select_item(self, item: Item) -> None:
        """The square holding this thing, or else the first thing of the same file."""
        for exact in (True, False):
            for i, cell in enumerate(self.cells):
                held = self.cell_items(cell)
                if any(x == item if exact else x.path == item.path for x in held):
                    self.index = i
                    return

    def on_resize(self, _event: Resize) -> None:
        self._lay_out(self._kept())

    # Moving

    def _select(self, index: int | None) -> None:
        if index is None or not self.cells:
            return
        self.index = max(0, min(index, len(self.cells) - 1))
        self.refresh()
        self.post_message(self.Moved())

    def action_move(self, step: int) -> None:
        """One square along, and past a row's end on into the next, as reading goes."""
        target = self.index + step
        if 0 <= target < len(self.cells):
            self._select(target)

    def action_move_row(self, step: int) -> None:
        columns = max(1, self._columns)
        target = self.index + step * columns
        if 0 <= target < len(self.cells):
            self._select(target)
        elif step > 0 and self.index // columns < (len(self.cells) - 1) // columns:
            self._select(len(self.cells) - 1)  # Down into a last row that is shorter

    def action_first(self) -> None:
        self._select(0)

    def action_last(self) -> None:
        self._select(len(self.cells) - 1)

    def action_jump_finding(self, direction: int) -> None:
        found = next_finding(self.levels, self.index, direction)
        if found is None:
            self.notify("No more findings" if direction > 0 else "None before this", timeout=2)
        self._select(found)

    def on_key(self, event: Key) -> None:
        """gg, as in the code."""
        pair = self._pending_key + event.key
        self._pending_key = event.key if event.key == "g" and len(pair) == 1 else ""
        if pair == "gg":
            self.action_first()
            event.stop()

    # Into and out of folders

    def action_open(self) -> None:
        """A file or function opens in Review; a folder, or a run of files, opens here."""
        cell = self.selected_cell
        if cell is None:
            return
        if cell.is_one:
            item = self.items[cell.first]
            self.post_message(self.OpenRequested(item.path, self.view.opens_at(item)))
            return
        first = self.items[cell.first]
        if cell.group is not None:
            self._stack.append((cell.group, None))
        else:  # A run: the same folder, only these
            start = self._offset() + cell.first
            self._stack.append((self.prefix, (start, start + cell.last - cell.first)))
        self._lay_out(first)

    def _offset(self) -> int:
        """Where the items in view start among those under the same folder."""
        if self._stack and (run := self._stack[-1][1]) is not None:
            return run[0]
        return 0

    def back_to(self) -> str:
        """Where esc goes: "" at the top, where it goes to the list of maps."""
        if not self._stack:
            return ""
        if len(self._stack) == 1:
            return f"all {self.view.nouns[1]}"
        return "/".join(self._stack[-2][0]) or f"all {self.view.nouns[1]}"

    def back(self) -> bool:
        """Out of a folder. False at the top: nothing to do here."""
        if not self._stack:
            return False
        keep = self._kept()
        self._stack.pop()
        self._lay_out(keep)
        return True

    # Finding a file

    def find(self, text: str, direction: int = 1) -> None:
        """The next file, after the selection, whose path holds the text, wherever it is."""
        self.search = text
        needle = text.casefold()
        if not needle:
            return
        found = [item for item in self._all if needle in item.path.casefold()]
        if not found:
            self.notify(f"Not found: {text}", timeout=2, markup=False)
            return
        current = self._kept()
        path = "" if current is None else current.path
        paths = sorted({item.path for item in found})
        if direction > 0:
            target = next((p for p in paths if p > path), paths[0])
        else:
            target = next((p for p in reversed(paths) if p < path), paths[-1])
        self._stack = []
        self._lay_out(next(item for item in found if item.path == target))

    def action_find_next(self, direction: int) -> None:
        if self.search:
            self.find(self.search, direction)

    # Drawing

    def render_line(self, y: int) -> Strip:
        width = self.size.width
        if not self.cells:
            if y < 2 and self.is_loaded:  # And why, under it: "2 code files not split (…)"
                said = f" No {self.view.nouns[1]}" if y == 0 else f" {self.view.note(self._files)}"
                return Strip([Segment(said, QUIET)]).adjust_cell_length(width)
            return Strip.blank(width)
        if CELLS * self._columns + 1 > width:  # Narrower than laid out: on_resize lays it out
            return Strip.blank(width)
        cells = [Segment(" ")] * width
        row = y * self._columns
        selected = self.selected_item
        file = selected.path if selected is not None and selected.unit is not None else None
        plain, bright = colors(self.view), colors(self.view, lit=True)
        for x in range(max(0, min(self._columns, len(self.cells) - row))):
            index = row + x
            cell = self.cells[index]
            lit = file is not None and cell.is_one and self.items[cell.first].path == file
            color = (bright if lit else plain)[self.levels[index]]
            shape = SQUARE if cell.is_one else GROUP
            cells[CELLS * x + 1] = Segment(shape, Style(color=color))
        if self.has_focus and row <= self.index < row + self._columns:
            at = CELLS * (self.index - row)  # The gap before it, the square, the gap after
            for offset, text in enumerate(SELECTED_CELLS):
                cells[at + offset] = Segment(text, Style(color=SELECTED))
        return Strip(Segment.simplify(cells)).adjust_cell_length(width)

    def on_focus(self) -> None:
        self.refresh()

    def on_blur(self) -> None:
        self.refresh()
