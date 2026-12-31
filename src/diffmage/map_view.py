"""The Map tab: the kinds of map in a sidebar, and the chosen one as a grid of coloured squares,
one square for each file or function, with a panel saying what the selected square is.

Laid out like Review: the list on the left, what it shows on the right, `tab` between them, and
narrower than 90 columns the two take turns on the whole screen. Above the squares, the map's
action and its progress; the squares themselves are in `map_grid`, running the tests in `map_run`.
"""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Sequence
from pathlib import Path
from typing import ClassVar

from rich.style import Style
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Horizontal, Vertical
from textual.events import DescendantBlur, DescendantFocus
from textual.message import Message
from textual.timer import Timer
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option
from textual.worker import get_current_worker  # pyright: ignore[reportUnknownVariableType]

from diffmage import spinner
from diffmage.keys import ACTION_STYLE, keycap
from diffmage.map_data import (
    Coverage,
    Level,
    MapFile,
    Reader,
    View,
    age,
    read_files,
)
from diffmage.map_grid import GROUP, SQUARE, MapGrid, colors
from diffmage.map_layout import Cell
from diffmage.map_run import TESTS_TIMEOUT, Found, Place, find_report, how_far, last_line, stop
from diffmage.map_tests import Plan
from diffmage.text import sanitize

WIDE_PANEL = 40  # Columns of the panel beside the grid
WIDE = 120  # From this many columns of screen
NARROW_PANEL = 7  # Rows of the panel under it, with its rule
TICK = spinner.FRAME_SECONDS  # A frame each tick, and a look at the tests' output
RUNNING = "bold bright_yellow"  # As a lit border: the one thing going on
# 1 and 2 are on the tabs in the top line, not here
GRID_KEYS = (("⇧→", "finding"), ("enter", "open"), ("esc", "back"), ("[ ]", "map"))
LIST_KEYS = (("enter", "show"), ("[ ]", "map"))  # In the list of maps


