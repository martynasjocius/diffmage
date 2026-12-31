"""Committing: whether to stage everything, which message, and whether to push or pull."""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from typing import ClassVar

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from diffmage import spinner
from diffmage.commit import Pull, Push
from diffmage.keys import hint_line
from diffmage.messages import SuggestError
from diffmage.overlays import ListOverlay, VimList
from diffmage.text import sanitize

OWN = "own"
SUGGEST = "suggest"


def files(count: int) -> str:
    return f"{count} file{'s' * (count != 1)}"


class StageAll(ListOverlay[bool]):
    """Asked only when some changes are not staged, which should be rare."""

    def __init__(self, staged: int, total: int) -> None:
        intro = Text(f"{staged} of {files(total)} with changes are staged.")
        rows = [Text(f"Yes, stage all {total}")]
        rows.append(Text(f"No, commit the {staged} staged" if staged else "No, cancel"))
        super().__init__("Stage all changes?", rows, "enter choose   esc cancel", intro)
        self._staged = staged

    def on_mount(self) -> None:
        super().on_mount()
        self.query_one(".panel").add_class("commit")  # As tall as its two answers

    def choose(self, index: int) -> None:
        self.dismiss(True if index == 0 else (False if self._staged else None))


class CommitDialog(ModalScreen[str | None]):
    """Suggested messages, or one's own. Answers with the message to commit.

    A model is asked only when the user chooses Suggest messages: it takes a few seconds, shown
    by a spinner and the seconds so far in that same row, so a slow answer never looks like no
    answer.
    Suggestions already made for the same staged content are offered at once.
    """

    BINDINGS: ClassVar[list[BindingType]] = [Binding("escape", "back", show=False)]

    def __init__(
        self,
        staged: Sequence[str],
        total: int,
        suggest: Callable[[], list[str]],
        draft: str,
        suggested: Sequence[str] = (),
    ) -> None:
        super().__init__()
        self._staged = staged
        self._total = total
        self._suggest = suggest
        self._messages: list[str] = list(suggested)
        self._started = 0.0
        self._asking = False
        self.draft = draft  # What was typed as one's own message, kept when cancelled

    def compose(self) -> ComposeResult:
        with Vertical(classes="panel commit"):
            title = f"Commit {len(self._staged)} staged of {files(self._total)} with changes"
            yield Static(Text(title), id="title")
            with VerticalScroll(can_focus=False, classes="intro"):
                yield Static(Text("\n".join(sanitize(p) for p in self._staged), "dim"))
            yield Static(id="status")
            yield VimList()
            yield Input(
                self.draft,
                placeholder="Message (enter commits, esc back)",
                select_on_focus=False,
                classes="find",
            )
            yield Static(hint_line("↑↓ choose   enter select   esc cancel"), classes="hint")

    def on_mount(self) -> None:
        self.query_one(Input).display = False
        self.query_one("#status", Static).display = False
        self._fill()
        self._spinner = self.set_interval(spinner.FRAME_SECONDS, self._tick, pause=True)
        self.query_one(VimList).focus()

    def _fill(self) -> None:
        """The suggestions, a gap, and one's own; or, before any, the offer to suggest."""
        listing = self.query_one(VimList)
        listing.clear_options()
        if self._messages:
            listing.add_options(
                Option(Text(sanitize(m)), id=f"m{i}") for i, m in enumerate(self._messages)
            )
            listing.add_option(None)  # Not the same kind of choice
        else:
            listing.add_option(Option("Suggest messages", id=SUGGEST))
        listing.add_option(Option("Write my own", id=OWN))
        listing.highlighted = 0

    def _tick(self) -> None:
        """The chosen row turns into the spinner: the choice and its answer in one place. No colour
        of its own: the row is highlighted, and a colour over the highlight is cyan on white."""
        seconds = time.monotonic() - self._started
        row = spinner.row("Suggesting messages…", seconds)
        self.query_one(VimList).replace_option_prompt(SUGGEST, row)

    def _start_asking(self) -> None:
        if self._asking:
            return
        self._asking = True
        self._started = time.monotonic()
        self.query_one("#status", Static).display = False  # An earlier failure no longer holds
        self._tick()
        self._spinner.resume()
        self._ask()

    @work(thread=True, exclusive=True, group="suggest")
    def _ask(self) -> None:
        try:
            found, problem = self._suggest(), ""
        except SuggestError as error:
            found, problem = [], str(error)
        if self.is_attached:
            self.app.call_from_thread(self._show, found, problem)  # pyright: ignore[reportUnknownMemberType]

    def _show(self, found: list[str], problem: str) -> None:
        self._asking = False
        self._spinner.pause()
        status = self.query_one("#status", Static)
        status.update(Text(f"No suggestions: {problem}", "yellow"))
        status.display = not found
        self._messages = found
        self._fill()  # The suggestions, or the offer again, to try once more

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        chosen = event.option.id or ""
        if chosen == SUGGEST:
            self._start_asking()
        elif chosen == OWN:
            entry = self.query_one(Input)
            entry.display = True
            entry.cursor_position = len(entry.value)
            entry.focus()
        elif chosen.startswith("m"):
            self.dismiss(self._messages[int(chosen[1:])])

    def on_input_changed(self, event: Input.Changed) -> None:
        self.draft = event.value

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        if event.value.strip():
            self.draft = ""
            self.dismiss(event.value.strip())

    def action_back(self) -> None:
        entry = self.query_one(Input)
        if entry.display:
            entry.display = False
            self.query_one(VimList).focus()
        else:
            self.dismiss(None)


