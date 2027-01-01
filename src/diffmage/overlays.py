"""Overlays. Each closes with q or esc, and answers with what was chosen; all but Working, which
waits for Git and is closed by the app."""

from __future__ import annotations

import time
from collections.abc import Sequence
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Rule, Static, TextArea, Tree
from textual.widgets.option_list import Option
from textual.widgets.tree import TreeNode

from diffmage import spinner
from diffmage.keys import ACTION_STYLE, hint_line
from diffmage.model import Mark
from diffmage.text import sanitize

BACK: BindingType = Binding("q,escape", "back", show=False)


class VimTree[T](Tree[T]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j", "cursor_down", show=False),
        Binding("k", "cursor_up", show=False),
        Binding("g", "scroll_home", show=False),
        Binding("G", "scroll_end", show=False),
        Binding("l,right", "select_cursor", show=False),
        Binding("h,left", "close_or_parent", show=False),
        Binding("ctrl+d", "page_down", show=False),
        Binding("ctrl+u", "page_up", show=False),
    ]

    def go_to(self, node: TreeNode[T]) -> None:
        """Move to a node that was just added. Lines are numbered only when asked for."""
        if self.last_line >= 0 and node.line >= 0:
            self.move_cursor(node)

    def action_close_or_parent(self) -> None:
        node = self.cursor_node
        if node is None:
            return
        if node.allow_expand and node.is_expanded:
            node.collapse()
        elif node.parent is not None and node.parent is not self.root:
            self.move_cursor(node.parent)


class FindInput(Input):
    """Filters a tree while typing. Enter keeps the filter, esc drops it."""

    class Closed(Message):
        def __init__(self, keep: bool) -> None:
            super().__init__()
            self.keep = keep

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("enter,down", "close(True)", show=False),
        Binding("escape", "close(False)", show=False),
    ]

    def action_close(self, keep: bool) -> None:
        self.post_message(self.Closed(keep))


class VimList(OptionList):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("j", "cursor_down", show=False),
        Binding("k", "cursor_up", show=False),
        Binding("g", "first", show=False),
        Binding("G", "last", show=False),
        Binding("l,right", "select", show=False),
        Binding("ctrl+d", "page_down", show=False),
        Binding("ctrl+u", "page_up", show=False),
    ]


class ListOverlay[T](ModalScreen[T | None]):
    """A list to choose from. What a choice means is up to the subclass."""

    BINDINGS: ClassVar[list[BindingType]] = [BACK]

    def __init__(self, title: str, rows: Sequence[Text], hint: str, intro: Text | None = None):
        super().__init__()
        self._title = title
        self._rows = rows
        self._hint = hint
        self._intro = intro
        self.start = 0  # The row the cursor starts on

    def compose(self) -> ComposeResult:
        with Vertical(classes="panel"):
            yield Static(Text(self._title), id="title")
            if self._intro is not None:
                with VerticalScroll(can_focus=False, classes="intro"):
                    yield Static(self._intro)
            yield VimList(*(Option(row) for row in self._rows))
            yield Static(hint_line(self._hint), classes="hint")

    def on_mount(self) -> None:
        self.query_one(VimList).highlighted = self.start if self._rows else None

    @property
    def highlighted(self) -> int | None:
        return self.query_one(VimList).highlighted

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.choose(event.option_index)

    def choose(self, index: int) -> None:
        raise NotImplementedError

    def action_back(self) -> None:
        self.dismiss(None)