class MapSidebar(OptionList):
    """The kinds of map. Moving here shows each at once, as the files do in Review."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j", "cursor_down", show=False),
        Binding("k", "cursor_up", show=False),
        Binding("l", "select", show=False),
    ]


class MapPane(Horizontal):
    """The sidebar, and the grid with its panel."""

    DEFAULT_CSS = f"""
    MapPane {{ height: 1fr; }}
    MapPane MapSidebar {{
        width: 30%; min-width: 22; max-width: 32; height: 1fr; background: ansi_default;
        padding: 0 0 0 1; scrollbar-size-vertical: 1; background-tint: 0%;  /* As the file tree */
    }}
    MapPane MapSidebar.alone {{ width: 1fr; max-width: 100%; }}
    /* The cursor is drawn in the label, as the file tree draws it: the row itself stays plain */
    MapPane MapSidebar > .option-list--option-highlighted,
    MapPane MapSidebar:focus > .option-list--option-highlighted,
    MapPane MapSidebar > .option-list--option-hover {{
        color: $foreground; background: ansi_default; text-style: none;
    }}
    MapPane #map-body {{ layout: vertical; width: 1fr; }}
    MapPane #map-action {{ height: 2; border-bottom: solid ansi_bright_black; padding: 0 1; }}
    MapPane #map-content {{ layout: vertical; height: 1fr; }}
    MapPane #map-content.wide {{ layout: horizontal; }}
    MapPane #map-panel {{
        height: {NARROW_PANEL}; width: 1fr; border-top: solid ansi_bright_black; padding: 0 1;
    }}
    MapPane #map-content.wide #map-panel {{
        height: 1fr; width: {WIDE_PANEL}; border-top: none; border-left: solid ansi_bright_black;
    }}
    """

    def __init__(self, views: Sequence[View], name: str) -> None:
        super().__init__()
        self.views = list(views)
        self.sidebar = MapSidebar()
        self.sidebar.add_class("pane")
        self.grid = MapGrid(self.views[0])
        self._panel = Static(id="map-panel")
        self._bar = Static(id="map-action")  # The map's action, or the one running
        self._content = Vertical(self.grid, self._panel, id="map-content")
        self._body = Vertical(self._bar, self._content, id="map-body")
        self._body.add_class("pane")
        self._name = name
        self._files: list[MapFile] = []
        self._reading: tuple[int, int] | None = None  # Files read, of how many
        self._token = ""  # What the data was read from
        self.is_stale = False
        self.is_loaded = False
        self.in_sidebar = True  # Starts there, to choose a map, as Review starts on the files
        self._choice = 0
        self._place: Place | None = None
        self._found: Found | None = None
        self._read_at: float | None = None  # When the files were last read
        self._busy_since: float | None = None  # When the action running started: one at a time
        self._tests_since: float | None = None  # When the tests started
        self._ticker: Timer | None = None
        self._log: Path | None = None  # The running tests' output, to show how far they are
        self._process: subprocess.Popen[bytes] | None = None

    def compose(self) -> ComposeResult:
        yield self.sidebar
        yield self._body

    def on_mount(self) -> None:
        self._fill_sidebar()
        self._update()

    # Reading

    def load(self, paths: Sequence[str], read: Reader, token: str, place: Place | None) -> None:
        """Read the files beside the reader; the squares appear when they are read. `place` is
        the working tree's, where reports are; None for what is not the working tree."""
        self._reading = (0, len(paths))
        self._token = token
        self._place = place
        self.is_stale = False
        self._start_ticking()
        self._read(list(paths), read, token, place)

    @work(thread=True, exclusive=True, group="map")
    def _read(self, paths: list[str], read: Reader, token: str, place: Place | None) -> None:
        total = len(paths)

        def progress(done: int) -> None:
            if done % 50 == 0:  # Often enough to see it move, rarely enough to cost nothing
                self.app.call_from_thread(self._progress, done, total)  # pyright: ignore[reportUnknownMemberType]

        files = read_files(paths, read, progress)
        found = find_report(place, [f.path for f in files])
        if self.app.is_running:  # pyright: ignore[reportUnknownMemberType]
            self.app.call_from_thread(self._loaded, files, token, found)  # pyright: ignore[reportUnknownMemberType]

    def _progress(self, done: int, total: int) -> None:
        self._reading = (done, total)
        self._update()

    def _loaded(self, files: list[MapFile], token: str, found: Found) -> None:
        if token != self._token:
            return  # A later load is on its way
        self._use(found)
        self._reading = None
        self._read_at = time.time()
        self.is_loaded = True
        self._files = files
        self.grid.show(files)
        self._stop_ticking()

    def _use(self, found: Found) -> None:
        self._found = found
        coverage = self.coverage
        if coverage is not None:
            coverage.use(found.report, found.problem, found.is_local)
            coverage.how = found.how

    @property
    def coverage(self) -> Coverage | None:
        return next((v for v in self.views if isinstance(v, Coverage)), None)

    # Running the tests for a coverage report

    class TestsWanted(Message):
        """Ask whether to run these tests: only the app asks the user."""

        def __init__(self, plan: Plan | None, why: str) -> None:
            super().__init__()
            self.plan = plan
            self.why = why  # Why there is no plan, when there is none

    class Ticked(Message):
        """The tests started, went on or ended: the app redraws what shows it outside the Map."""

    class RescanWanted(Message):
        """Read the files again: only the app knows where from."""

    @property
    def tests_running(self) -> bool:
        return self._tests_since is not None

    @property
    def is_busy(self) -> bool:
        return self._busy_since is not None

    def spinner(self) -> str:
        """The frame for now, the same everywhere it shows."""
        since = self._busy_since
        if since is None:
            return ""
        return spinner.frame(time.monotonic() - since)

    def hints(self) -> tuple[tuple[str, str], ...]:
        """The footer's keys. The map's own action, r, is in the bar atop it."""
        return LIST_KEYS if self.in_sidebar else GRID_KEYS

    def act(self) -> None:
        """r: the map's action, one at a time. Again while the tests run: stop them."""
        if self._tests_since is not None:
            if self.grid.view is self.coverage:
                self.workers.cancel_group(self, "tests")  # pyright: ignore[reportUnknownMemberType]
            else:
                self.notify("The tests are running. Stop them on Coverage first.", timeout=4)
            return
        if self._reading is not None:
            self.notify("The files are being read", timeout=2)
            return
        if self.grid.view is not self.coverage:
            self.post_message(self.RescanWanted())
            return
        found = self._found
        if self._place is None or found is None:
            self.notify("Coverage is read for the working tree only", timeout=3)
            return
        self.post_message(self.TestsWanted(found.plan, found.how))

    def _start_ticking(self) -> None:
        if self._busy_since is None:
            self._busy_since = time.monotonic()
        if self._ticker is None:
            self._ticker = self.set_interval(TICK, self._tick)
        self._tick()

    def _stop_ticking(self) -> None:
        if self._reading is not None or self._tests_since is not None:
            return  # The other one is still going
        self._busy_since = None
        if self._ticker is not None:
            self._ticker.stop()
            self._ticker = None
        self._tick()

    def run_tests(self, plan: Plan) -> None:
        place = self._place
        if place is None or self.is_busy:
            return
        self._tests_since = time.monotonic()
        self._log = place.own / "tests.log"
        self._log.unlink(missing_ok=True)  # So the last run's output is not taken for this one's
        if self.coverage is not None:  # Until the report is read
            self.coverage.how = "the tests are running"
        self._start_ticking()
        self._run(plan, place, [f.path for f in self._files])

    @work(thread=True, exclusive=True, group="tests")
    def _run(self, plan: Plan, place: Place, paths: list[str]) -> None:
        worker = get_current_worker()  # pyright: ignore[reportUnknownVariableType]
        place.own.mkdir(parents=True, exist_ok=True, mode=0o700)
        plan.report.unlink(missing_ok=True)  # So an old report is never taken for this run's
        log = place.own / "tests.log"
        env = {**os.environ, **plan.env}
        try:
            with log.open("wb") as output:
                process = subprocess.Popen(
                    plan.command,
                    cwd=place.root,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,  # So stopping it stops what it started too
                )
                self._process = process
                started = time.monotonic()
                while process.poll() is None:
                    if worker.is_cancelled or time.monotonic() - started > TESTS_TIMEOUT:
                        stop(process)
                        break
                    time.sleep(0.25)
        except OSError as error:
            said = f"could not run {plan.command[0]}: {error.strerror or error}"
            self.app.call_from_thread(self._ran, find_report(place, paths), said)  # pyright: ignore[reportUnknownMemberType]
            return
        finally:
            self._process = None
        code = process.returncode
        found = find_report(place, paths)
        said = ""
        if worker.is_cancelled:
            said = "the tests were stopped"
            found = Found(None, "", True, found.plan, found.how)
        elif not plan.report.is_file():
            said = f"the tests wrote no report (exit {code}): {last_line(log)}"
            found = Found(None, said, True, found.plan, found.how)
        elif code:
            said = f"some tests failed (exit {code}); the report is of this run"
        if self.app.is_running:  # pyright: ignore[reportUnknownMemberType]
            self.app.call_from_thread(self._ran, found, said)  # pyright: ignore[reportUnknownMemberType]

    def _tick(self) -> None:
        index = self.views.index(self.coverage) if self.coverage is not None else -1
        if 0 <= index < self.sidebar.option_count:
            self.sidebar.replace_option_prompt_at_index(index, self._label(index))
        self._update()
        self.post_message(self.Ticked())

    def _ran(self, found: Found, said: str) -> None:
        seconds = int(time.monotonic() - (self._tests_since or time.monotonic()))
        self._tests_since = None
        self._use(found)
        self.grid.show(self._files)  # Same squares, new colours
        self._stop_ticking()  # The spinner goes from the bar, the sidebar and the tab
        if self.is_stale:  # The files changed while the tests ran: read them again too
            self.post_message(self.RescanWanted())
        if said:
            self.notify(f"Coverage: {said}", timeout=8, markup=False)
        else:
            self.notify(f"Coverage: the tests ran in {seconds} s", timeout=4)

    def on_unmount(self) -> None:
        process = self._process
        if process is not None and process.poll() is None:
            stop(process)

    def note_token(self, token: str) -> None:
        """The repository changed: say so, but keep every square where it is until r."""
        stale = self.is_loaded and token != self._token
        if stale != self.is_stale:
            self.is_stale = stale
            self._update()

    # Choosing a map

    def _fill_sidebar(self) -> None:
        """Each map by name: what it found is in its squares, not here."""
        self.sidebar.clear_options()
        self.sidebar.add_options([Option(self._label(i)) for i in range(len(self.views))])
        self.sidebar.highlighted = self._choice

    def _label(self, index: int) -> Text:
        """The chosen map looks like the open file in Review: the label alone, in the theme's
        cursor colours, the same whichever pane has the keys (the border says which does)."""
        # A space each side, so the cursor is even. In the tree the space before a name is the
        # column for staged marks; here it only keeps the names in line with the file names.
        label = Text(f" {self.views[index].name} ")
        if self.tests_running and self.views[index] is self.coverage:  # Seen from any map
            label.append(f"{self.spinner()} ", None if index == self._choice else RUNNING)
        if index == self._choice:
            label.stylize(self._cursor_style())
        return label

    def _cursor_style(self) -> Style:
        names = self.app.get_css_variables()  # pyright: ignore[reportUnknownMemberType]
        color = names.get("block-cursor-foreground", "black").removeprefix("ansi_")
        background = names.get("block-cursor-background", "white").removeprefix("ansi_")
        return Style.parse(
            f"{names.get('block-cursor-text-style', 'bold')} {color} on {background}"
        )

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        """Only for the row highlighted now. An older event still queued (keys come fast, and
        choose moves the highlight too) would choose its row back, whose event chose this one
        again, without end: a loop at full CPU."""
        index = event.option_index
        if event.option_list is not self.sidebar or index != self.sidebar.highlighted:
            return
        if index != self._choice:
            self.choose(index)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list is self.sidebar:
            self.focus_grid()

    def choose(self, index: int) -> None:
        before, self._choice = self._choice, index % len(self.views)
        if self.sidebar.option_count:
            for i in {before, self._choice}:
                self.sidebar.replace_option_prompt_at_index(i, self._label(i))
        if self.sidebar.highlighted != self._choice:
            self.sidebar.highlighted = self._choice
        self.grid.show(self._files, self.views[self._choice])
        self._update()

    def cycle(self, direction: int) -> None:
        self.choose(self._choice + direction)

    # Panes

    def focus_grid(self) -> None:
        self.in_sidebar = False
        self.grid.focus()

    def focus_sidebar(self) -> None:
        self.in_sidebar = True
        self.sidebar.focus()

    def focus_current(self) -> None:
        (self.sidebar if self.in_sidebar else self.grid).focus()

    def lay_out_panes(self, narrow: bool) -> None:
        """Side by side when wide; otherwise only the pane in use, as in Review."""
        self.sidebar.set_class(narrow, "alone")
        self.sidebar.display = not narrow or self.in_sidebar
        self._body.display = not narrow or not self.in_sidebar
        self.sidebar.set_class(self.in_sidebar, "active")
        self._body.set_class(not self.in_sidebar, "active")
        # The panel beside the squares only when that leaves them room, else under them
        self._content.set_class(self.app.size.width >= WIDE, "wide")  # pyright: ignore[reportUnknownMemberType]
        self._update()

    # Titles and panel

    def on_map_grid_moved(self) -> None:
        self._update()

    def on_descendant_focus(self, _event: DescendantFocus) -> None:
        self._update()  # The panel's hints follow the keys

    def on_descendant_blur(self, _event: DescendantBlur) -> None:
        self._update()

    def _update(self) -> None:
        grid = self.grid
        view = grid.view
        self.sidebar.border_title = Text("Maps")
        title = Text(no_wrap=True, overflow="ellipsis")
        title.append(view.name, "bold").append(" · ", "dim")
        crumbs = [*grid.prefix] or [self._name]
        title.append(" › ".join(sanitize(c) for c in crumbs), "cyan")
        if grid.is_loaded:
            title.append(f" · {_count(len(grid.items), view.nouns)}", "dim")
            if by := grid.grouping():  # Why there are fewer squares than things
                title.append(f", a square per {by}", "dim")
        self._body.border_title = title
        self._bar.update(self._action_bar())
        self._panel.update(self._describe())

    # The action bar

    def _action_bar(self) -> Text:
        """The map's action and its key, with how fresh the data is; or the action running,
        whichever map started it, so that it shows wherever the author is."""
        view = self.grid.view
        width = max(1, self._bar.content_size.width)
        if (since := self._tests_since) is not None:
            here = view is self.coverage
            percent, last = how_far(self._log)
            fraction = None if percent is None else percent / 100
            label = "Running tests" if here else "Running tests on Coverage"
            seconds = f"{int(time.monotonic() - since)} s"
            return self._busy_bar(width, label, fraction, seconds, last, here)
        if self._reading is not None:
            done, total = self._reading
            fraction = done / total if total else None
            return self._busy_bar(
                width, "Reading files", fraction, f"{done:,}/{total:,}", "", False
            )
        bar = Text(no_wrap=True, overflow="ellipsis")
        bar.append_text(keycap("r")).append(f" {view.action}", "bold")
        note, style = self._freshness()
        if note:
            bar.append("    ").append(note, style)
        return bar

    def _busy_bar(
        self, width: int, label: str, fraction: float | None, tail: str, last: str, stop: bool
    ) -> Text:
        """A spinner and what is running, then a bar where how far is known (it is never made
        up), else the output's last line; then r Stop where it can be stopped."""
        head = Text(f"{self.spinner()} {label}", RUNNING)
        end = Text()
        if fraction is not None:
            end.append(f"  {int(fraction * 100)}%", "bold").append(" ·", "dim")
        end.append(f" {tail}")
        if stop:
            end.append("  ").append_text(keycap("r")).append(" Stop", ACTION_STYLE)
        room = width - head.cell_len - end.cell_len - 2
        middle = Text("  ")
        if fraction is not None and room >= 8:
            filled = round(room * min(1.0, fraction))
            middle.append("━" * filled, "bright_yellow")
            middle.append("━" * (room - filled), "bright_black")
        elif last and room >= 8:
            middle.append(Text(last, "bright_black", no_wrap=True, overflow="ellipsis"))
            middle.truncate(room + 2, overflow="ellipsis")
            middle.pad_right(room + 2 - middle.cell_len)
        else:
            middle = Text(" " * max(0, room + 2))
        return (
            Text(no_wrap=True, overflow="ellipsis")
            .append_text(head)
            .append_text(middle)
            .append_text(end)
        )

    def _freshness(self) -> tuple[str, str]:
        """What the data is and how old, in the bar after the action."""
        if self.is_stale:
            return "files changed since they were read", "bright_yellow"
        view, coverage, found = self.grid.view, self.coverage, self._found
        if view is coverage and coverage is not None:
            note = coverage.note(self._files) if self.is_loaded else ""
            if coverage.report is None and found is not None and found.how:
                note = f"{note} · {found.how}" if note else found.how
            return note, "bright_black"
        said: list[str] = []
        if self._read_at is not None:
            old = age(time.time() - self._read_at)
            said.append(f"read {old} ago" if old else "read just now")
        if self.is_loaded and (note := view.note(self._files)):
            said.append(note)
        return " · ".join(said), "bright_black"

    def _describe(self) -> Text:
        rows: list[Text] = []
        cell = self.grid.selected_cell
        if self._reading is not None and cell is None:
            rows.append(Text("Reading files…", "bright_black"))
        elif cell is not None:
            rows.extend(line for row in self._about(cell) for line in self._wrapped(row))
        legend = self._legend()
        room = self._panel_rows() - len(legend)  # The legend takes the last rows
        if len(rows) > room:
            rows = [*rows[: max(0, room - 1)], Text("…", "bright_black")]
        # Only while the squares have the keys: in the list of maps, enter shows a map
        hints = self._hints(cell) if cell is not None and self.grid.has_focus else []
        while hints and room - len(rows) < len(hints) + 2:  # Facts first: a blank row either side
            hints.pop()
        rows.extend(Text() for _ in range(room - len(rows) - (len(hints) + 1 if hints else 0)))
        rows.extend([*hints, Text()] if hints else [])
        rows.extend(legend)
        text = Text(no_wrap=True, overflow="ellipsis")
        for i, row in enumerate(rows):
            row.truncate(self._width(), overflow="ellipsis")  # One row each: the legend stays last
            text.append("\n" if i else "").append_text(row)
        return text

    def _wrapped(self, row: Text) -> list[Text]:
        """A row on at most two lines, the second under the first's words, then cut: so a long
        list of lines not run cannot push the rest off the panel."""
        width = self._width()
        if row.cell_len <= width:
            return [row]
        lines = list(row.wrap(self.app.console, max(1, width - 2)))  # pyright: ignore[reportUnknownMemberType]
        rest = [line.copy() for line in lines[1:]]
        for line in rest:
            line.rstrip()  # Wrapping leaves the space it broke at
        second = Text("  ").append_text(Text(" ").join(rest))
        return [lines[0], second]  # The second is cut to the width when drawn

    def _width(self) -> int:
        return max(1, self._panel.content_size.width)

    def _panel_rows(self) -> int:
        if self._content.has_class("wide"):
            return max(3, self._panel.content_size.height)
        return NARROW_PANEL - 1  # Less its rule

    def _about(self, cell: Cell) -> list[Text]:
        """What the square is, and what was found there."""
        grid = self.grid
        view = grid.view
        if cell.is_one:
            item = grid.items[cell.first]
            rows = [Text(sanitize(item.path), "cyan")]
            if (unit := item.unit) is not None:
                name = Text(sanitize(unit.name), "bold")
                last = unit.opens_at + unit.size - 1  # The lines counted
                rows.append(name.append(f" · lines {unit.opens_at}–{last}", "dim"))
            for level, said in view.describe(item):
                rows.append(_square(view, level).append(f" {said}"))
            return rows
        items = grid.cell_items(cell)
        if cell.group is not None:
            name, kind = "/".join(cell.group), grid.kind(cell)
        else:
            name, kind = f"{items[0].parts[-1]} … {items[-1].parts[-1]}", "part of a folder"
        rows = [Text(sanitize(name), "cyan").append(f" · {kind}", "dim")]
        rows.append(Text(_count(len(items), view.nouns)))
        levels = [view.level(item) for item in items]
        names = dict(view.legend())  # Each map's own words: "too large", "under 50%"
        for level in (Level.FAR, Level.OVER, Level.NONE, Level.UNCHECKED):
            if count := levels.count(level):
                rows.append(_square(view, level).append(f" {count:,} {names[level]}"))
        return rows

    def _hints(self, cell: Cell) -> list[Text]:
        """What enter does with the selected square, and where esc goes, naming them: the keys
        alone, in the footer, do not say that a box opens into its functions."""
        grid = self.grid
        if cell.is_one:
            item = grid.items[cell.first]
            line = grid.view.opens_at(item)
            said = "read it in Review" + (f", at line {line:,}" if line > 1 else "")
        else:
            count = _count(cell.last - cell.first + 1, grid.view.nouns)
            said = f"show its {count}" if cell.group is not None else f"show these {count}"
        hints = [("enter", said)]
        if back := grid.back_to():
            hints.append(("esc", f"back to {sanitize(back)}"))
        # A keycap's style covers its whole Text, so the words are appended beside it, not to it
        return [
            Text().append_text(keycap(key)).append(f" {what}", ACTION_STYLE) for key, what in hints
        ]

    def _legend(self) -> list[Text]:
        """What each colour means, on as few rows as the panel's width allows; then, when some
        squares are groups, what each shape means, on a row of its own."""
        view = self.grid.view
        rows = [Text()]
        items = [_square(view, level).append(f" {label}", "dim") for level, label in view.legend()]
        if by := self.grid.grouping():
            shapes = [
                Text(SQUARE).append(f" one {view.nouns[0]}", "dim"),
                Text(GROUP).append(f" a {by}", "dim"),
            ]
            items.extend([Text(), *shapes])  # The empty one starts a row
        for item in items:
            if not item or (rows[-1] and rows[-1].cell_len + 2 + item.cell_len > self._width()):
                rows.append(Text())
            if item:
                rows[-1].append("  " if rows[-1] else "").append_text(item)
        return rows


def _square(view: View, level: Level) -> Text:
    """A square in a level's colour on this map, which what follows it does not take."""
    return Text().append(SQUARE, colors(view)[level])


def _count(count: int, nouns: tuple[str, str]) -> str:
    return f"{count:,} {nouns[count != 1]}"