def push_title(push: Push) -> str:
    count = len(push.commits)
    return f"Push {count} commit{'s' * (count != 1)}"


def push_text(push: Push) -> Text:
    """Where to, and the commits: asked about, then shown while they are pushed."""
    new = " (new branch)" if push.is_new_branch else ""
    text = Text()
    text.append(f"{sanitize(push.remote)} → {sanitize(push.branch)}{new}\n", "cyan")
    for line in push.commits:
        text.append(f"  {sanitize(line)}\n")
    text.rstrip()  # The gap below comes from the layout, not a last newline
    return text


class ConfirmPush(ListOverlay[Push]):
    def __init__(self, push: Push) -> None:
        self._push = push
        super().__init__(
            f"{push_title(push)}?",
            [Text("Push"), Text("Cancel")],  # Push first: P already meant it
            "enter choose   q back",
            push_text(push),
        )

    def on_mount(self) -> None:
        super().on_mount()
        self.query_one(".panel").add_class("commit")  # As tall as its commits and two answers

    def choose(self, index: int) -> None:
        self.dismiss(self._push if index == 0 else None)


def pull_title(pull: Pull) -> str:
    count = len(pull.commits)
    return f"Pull {count} commit{'s' * (count != 1)}"


def pull_text(pull: Pull) -> Text:
    """From where, and the commits: asked about, then shown while they are pulled."""
    text = Text()
    where = f"{sanitize(pull.remote)}/{sanitize(pull.upstream)} → {sanitize(pull.branch)}\n"
    text.append(where, "cyan")
    for line in pull.commits:
        text.append(f"  {sanitize(line)}\n")
    text.append("Fast-forward only: nothing is merged or rebased.", "dim")
    return text


class ConfirmPull(ListOverlay[Pull]):
    def __init__(self, pull: Pull) -> None:
        self._pull = pull
        super().__init__(
            f"{pull_title(pull)}?",
            [Text("Pull"), Text("Cancel")],  # Pull first, as with push
            "enter choose   q back",
            pull_text(pull),
        )

    def on_mount(self) -> None:
        super().on_mount()
        self.query_one(".panel").add_class("commit")  # As tall as its commits and two answers

    def choose(self, index: int) -> None:
        self.dismiss(self._pull if index == 0 else None)
