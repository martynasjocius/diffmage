"""The reader: code with explanations between its lines. It never changes code."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from typing import ClassVar

from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from textual import work
from textual.binding import Binding, BindingType
from textual.events import Key, Resize
from textual.geometry import Size
from textual.message import Message
from textual.scroll_view import ScrollView
from textual.strip import Strip

from diffmage.anchors import locate
from diffmage.config import View
from diffmage.highlight import Span, highlight
from diffmage.layout import (
    GUTTER_WIDTH,
    CodeRow,
    Fold,
    GapRow,
    MarkRow,
    NoteRow,
    Row,
    SpaceRow,
    build_rows,
)
from diffmage.model import Block, LineKind, Mark, SourceFile
from diffmage.text import sanitize
from diffmage.workspace import Workspace, anchor_for, side_of

SCROLL_MARGIN = 2
BLOCK_CONTEXT = 3  # Lines of code kept above a block reached with the arrows
AGE_REFRESH = 60  # Seconds between updates of how long ago explanations were written
HIGHLIGHT_AT_ONCE = 1_500  # Lines. More than this is coloured in the background.
MARK_STYLE = Style(color="bright_yellow")
# A mark's comment as a sticky note: strings are yellow-ish, and every other colour means something
MARK_NOTE_STYLE = Style(color="yellow", reverse=True)
QUIET = Style(color="bright_black")
KIND_STYLES = {
    LineKind.CONTEXT: QUIET,
    LineKind.ADDED: Style(color="green", bold=True),
    LineKind.DELETED: Style(color="red", bold=True),
}


class CodeView(ScrollView, can_focus=True):
    DEFAULT_CSS = """
    CodeView {
        height: 1fr; overflow-x: hidden; overflow-y: scroll; scrollbar-size-vertical: 1;
        scrollbar-background: ansi_default; scrollbar-background-hover: ansi_default;
        scrollbar-color: ansi_bright_black; scrollbar-color-hover: ansi_bright_black;
        scrollbar-color-active: ansi_bright_black;
    }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j,down", "move(1)", show=False, id="down"),
        Binding("k,up", "move(-1)", show=False, id="up"),
        Binding("l", "move_column(1)", show=False, id="right"),
        Binding("h", "move_column(-1)", show=False, id="left"),
        Binding("ctrl+d,pagedown", "half_page(1)", show=False, id="half_page_down"),
        Binding("ctrl+u,pageup", "half_page(-1)", show=False, id="half_page_up"),
        Binding("G,end", "last_line", show=False, id="bottom"),
        Binding("home", "first_line", show=False, id="top"),
        # Left and right jump between blocks: with up and down, four keys review a change.
        Binding("right", "jump_block(1)", show=False, id="next_block"),
        Binding("left", "jump_block(-1)", show=False, id="previous_block"),
        # With shift, only to what is not reviewed yet: the new code after the agent's next turn.
        Binding("shift+right", "jump_unreviewed(1)", show=False, id="next_unreviewed"),
        Binding("shift+left", "jump_unreviewed(-1)", show=False, id="previous_unreviewed"),
        Binding("v", "select", show=False, id="select"),
        Binding("space", "toggle_reviewed", show=False, id="reviewed"),
        Binding("x", "toggle_explanation", show=False, id="toggle"),
        Binding("X", "cycle_explanations", show=False, id="toggle_all"),
        Binding("d", "toggle_changes_only", show=False, id="changes_only"),
        Binding("n", "search_next(1)", show=False, id="search_next"),
        Binding("N", "search_next(-1)", show=False, id="search_previous"),
    ]

    class Changed(Message):
        """The cursor or file changed."""

    class Reviewed(Message):
        """Something was marked as reviewed, or no longer is."""

    class EndReached(Message):
        """A block jump went past the last block, or before the first: go on in another file.
        unreviewed: the jump was to what is not reviewed, so only such a file will do."""

        def __init__(self, direction: int, unreviewed: bool = False) -> None:
            super().__init__()
            self.direction = direction
            self.unreviewed = unreviewed

    def __init__(self, file: SourceFile, workspace: Workspace, view: View, line: int = 0) -> None:
        super().__init__()
        self.file = file
        self.line = max(0, min(line, len(file.lines) - 1))
        self.column = 0
        self._is_placed = False
        self.default_fold = Fold(view.comments)
        self.search = ""
        self._workspace = workspace
        self._marks: list[Mark] = []
        self._reviewed: frozenset[int] = frozenset()
        self._note_style = Style(color=view.color)
        self._folds: dict[str, dict[int, Fold]] = {}
        self._changes_only = False
        self._wrap = view.wrap
        self._left = 0  # First visible column when lines are not wrapped.
        self._selection_start: int | None = None
        self._pending_key = ""
        self._pending_highlight = False
        self._rows: list[Row] = []
        self._row_of: dict[int, int] = {}
        self._texts: list[str] = []
        self._spans: list[list[Span]] = []
        self._load(file)

    # State

    @property
    def selection(self) -> tuple[int, int]:
        """The selected lines, or the cursor's line."""
        start = self.line if self._selection_start is None else self._selection_start
        return min(start, self.line), max(start, self.line)

    @property
    def is_selecting(self) -> bool:
        return self._selection_start is not None

    @property
    def current_block(self) -> Block | None:
        return self.file.block_at(self.line)

    def selected_text(self) -> str:
        """The original code, without explanations."""
        start, end = self.selection
        return "\n".join(line.text for line in self.file.lines[start : end + 1])

    def open(self, file: SourceFile, line: int | None = None) -> None:
        """Show a file at a line, or, without one, at its first change near the top."""
        self._load(file)
        self.clear_selection()
        first = first_change(file)
        self.line = max(0, min(first if line is None else line, len(file.lines) - 1))
        self.column = 0
        self.relayout(keep_row=False)
        if line is None and first:
            self._show_block_at_top()
        else:
            self._scroll_to_cursor(center=True)

    def on_mount(self) -> None:
        self.set_interval(AGE_REFRESH, self._refresh_ages)

    def _refresh_ages(self) -> None:
        """Keep "3h ago" true. The date line never wraps, so the rows stay where they are."""
        if self._is_placed and any(block.explanation.created for block in self.file.blocks):
            self.relayout()

    def on_focus(self) -> None:
        self.refresh()  # The cursor is drawn only while the code has the keys

    def on_blur(self) -> None:
        self.refresh()

    def clear_selection(self) -> None:
        self._selection_start = None
        self.refresh()

    def clear_search(self) -> None:
        self.search = ""
        self.refresh()

    def _load(self, file: SourceFile) -> None:
        self.file = file
        self._texts = [sanitize(line.text) for line in file.lines]
        self._left = 0
        self._spans = [[] for _ in file.lines]
        if len(file.lines) <= HIGHLIGHT_AT_ONCE:
            self._spans = highlight(file)
        else:
            self._pending_highlight = True
        self.load_notes()

    @work(thread=True, exclusive=True, group="highlight")
    def _highlight_later(self, file: SourceFile) -> None:
        spans = highlight(file)
        if self.is_attached:
            self.app.call_from_thread(self._set_spans, file, spans)  # pyright: ignore[reportUnknownMemberType]

    def _set_spans(self, file: SourceFile, spans: list[list[Span]]) -> None:
        if file is self.file:
            self._spans = spans
            self.refresh()

    def use(self, workspace: Workspace) -> None:
        """Read another comparison's personal data, as after B. The app opens a file next."""
        self._workspace = workspace

    def load_notes(self) -> None:
        """Read the personal data of the open file again."""
        self._marks = self._workspace.marks(self.file)
        self._reviewed = self._workspace.reviewed(self.file)

    def replace(self, file: SourceFile) -> None:
        """Show a newer version of the open file, staying on the same code."""
        line = min(self.line, len(file.lines) - 1)
        if file.lines != self.file.lines and self.file.lines:
            anchor = anchor_for(self.file, self.line, self.line)
            side = side_of(file, anchor.side)
            if found := locate(anchor, side.content, side.digest):
                line = side.display[found.start]
            self.clear_selection()
        old_row = self._row_of.get(self.line, 0) - round(self.scroll_y)
        self._load(file)
        self.line = max(line, 0)
        self.column = 0 if self.line >= len(self._texts) else self.column
        self._row_of = {self.line: old_row + round(self.scroll_y)}
        self.relayout()

    # Layout

    def relayout(self, keep_row: bool = True) -> None:
        """Rebuild the rows, keeping the cursor's line on the same screen row."""
        screen_row = self._row_of.get(self.line, 0) - round(self.scroll_y)
        self._rows = build_rows(
            self.file,
            self._marks,
            self.scrollable_content_region.width,
            self.default_fold,
            self._folds.get(self.file.path, {}),
            self._changes_only,
            self._wrap,
            self._workspace.asks_why,
        )
        if self._pending_highlight:
            self._pending_highlight = False
            self._highlight_later(self.file)
        self._row_of = {}
        for i, row in enumerate(self._rows):
            if isinstance(row, CodeRow):
                self._row_of.setdefault(row.line, i)
        if self.line not in self._row_of:
            self.line = self._nearest_shown()
            self.column = 0
        self.virtual_size = Size(self.scrollable_content_region.width, len(self._rows))
        if keep_row:
            self.scroll_to(y=self._cursor_row - screen_row, animate=False, immediate=True)
            self._scroll_to_cursor()
        self.refresh()
        self.post_message(self.Changed())

    def _nearest_shown(self) -> int:
        distance = {line: abs(line - self.line) for line in self._row_of}
        return min(distance, key=distance.__getitem__, default=0)

    @property
    def _cursor_row(self) -> int:
        row = self._row_of.get(self.line, 0)
        while row + 1 < len(self._rows):
            following = self._rows[row + 1]
            if not (isinstance(following, CodeRow) and following.is_continuation):
                break
            if self.column < following.start:
                break
            row += 1
        return row

    def _scroll_to_cursor(self, center: bool = False) -> None:
        height = max(self.scrollable_content_region.height, 1)
        row = self._cursor_row
        margin = min(SCROLL_MARGIN, (height - 1) // 2)
        top = round(self.scroll_y)
        if center:
            top = row - height // 2
        elif self.line == next(iter(self._row_of), 0):
            # Nothing but explanations can be above the first line, so show them.
            top = max(0, row - height + 1)
        elif row < top + margin:
            top = row - margin
        elif row > top + height - 1 - margin:
            top = row - height + 1 + margin
        self.scroll_to(y=max(0, top), animate=False, immediate=True)

    def on_resize(self, _event: Resize) -> None:
        self.relayout(keep_row=self._is_placed)
        if not self._is_placed:
            self._is_placed = True
            if self.line and self.line == first_change(self.file):
                self._show_block_at_top()
            elif self.line:
                self._scroll_to_cursor(center=True)

    # Movement

    def _go_to(self, line: int, column: int | None = None) -> None:
        if line >= len(self._texts):
            return
        self.line = line
        if column is not None:
            self.column = column
        self.column = max(0, min(self.column, len(self._texts[line]) - 1))
        self._scroll_sideways()
        self._scroll_to_cursor()
        self.refresh()
        self.post_message(self.Changed())

    def _show_block_at_top(self) -> None:
        """Scroll so the block, with its explanation, starts near the top, after a few lines of
        code for context. The cursor stays on screen even when the explanation is long."""
        height = max(self.scrollable_content_region.height, 1)
        first = self._row_of.get(self.line, 0)
        while first > 0 and isinstance(self._rows[first - 1], NoteRow | MarkRow | SpaceRow):
            first -= 1
        top = first - min(BLOCK_CONTEXT, height // 4)
        margin = min(SCROLL_MARGIN, (height - 1) // 2)
        top = max(top, self._cursor_row - height + 1 + margin)
        self.scroll_to(y=max(0, top), animate=False, immediate=True)
        self.refresh()

    def _scroll_sideways(self) -> None:
        if self._wrap:
            return
        width = max(self.scrollable_content_region.width - GUTTER_WIDTH, 2)
        before = cell_len(self._texts[self.line][: self.column])
        if before < self._left:
            self._left = max(0, before - width // 4)
        elif before >= self._left + width - 1:
            self._left = before - width + 1 + width // 4

    def action_move(self, step: int) -> None:
        shown = list(self._row_of)
        if not shown:
            return
        index = bisect_left(shown, self.line) + step
        self._go_to(shown[max(0, min(index, len(shown) - 1))])

    def action_move_column(self, step: int) -> None:
        self._go_to(self.line, max(0, self.column + step))

    def action_half_page(self, direction: int) -> None:
        self.action_move(direction * max(self.scrollable_content_region.height // 2, 1))

    def action_first_line(self) -> None:
        self._go_to(min(self._row_of, default=0))

    def action_last_line(self) -> None:
        self._go_to(max(self._row_of, default=0))

    def action_jump_block(self, direction: int) -> None:
        """Go to the next or previous block or change, or mark if the file has neither."""
        stops = [unit[0] for unit in self.file.stops()]
        stops = stops or [mark.start for mark in self._marks if not mark.old_code]
        stops = sorted({line for line in stops if line in self._row_of})
        if direction > 0:
            index = bisect_right(stops, self.line)
        else:
            index = bisect_left(stops, self.line) - 1
        if 0 <= index < len(stops):
            self.jump_to(stops[index])
        else:
            self.post_message(self.EndReached(direction))

    def _unreviewed_stops(self) -> list[int]:
        units = self.file.stops()
        stops = {a for a, b in units if not self.file.is_reviewed((a, b), self._reviewed)}
        return sorted(line for line in stops if line in self._row_of)

    def action_jump_unreviewed(self, direction: int) -> None:
        """Go to the next or previous block or change that is not reviewed, in any file."""
        stops = self._unreviewed_stops()
        if direction > 0:
            index = bisect_right(stops, self.line)
        else:
            index = bisect_left(stops, self.line) - 1
        if 0 <= index < len(stops):
            self.jump_to(stops[index])
        else:
            self.post_message(self.EndReached(direction, unreviewed=True))

    def jump_unreviewed_edge(self, direction: int) -> None:
        """In a file just opened: its first unreviewed block going on, its last going back."""
        if stops := self._unreviewed_stops():
            self.jump_to(stops[0] if direction > 0 else stops[-1])

    def jump_to(self, line: int) -> None:
        """Go to a block, shown near the top."""
        self._go_to(line, 0)
        self._show_block_at_top()

    def action_search_next(self, direction: int) -> None:
        if not self.search:
            return
        needle = self.search.casefold()
        found = [i for i in self._row_of if needle in self._texts[i].casefold()]
        if not found:
            self.notify(f"Not found: {self.search}", timeout=2, markup=False)
            return
        if direction > 0:
            line = found[bisect_right(found, self.line) % len(found)]
        else:
            line = found[bisect_left(found, self.line) - 1]
        self._go_to(line, max(0, self._texts[line].casefold().find(needle)))

    def on_key(self, event: Key) -> None:
        """Two-key commands: gg and zz."""
        pair = self._pending_key + event.key
        self._pending_key = event.key if event.key in {"g", "z"} and len(pair) == 1 else ""
        if pair == "gg":
            self.action_first_line()
        elif pair == "zz":
            self._scroll_to_cursor(center=True)
        else:
            return
        event.stop()

    # Actions on blocks and lines

    def action_select(self) -> None:
        self._selection_start = None if self.is_selecting else self.line
        self.refresh()

    def action_toggle_reviewed(self) -> None:
        if not self.file.path or not self.file.lines:  # Not a file, such as Git's output
            return
        start, end = self.selection if self.is_selecting else self.file.unit_at(self.line)
        lines = frozenset(range(start, end + 1))
        done = self.file.needs_review(start, end) <= self._reviewed  # As the count sees it
        self._reviewed = self._reviewed - lines if done else self._reviewed | lines
        self._workspace.set_reviewed(self.file, self._reviewed)
        self.clear_selection()
        self.post_message(self.Reviewed())

    def action_toggle_explanation(self) -> None:
        block = self.current_block
        if block is None:
            self.notify("No explanation here", timeout=2)
            return
        folds = self._folds.setdefault(self.file.path, {})
        folds[block.id] = folds.get(block.id, self.default_fold).toggled()
        self.relayout()

    def action_cycle_explanations(self) -> None:
        self.default_fold = self.default_fold.next()
        self._folds.clear()
        self.relayout()

    def action_toggle_changes_only(self) -> None:
        if not self.file.is_changed:
            self.notify("This file has no changes", timeout=2)
            return
        self._changes_only = not self._changes_only
        self.relayout()

    # Drawing

    def render_line(self, y: int) -> Strip:
        width = self.scrollable_content_region.width
        index = y + round(self.scroll_y)
        if index >= len(self._rows):
            return Strip.blank(width)
        match self._rows[index]:
            case CodeRow() as row:
                segments = self._draw_code(row)
            case NoteRow(block, text, quiet):
                note = self.file.blocks[block]
                bar = "▌" if note is self.current_block else " "
                style = self._note_style + Style(dim=note.outdated or quiet)
                # ✦ in the +/- column: like them, it says what kind of row this is
                segments = [
                    Segment(f" {bar}", self._note_style + Style(dim=note.outdated)),
                    Segment("     ✦ ", self._note_style + Style(bold=True, dim=note.outdated)),
                    Segment(text, style),
                ]
            case MarkRow(text, is_first):
                icon = "⚑" if is_first else " "
                lead = len(text) - len(text.lstrip(" "))
                segments = [
                    Segment(f"     {icon}   {text[:lead]}", MARK_STYLE),
                    Segment(f" {text[lead:]} ", MARK_NOTE_STYLE),
                ]
            case SpaceRow():
                segments = []
            case GapRow(hidden):
                noun = "line" if hidden == 1 else "lines"
                segments = [Segment(f"     ⋯   {hidden} unchanged {noun}", QUIET)]
        return Strip(segments).adjust_cell_length(width)

    def _draw_code(self, row: CodeRow) -> list[Segment]:
        line = self.file.lines[row.line]
        block = self.current_block
        in_block = block is not None and row.line in block
        is_cursor = row.line == self.line
        first, last = self.selection
        selected = self.is_selecting and first <= row.line <= last

        if any(row.line in mark for mark in self._marks):
            state, state_style = "⚑", MARK_STYLE
        elif row.line in self._reviewed:
            state, state_style = "✓", Style(color="green")
        else:
            state, state_style = " ", QUIET
        number = line.new_number if line.new_number is not None else line.old_number
        label = "   ↳" if row.is_continuation else f"{number:>4}"
        number_style = Style(bold=True) if is_cursor and self.has_focus else QUIET
        segments = [
            Segment(state, state_style),
            Segment("▌" if in_block else " ", self._note_style),
            Segment(label[-4:], number_style),
            Segment(f" {line.kind.value} ", KIND_STYLES[line.kind]),
        ]

        base = Style(reverse=True) if selected else Style()
        if line.kind is LineKind.DELETED:
            base += Style(color="red", dim=True)
        elif self.file.is_changed and not line.is_change:
            base += Style(dim=True)
        code = self._slice(row, base, recolor=line.kind is LineKind.DELETED)
        if is_cursor and self.has_focus and self._holds_cursor(row):
            code = _with_cursor(code, self.column - row.start)
        if not self._wrap:
            code = list(Strip(code).crop(self._left))
        return segments + code

    def _holds_cursor(self, row: CodeRow) -> bool:
        return row.start <= self.column < row.end or (row.start == row.end == 0)

    def _slice(self, row: CodeRow, base: Style, recolor: bool) -> list[Segment]:
        """The part of a line's highlighted text that belongs on this row."""
        text = self._texts[row.line]
        segments: list[Segment] = []
        position = 0
        for length, style in self._spans[row.line]:
            start, end = max(position, row.start), min(position + length, row.end)
            if start < end:
                segments.append(Segment(text[start:end], base if recolor else style + base))
            position += length
        if position < row.end:
            segments.append(Segment(text[max(position, row.start) : row.end], base))
        return segments


def first_change(file: SourceFile) -> int:
    """Where reading a file starts: its first change (or block, if unchanged), else its top."""
    return next(iter(file.stops()), (0, 0))[0]


def _with_cursor(segments: list[Segment], column: int) -> list[Segment]:
    """Draw the character at `column` as a block cursor."""
    result: list[Segment] = []
    position = 0
    for text, style, _ in segments:
        offset = column - position
        position += len(text)
        if not 0 <= offset < len(text):
            result.append(Segment(text, style))
            continue
        cursor = (style or Style()) + Style(reverse=not (style and style.reverse), dim=False)
        result.append(Segment(text[:offset], style))
        result.append(Segment(text[offset], cursor))
        result.append(Segment(text[offset + 1 :], style))
    return result or [Segment(" ", Style(reverse=True))]