class Working(ListOverlay[None]):
    """While Git works (committing, pushing, pulling, fetching): the dialog's title and what it
    acts on, its answers turned into one row, the spinner and what is going on, as the chosen
    row of the commit dialog turns into "Suggesting messages". Every key waits: stopping Git
    halfway could leave it unclear what was done. The app closes it when Git is done."""

    BINDINGS: ClassVar[list[BindingType]] = [Binding("q,escape", "wait", show=False)]

    def __init__(self, title: str, doing: str, intro: Text | None = None) -> None:
        super().__init__(title, [spinner.row(doing, 0)], "", intro)
        self._doing = doing
        self._started = time.monotonic()

    def on_mount(self) -> None:
        super().on_mount()
        self.query_one(".panel").add_class("commit")  # As tall as what it says
        self.query_one(".hint", Static).update(Text("wait for it to finish", ACTION_STYLE))
        self.set_interval(spinner.FRAME_SECONDS, self._tick)

    def _tick(self) -> None:
        row = spinner.row(self._doing, time.monotonic() - self._started)
        self.query_one(VimList).replace_option_prompt_at_index(0, row)

    def choose(self, index: int) -> None:
        pass  # Nothing to choose while it works

    def action_wait(self) -> None:
        pass

    def action_back(self) -> None:
        pass


class CompareOverlay(ListOverlay[str]):
    """B: what the reader compares. Answers with the chosen key.

    The cursor starts on the first choice not in use, as B is mostly pressed to switch.
    """

    def __init__(self, choices: Sequence[tuple[str, Text]], current: str) -> None:
        rows = [
            Text("● ", "green").append_text(row) if key == current else Text("  ").append_text(row)
            for key, row in choices
        ]
        super().__init__("Compare", rows, "enter choose   esc cancel")
        self._keys = [key for key, _ in choices]
        self.start = next((i for i, key in enumerate(self._keys) if key != current), 0)

    def on_mount(self) -> None:
        self.query_one(".panel").add_class("commit")  # As tall as its choices

    def choose(self, index: int) -> None:
        self.dismiss(self._keys[index])


class MarksOverlay(ListOverlay[Mark]):
    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("y", "copy", show=False),
        Binding("D", "clear", show=False),
    ]

    class CopyRequested(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    class ClearRequested(Message):
        def __init__(self, mark: Mark) -> None:
            super().__init__()
            self.mark = mark

    def __init__(self, marks: list[Mark]) -> None:
        self._marks = marks
        super().__init__(
            f"Marks · {len(marks)}",
            [_mark_row(m) for m in marks],
            "enter go   y copy all   D clear mark   q back",
        )

    def choose(self, index: int) -> None:
        self.dismiss(self._marks[index])

    def action_copy(self) -> None:
        self.post_message(self.CopyRequested(marks_markdown(self._marks)))

    def action_clear(self) -> None:
        index = self.highlighted
        if index is None:
            return
        self.post_message(self.ClearRequested(self._marks.pop(index)))
        self.query_one(VimList).remove_option_at_index(index)
        self.query_one("#title", Static).update(f"Marks · {len(self._marks)}")


class MarkDialog(ModalScreen[str | None]):
    """A mark's comment, on as many lines as it needs: links and quotes from a chat included.

    enter starts a new line, so a pasted quote keeps its lines; ctrl+s saves, as ctrl+enter
    does not reach the app in many terminals. esc cancels and keeps what was typed as a draft.
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("ctrl+s", "save", show=False, priority=True),
        Binding("escape", "back", show=False, priority=True),
    ]

    def __init__(self, title: str, draft: str) -> None:
        super().__init__()
        self._title = title
        self.draft = draft

    def compose(self) -> ComposeResult:
        with Vertical(classes="panel mark"):
            yield Static(Text(self._title), id="title")
            yield TextArea(self.draft, soft_wrap=True, highlight_cursor_line=False)
            yield Static(hint_line("ctrl+s save   esc cancel"), classes="hint")

    def on_mount(self) -> None:
        self._to_end()

    def _to_end(self) -> None:
        area = self.query_one(TextArea)
        area.move_cursor(area.document.end)
        area.focus()

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self.draft = event.text_area.text

    def action_save(self) -> None:
        self.dismiss(self.draft.strip())

    def action_back(self) -> None:
        self.dismiss(None)


class TextOverlay(ModalScreen[None]):
    """Something to read."""

    BINDINGS: ClassVar[list[BindingType]] = [
        BACK,
        Binding("j,down", "scroll(1)", show=False),
        Binding("k,up", "scroll(-1)", show=False),
        Binding("ctrl+d", "scroll(8)", show=False),
        Binding("ctrl+u", "scroll(-8)", show=False),
    ]

    FRAME_SECONDS = 2.0

    def __init__(self, title: str, body: Text, before: Sequence[Text] = ()) -> None:
        """`before` comes above a rule across the whole width, set apart from the body. Given
        more than one, they take turns, every FRAME_SECONDS: help's star twinkles."""
        super().__init__()
        self._title = title
        self._body = body
        self._before = before
        self._frame = 0

    def compose(self) -> ComposeResult:
        with Vertical(classes="panel"):
            if self._title:  # Help has none: the credits atop it say what it is
                yield Static(Text(self._title), id="title")
            with VerticalScroll(can_focus=False):
                if self._before:
                    yield Static(self._before[0], classes="before")
                    yield Rule()
                yield Static(self._body)
            yield Static(hint_line("j k scroll   q back"), classes="hint")

    def on_mount(self) -> None:
        if len(self._before) > 1:  # The timer goes with the screen when it closes
            self.set_interval(self.FRAME_SECONDS, self._next_frame)

    def _next_frame(self) -> None:
        self._frame = (self._frame + 1) % len(self._before)
        self.query_one(".before", Static).update(self._before[self._frame])

    def action_scroll(self, lines: int) -> None:
        self.query_one(VerticalScroll).scroll_relative(y=lines, animate=False)

    def action_back(self) -> None:
        self.dismiss(None)


def _mark_row(mark: Mark) -> Text:
    row = Text(f"{sanitize(mark.path)}:{mark.place}", "dim")
    if mark.scope != "local":
        row.append(f"  {sanitize(mark.scope)}")
    sign, style = ("✓", "green") if mark.handled else ("⚑", "bright_yellow")
    if mark.old_code:  # Its code changed: kept for reading, no longer flagged
        sign, style = "○", "dim"
    first, *more = mark.comment.splitlines() or ["(no comment)"]
    row.append(f"\n  {sign} {sanitize(first)}{' …' * bool(more)}", style)
    return row


def marks_markdown(marks: list[Mark]) -> str:
    """Marks as Markdown, for pasting into any agent."""
    return "\n".join(
        f"- `{mark.path}:{mark.place}` " + (mark.comment or "(no comment)").replace("\n", "\n  ")
        for mark in marks
    )


HELP = """\
j k, up down      move
h l               along a line
gg  G             top, bottom
^d  ^u            half page
←  →              next, previous block, on into the next file
shift ← →         next, previous block not reviewed, in any file
zz                centre the line
/  n  N           search, next, previous

x  X              toggle explanation: this, all
space             in code: reviewed on/off
v                 select lines
y                 copy selection
m  M              add a mark, all marks

tab               files / code
b                 changed or all files
[  ]              uncommitted or branch (tabs atop the files)
B                 compare: uncommitted, branch, other base
enter  l          in files: read the file
space  a          in files: stage / unstage this, all
space             in files of a branch: file reviewed
/  m              in files: find, mark the file
d                 changes only / whole file
e                 open $EDITOR here
r                 new code held back while selecting
c                 commit what is staged (suggested messages)
P  p              push to remote, pull from it (fast-forward only)
f                 fetch now; it also happens every 20 s
esc               back: selection, search, then to files
q                 quit

1  2              review, map: a square for each file or function
In the map:
tab               maps / squares
[  ]              next, previous map
h j k l, arrows   move a square
shift ← →         next, previous finding
enter             open the file or function; zoom into a group
esc               out of a folder, then to the maps
/  n  N           find a file, next, previous
r                 this map's action: rescan, run the tests; again: stop

Keys can be changed in ~/.config/diffmage/config.toml
"""
