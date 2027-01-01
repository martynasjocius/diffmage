"""The application: files beside one reader, a status line, a prompt, and overlays."""

from __future__ import annotations

import os
import shlex
import sqlite3
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import ClassVar

from rich.text import Text
from textual import work
from textual.app import ComposeResult, SuspendNotSupported
from textual.binding import Binding, BindingType
from textual.containers import Horizontal
from textual.events import DescendantFocus, Key, Resize
from textual.widgets import Input, Static

from diffmage import commit
from diffmage.code_view import CodeView, first_change
from diffmage.config import Config
from diffmage.file_panel import FilePanel
from diffmage.git import GitError
from diffmage.git_actions import GitActions
from diffmage.header import (
    MAX_BRANCH,
    STARS,
    TABS_END,
    credits_text,
    header_end,
    help_keys,
    tabs_label,
    tracking_label,
)
from diffmage.keys import hint_text
from diffmage.layout import Fold
from diffmage.map_data import Limits, Reader, views
from diffmage.map_findings import own_reports
from diffmage.map_grid import MapGrid
from diffmage.map_run import ConfirmTests, Place
from diffmage.map_tests import Plan
from diffmage.map_view import MapPane
from diffmage.model import Mark, SourceFile
from diffmage.overlays import (
    HELP,
    CompareOverlay,
    MarkDialog,
    MarksOverlay,
    ScanOverlay,
    TextOverlay,
    Working,
)
from diffmage.text import sanitize
from diffmage.workspace import (
    BranchWorkspace,
    LocalWorkspace,
    RepoWorkspace,
    Snapshot,
    Workspace,
)

POLL_SECONDS = 1.5
# Keys and what they do, drawn with the key bright and its action quiet
HINT = (("←/→", "block"), ("space", "reviewed"), ("m", "mark"), ("x", "fold"), ("esc", "files"))
PANEL_HINT = (
    ("enter", "read"),
    ("space", "stage"),
    ("a", "stage all"),
    ("c", "commit"),
)
BRANCH_HINT = (("enter", "read"), ("space", "reviewed"))  # Nothing to stage or commit
COMPARE_HINT = ("B", "compare")  # In the footer when it fits
# What works on the Map; every other key belongs to Review and does nothing there
MAP_ACTIONS = frozenset(
    {"quit", "unwind", "search", "refresh", "cycle", "help", "fetch", "show_review", "show_map"}
    | {"switch_pane"}
)
NO_CHANGES = SourceFile("", "No changes · B compares", ())  # b shows all files
WIDE = 90  # Narrower than this, the files and the code take turns on the whole screen.


class Prompt(Input):
    """The search field. While it is open, every letter is just a letter.

    Enter and esc are handled at once, not through a binding or message. Those take
    another round of the event loop, in which a fast next key would join the text.
    """

    def __init__(self, on_submit: Callable[[str], None], on_cancel: Callable[[str], None]) -> None:
        super().__init__(select_on_focus=False)  # A kept draft is continued, not typed over
        self._on_submit = on_submit
        self._on_cancel = on_cancel

    def on_key(self, event: Key) -> None:
        if not self.has_class("open"):
            event.prevent_default()
        elif event.key == "enter":
            self._on_submit(self.value.strip())
        elif event.key == "escape":
            self._on_cancel(self.value)
        else:
            return
        event.stop()


def count_progress(workspace: Workspace, snapshot: Snapshot) -> dict[str, tuple[int, int]]:
    """Reviewed and total units of every changed file."""
    progress: dict[str, tuple[int, int]] = {}
    for path, file in snapshot.changed.items():
        done = workspace.reviewed(file)
        units = file.stops()  # Explained but unchanged code needs no review
        finished = sum(file.is_reviewed(unit, done) for unit in units)
        progress[path] = (finished, len(units))
    return progress


def listed(snapshot: Snapshot) -> bool:
    """Whether the files pane lists any changed file."""
    return bool(snapshot.changed or snapshot.staged or snapshot.unstaged)


def files_text(count: int) -> str:
    return f"{count} file{'s' * (count != 1)}"


class DiffmageApp(GitActions):
    TITLE = "diffmage"
    ENABLE_COMMAND_PALETTE = False
    CSS = """
    #header { height: 1; padding: 0 1; margin-bottom: 1; }  /* A gap above the panes */
    #footer { height: 1; padding: 0 1; }
    #main { height: 1fr; margin-bottom: 1; }  /* A gap under the panes, above prompt and footer */
    .pane {
        border: round ansi_bright_black; border-title-color: ansi_default;
        border-subtitle-color: ansi_bright_black;
    }
    .pane.active { border: round ansi_bright_yellow; border-title-style: bold; }
    Prompt { height: 1; border: none; padding: 0 1; display: none; }
    Prompt.open { display: block; }
    .find { height: 1; border: none; padding: 0; }
    ModalScreen { align: center middle; }
    .panel {
        width: 90%; max-width: 90; height: 85%;
        border: round ansi_bright_black; padding: 0 1; background: ansi_default;
    }
    .panel OptionList, .panel Tree, .panel VerticalScroll {
        height: 1fr; border: none; background: ansi_default; padding: 0;
        scrollbar-size-vertical: 1; scrollbar-background: ansi_default;
        overflow-x: hidden;
    }
    .panel Rule { margin: 1 0; color: ansi_bright_black; }  /* Across the whole width */
    .panel .before { margin-top: 1; }  /* As much room above as the rule has below */
    .panel .intro { height: auto; max-height: 40%; margin-bottom: 1; }
    .panel.commit { height: auto; max-height: 85%; }
    .panel.commit OptionList { height: auto; }
    .panel.commit .intro { max-height: 25vh; }  /* Of the screen: % of an auto height grows it */
    .panel.commit.tests .intro { max-height: 60vh; }  /* The tools and the command, whole */
    .panel.mark { height: 14; max-height: 85%; }
    .panel.mark TextArea { height: 1fr; border: none; padding: 0; background: ansi_default; }
    .panel Tree > .tree--guides { color: ansi_bright_black; }
    .panel OptionList > .option-list--separator { color: ansi_bright_black; }
    #title { text-style: bold; margin-bottom: 1; }
    .hint { color: ansi_bright_black; margin-top: 1; }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("q", "quit", show=False, id="quit"),
        Binding("escape", "unwind", show=False, id="back"),
        Binding("K", "learn", show=False, id="learn"),
        Binding("m", "mark", show=False, id="mark"),
        Binding("M", "marks", show=False, id="marks"),
        Binding("y", "copy", show=False, id="copy"),
        Binding("slash", "search", show=False, id="search"),
        Binding("b", "files", show=False, id="files"),
        Binding("tab", "switch_pane", show=False, id="panel", priority=True),
        Binding("s", "scan", show=False, id="scan"),
        Binding("question_mark", "help", show=False, id="help"),
        Binding("e", "edit", show=False, id="edit"),
        Binding("r", "refresh", show=False, id="refresh"),
        Binding("c", "commit", show=False, id="commit"),
        Binding("P", "push", show=False, id="push"),
        Binding("p", "pull", show=False, id="pull"),
        Binding("f", "fetch", show=False, id="fetch"),
        Binding("B", "compare", show=False, id="compare"),
        Binding("left_square_bracket", "cycle(-1)", show=False, id="compare_previous"),
        Binding("right_square_bracket", "cycle(1)", show=False, id="compare_next"),
        Binding("1", "show_review", show=False, id="review"),
        Binding("2", "show_map", show=False, id="map"),
    ]

    def __init__(
        self, workspace: Workspace, settings: Config | None = None, browse: bool = False
    ) -> None:
        super().__init__()
        settings = settings or Config()
        self.theme = "ansi-dark"  # Draw with the terminal's own colours.
        self.set_keymap(settings.keys)
        self._workspace = workspace
        self._browse = browse
        self._note_color = settings.view.color
        self._default_fold = Fold(settings.view.comments)
        self._drafts: dict[tuple[str, int, int], str] = {}
        self._commit_draft = ""  # One's own message, kept when the dialog was cancelled
        self._suggest_command = shlex.split(settings.commit.suggest)
        self._decrypt = settings.commit.decrypt
        self._suggested: dict[str, list[str]] = {}  # By staged content
        self.run_git: commit.Runner | None = None  # Tests set it; else Git runs in the repository
        self._fetch_every = settings.commit.fetch_every
        self._fetching = False
        self._fetch_failed = False  # Said once; the timer's fetch then fails quietly till it works
        self._git_busy = False  # Committing, pushing or pulling: the timer's fetch waits
        self._working: Working | None = None  # The dialog waiting for Git, while it works
        self._newer: SourceFile | None = None
        self._before_prompt = False
        self._on_prompt: Callable[[str], None] = self._search  # What enter in the prompt does
        self._base = settings.review.base  # What a branch is compared with; empty: found
        self._local = workspace if isinstance(workspace, LocalWorkspace) else None
        if isinstance(workspace, BranchWorkspace):
            self._local = LocalWorkspace(workspace.repo, workspace.store)
        # Uncommitted stays open even when empty: new changes show there as they come.
        self._snapshot = workspace.scan()
        self._progress: dict[str, tuple[int, int]] = {}
        file, line = self._first_file()
        self._reader = CodeView(file, workspace, settings.view, line)
        self._reader.add_class("pane")
        self._panel = FilePanel(self._snapshot, file.path, browse)  # Changed files, even if none
        self._panel.add_class("pane")
        self._panel.has_tabs = self._local is not None
        self._in_panel = True  # Starts on the files, to choose what to read.
        # Held directly: a query only searches the top screen, which may be an overlay.
        self._header = Static(id="header")
        self._prompt = Prompt(self._submit_prompt, self._cancel_prompt)
        limits = Limits(settings.map.function_lines, settings.map.file_lines, settings.map.coverage)
        self._map = MapPane(views(limits), workspace.name)
        self._map.display = False
        self._on_map = False  # Which tab: Review or Map

    def _first_file(self) -> tuple[SourceFile, int]:
        """Where the reader was last time if that file is still changed, else the first change.

        An unchanged file is not a place worth returning to, unless browsing. With nothing changed
        the pane says so, rather than opening the last file read, which looked like a random one.
        """
        changed = self._snapshot.changed
        place = self._workspace.place()
        if place is not None and place[0] in self._snapshot.paths:
            path, line = place
            if self._browse or path in changed:
                return changed.get(path) or self._workspace.file(path), line
        for file in changed.values():
            return file, first_change(file)
        if not self._snapshot.paths:
            return SourceFile("", "This repository has no files", ()), 0
        if self._browse:
            return self._workspace.file(self._snapshot.paths[0]), 0
        return NO_CHANGES, 0

    def compose(self) -> ComposeResult:
        yield self._header
        with Horizontal(id="main"):
            yield self._panel
            yield self._reader
        yield self._map
        yield self._prompt
        yield Static(id="footer")

    def on_mount(self) -> None:
        self._count_progress()
        self._panel.update(self._snapshot, self._progress_labels(), self._finished())
        self._focus_pane(panel=True)
        self.set_interval(POLL_SECONDS, self._poll)
        if self._fetch_every:
            self._auto_fetch()  # At once, so ↓ is current from the start
            self.set_interval(self._fetch_every, self._auto_fetch)

    # Panes

    def _focus_pane(self, panel: bool) -> None:
        if self._on_map:
            self._map.focus_current()
            self._arrange()
            return
        (self._panel.file_tree if panel else self._reader).focus()
        self._in_panel = panel  # Also set by the focus event, but the layout needs it now.
        self._arrange()

    def on_descendant_focus(self, event: DescendantFocus) -> None:
        if self._panel in event.widget.ancestors_with_self:
            self._in_panel = True
        elif event.widget is self._reader:
            self._in_panel = False
        elif event.widget is self._map.sidebar:
            self._map.in_sidebar = True
        elif event.widget is self._map.grid:
            self._map.in_sidebar = False
        self._arrange()

    def on_resize(self, _event: Resize) -> None:
        # Not the event's size: it may come from a widget. The app's own catches up by then.
        self.call_after_refresh(self._arrange)

    def _arrange(self) -> None:
        """Side by side when wide; otherwise only the pane in use, on the whole screen."""
        narrow = self.size.width < WIDE
        self.query_one("#main").display = not self._on_map
        self._map.display = self._on_map
        if self._on_map:
            self._map.lay_out_panes(narrow)
            self._show_map_hints()
            self._show_status()
            return
        self._panel.set_class(narrow, "alone")
        self._panel.set_class(self._in_panel, "active")  # A lit border: this pane has the keys
        self._reader.set_class(not self._in_panel, "active")
        self._panel.display = not narrow or self._in_panel
        self._reader.display = not narrow or not self._in_panel
        scope = ("b", "changed" if self._panel.all_files else "all")  # What b switches to
        panel_hints = PANEL_HINT if self._snapshot.has_index else BRANCH_HINT
        hints = (*panel_hints, scope) if self._in_panel else HINT
        full = (*hints, COMPARE_HINT, ("?", "help"))  # 2 is on the Map's tab
        fits = hint_text(full).cell_len <= self.size.width - 2
        footer = hint_text(full if fits and self._local else (*hints, ("?", "help")))
        self.query_one("#footer", Static).update(footer)
        self._show_status()

    # Tabs: Review and Map

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        """On the Map, Review's keys do nothing: they would act on code that is not shown.
        While Git works, nothing does but quitting (ctrl+q): Working says to wait."""
        if isinstance(self.screen, Working):
            return action == "quit"
        return not self._on_map or action in MAP_ACTIONS

    def action_show_map(self) -> None:
        if self._on_map or len(self.screen_stack) > 1:
            return
        if not self._map.is_loaded:
            self._load_map()
        self._on_map = True
        self._focus_pane(panel=False)

    def action_show_review(self) -> None:
        if not self._on_map:
            return
        self._on_map = False
        self._focus_pane(panel=self._in_panel)

    def _load_map(self) -> None:
        """The working tree when there is one, else what is compared, such as a pull request."""
        try:
            paths, read = self._map_source()
        except GitError as error:
            self._say(str(error), is_error=True)
            return
        local = self._local
        # Reports diffmage's own runs write are kept with its data for the repository
        place = None if local is None else Place(local.repo.root, own_reports(local.store.folder))
        self._map.load(paths, read, self._snapshot.token, place)

    def _map_source(self) -> tuple[list[str], Reader]:
        if self._local is not None:
            return self._local.repo.files(), self._local.repo.read
        workspace = self._workspace

        def read(path: str) -> list[str]:
            return [line.text for line in workspace.file(path).lines if line.new_number is not None]

        return list(self._snapshot.paths), read

    def on_map_grid_open_requested(self, event: MapGrid.OpenRequested) -> None:
        """Read a unit in Review, among all files, at its first line."""
        self._on_map = False
        if self._local is not None and self._workspace is not self._local:
            self._switch(self._local)  # The Map is of the working tree, so its lines are too
        if not self._panel.all_files:
            self._panel.toggle_scope()
        try:
            file = self._snapshot.changed.get(event.path) or self._workspace.file(event.path)
        except GitError as error:
            self._say(str(error), is_error=True)
            return
        lines = file.lines
        index = next((i for i, x in enumerate(lines) if x.new_number == event.line), 0)
        self._focus_pane(panel=False)
        # After the code is laid out again: hidden, it has no height to scroll the line into view.
        self.call_after_refresh(self._open_path, event.path, index)

    def _show_map_hints(self) -> None:
        """The map's keys; on a narrow screen the last give way, never t or help."""
        hints = [*self._map.hints()]
        while len(hints) > 2 and hint_text((*hints, ("?", "help"))).cell_len > self.size.width - 2:
            hints.pop()
        self.query_one("#footer", Static).update(hint_text((*hints, ("?", "help"))))

    def on_map_pane_ticked(self) -> None:
        self._show_status()  # The spinner on the Map tab

    def on_map_pane_rescan_wanted(self) -> None:
        self._load_map()

    def on_map_pane_tests_wanted(self, event: MapPane.TestsWanted) -> None:
        """The exact command, and the tools it needs, before anything runs."""
        local, plan = self._local, event.plan
        if plan is None or local is None:
            self._say(f"Coverage: {event.why}")
            return

        def chosen(choice: Plan | None) -> None:
            if choice is not None:
                self._map.run_tests(choice)

        self.push_screen(ConfirmTests(plan, local.repo.root), chosen)

    def action_switch_pane(self) -> None:
        if isinstance(self.screen, MarkDialog):
            self.screen.cycle_tag()
        elif len(self.screen_stack) == 1 and self._on_map:
            self._map.in_sidebar = not self._map.in_sidebar
            self._focus_pane(panel=False)
        elif len(self.screen_stack) == 1:  # Not under an overlay
            self._focus_pane(panel=not self._in_panel)

    def action_files(self) -> None:
        self._panel.toggle_scope()
        self._follow_the_list()  # Back on changed files, a file no longer listed is not left open
        self._focus_pane(panel=True)  # Changing the list means choosing from it next.

    def on_file_panel_highlighted(self, event: FilePanel.Highlighted) -> None:
        if event.path != self._reader.file.path:
            self._open_path(event.path, follow=False)

    def on_file_panel_chosen(self, event: FilePanel.Chosen) -> None:
        if event.path != self._reader.file.path:
            self._open_path(event.path, follow=False)
        self._focus_pane(panel=False)

    def on_file_panel_stage_requested(self, event: FilePanel.StageRequested) -> None:
        workspace = self._workspace
        if not isinstance(workspace, LocalWorkspace):
            self._say("Only local changes can be staged")
            return
        try:
            (commit.stage if event.stage else commit.unstage)(workspace.repo, event.paths)
        except GitError as error:
            self._say(str(error), is_error=True)
            return
        self._poll()  # Show it now, not at the next tick.

    def on_file_panel_review_requested(self, event: FilePanel.ReviewRequested) -> None:
        """Whole files reviewed, or, when all of them already are, not reviewed."""
        files = [self._snapshot.changed[p] for p in event.paths if p in self._snapshot.changed]
        units = {f.path: frozenset(i for a, b in f.stops() for i in range(a, b + 1)) for f in files}
        done = {f.path: self._workspace.reviewed(f) for f in files}
        undo = all(f.is_reviewed(unit, done[f.path]) for f in files for unit in f.stops())
        for file in files:
            now, whole = done[file.path], units[file.path]
            self._workspace.set_reviewed(file, now - whole if undo else now | whole)
        if self._reader.file.path in units:
            self._reader.load_notes()
            self._reader.relayout()
        self._count_progress()
        self._panel.update(self._snapshot, self._progress_labels(), self._finished())
        self._show_status()

    def on_file_panel_mark_requested(self, event: FilePanel.MarkRequested) -> None:
        if event.path != self._reader.file.path:
            self._open_path(event.path, follow=False)
        self._open_mark("Mark the whole file and leave a comment", whole=True)

    def on_unmount(self) -> None:
        if self._reader.file.path:
            self._workspace.set_place(self._reader.file.path, self._reader.line)

    # Live updates

    @work(thread=True, exclusive=True, group="poll")
    def _poll(self) -> None:
        """Look for changes without blocking the reader."""
        try:
            if self._workspace.token() == self._snapshot.token:
                return
            snapshot = self._workspace.scan()
            path = self._reader.file.path
            current = snapshot.changed.get(path)
            if current is None and path:
                current = self._workspace.file(path)
        except (GitError, sqlite3.Error, OSError) as error:
            # Often transient, such as a rebase in progress. The next poll tries again.
            self.log.warning(f"Cannot refresh: {error}")
            return
        if self.is_running:
            self.call_from_thread(self._apply, snapshot, current)

    def _apply(self, snapshot: Snapshot, current: SourceFile | None) -> None:
        was_empty = not listed(self._snapshot)
        self._snapshot = snapshot
        self._count_progress()
        self._newer = None
        if current is not None and current.path == self._reader.file.path:
            if current.lines == self._reader.file.lines or self._can_follow():
                # Follows the code the cursor is on, which stays on the same screen row.
                self._reader.replace(current)
            else:
                self._newer = current
        self._panel.update(snapshot, self._progress_labels(), self._finished())
        self._follow_the_list(refilled=was_empty and listed(snapshot))
        self._map.note_token(snapshot.token)
        self._show_status()

    def _follow_the_list(self, refilled: bool = False) -> None:
        """The code pane shows a file from the list. When the open file leaves the changed files,
        as after a commit, the pane is emptied rather than left showing a file no longer listed.

        When changes appear in an empty list again (refilled), as after a commit and push, the
        first of them is opened and chosen in the files, which get the keys: the next thing to do
        is to choose what to read. Git's output otherwise stays until a file is opened, as after
        committing only some of the changes.
        """
        path = self._reader.file.path
        snapshot = self._snapshot
        is_listed = path in snapshot.changed or path in snapshot.staged or path in snapshot.unstaged
        if self._panel.all_files or is_listed:
            return
        if path:
            self._reader.open(NO_CHANGES)
        elif refilled or self._reader.file == NO_CHANGES:
            first = self._panel.neighbour("", 1)
            if first is None:
                return
            self._open_path(first, follow=False)
            self._panel.show(first)
            busy = len(self.screen_stack) > 1 or self._prompt.has_class("open")
            if refilled and not busy:  # Not from under a dialog or a search being typed
                self._focus_pane(panel=True)

    def _can_follow(self) -> bool:
        """New code is shown at once, unless it would drop a selection or a comment in progress."""
        busy = self._prompt.has_class("open") or isinstance(self.screen, MarkDialog)
        return not self._reader.is_selecting and not busy

    def _progress_labels(self) -> dict[str, str]:
        return {path: f"{a}/{b}" for path, (a, b) in self._progress.items() if b}

    def _finished(self) -> frozenset[str]:
        return frozenset(path for path, (a, b) in self._progress.items() if b and a == b)

    def _count_progress(self) -> None:
        self._progress = count_progress(self._workspace, self._snapshot)

    def action_refresh(self) -> None:
        if self._on_map:  # The map's action: rescan, run the tests, or stop them
            self._map.act()
            return
        if self._newer is None:
            self.notify("Already up to date", timeout=2)
            return
        newer, self._newer = self._newer, None
        self._reader.replace(newer)

    # Status

    def on_code_view_changed(self) -> None:
        self._show_status()

    def on_code_view_end_reached(self, event: CodeView.EndReached) -> None:
        """Past the last block of a file, go on to the next file; before the first, back.
        Looking for what is not reviewed, files with all of it reviewed are passed by."""
        path: str | None = self._reader.file.path
        while (path := self._panel.neighbour(path, event.direction)) is not None:
            done, total = self._progress.get(path, (0, 0))
            if not event.unreviewed or done < total:
                break
        if path is None:
            ahead = event.direction > 0
            if event.unreviewed:
                self._say("Nothing after this left to review" if ahead else "None before this")
            else:
                self._say("No more changes to review" if ahead else "This is the first")
            return
        self._open_path(path)
        if event.unreviewed:
            self._reader.jump_unreviewed_edge(event.direction)
        elif event.direction < 0 and (units := self._reader.file.stops()):
            self._reader.jump_to(units[-1][0])

    def on_code_view_reviewed(self) -> None:
        self._count_progress()
        self._show_status()

    def _show_status(self) -> None:
        done = sum(finished for finished, _ in self._progress.values())
        total = sum(count for _, count in self._progress.values())
        busy = self._map.spinner() if self._map.tests_running else ""
        header = Text(no_wrap=True, overflow="ellipsis")
        header.append_text(tabs_label(self._on_map, busy)).append(TABS_END, "bright_black")
        header.append(sanitize(self._workspace.name)[:24], "bold")
        comparison = self._snapshot.comparison
        if self._snapshot.tracking is not None:
            header.append_text(tracking_label(self._snapshot.tracking, comparison is not None))
        if comparison is not None:
            header.append(" vs ", "dim").append(sanitize(comparison.base)[:MAX_BRANCH], "cyan")
        if self._snapshot.agents:
            header.append(f"  ● {', '.join(self._snapshot.agents)}", "green")
        else:
            header.append("  ○ no agent", "dim")
        header.append(f"  {done}/{total} reviewed  ⚑ {self._snapshot.mark_count}")
        if self._reader.default_fold is not self._default_fold:  # Only after X changed it
            header.append(f"  [{self._reader.default_fold.value}]", "dim")
        width = self.size.width - 2
        header.truncate(width, overflow="ellipsis")  # The status gives way; the tabs come first
        self._header.update(header.append_text(header_end(header.cell_len, width)))
        # The code's pane is titled with its file, as the files' pane with what it lists.
        path = self._reader.file.path
        changed = list(self._snapshot.changed)
        title = Text(no_wrap=True, overflow="ellipsis")
        if path in changed:
            title.append(f"{changed.index(path) + 1}/{len(changed)} ", "dim")
        title.append(sanitize(path), "cyan")
        if summary := self._reader.file.summary:
            title.append(f" · {sanitize(summary)}" if path else sanitize(summary))
        self._reader.border_title = title
        self._reader.border_subtitle = (
            Text("file changed · r to refresh", "bright_yellow") if self._newer else None
        )

    def _say(self, text: str, is_error: bool = False) -> None:
        severity = "error" if is_error else "information"
        self.notify(text, timeout=8 if is_error else 2, severity=severity, markup=False)

    # Back and prompt

    def action_unwind(self) -> None:
        """Back one level: selection, then search, then from the code to the files. Never quits:
        pressing esc once too often must not lose your place. q quits."""
        if self._on_map:  # Out of a folder, then to the list of maps, as from code to the files
            if not self._map.in_sidebar and not self._map.grid.back():
                self._map.in_sidebar = True
                self._focus_pane(panel=False)
            return
        if self._in_panel:
            return
        if self._reader.is_selecting:
            self._reader.clear_selection()
        elif self._reader.search:
            self._reader.clear_search()
        else:
            self._focus_pane(panel=True)

    def _open_prompt(self, placeholder: str) -> None:
        prompt = self._prompt
        prompt.placeholder = placeholder
        prompt.value = ""
        prompt.add_class("open")
        self._before_prompt = self._in_panel
        prompt.focus()

    def _cancel_prompt(self, value: str) -> None:
        self._hide_prompt()

    def _hide_prompt(self) -> None:
        self._prompt.remove_class("open")
        self._focus_pane(panel=self._before_prompt)

    def _submit_prompt(self, value: str) -> None:
        self._hide_prompt()
        self._on_prompt(value)

    def _search(self, value: str) -> None:
        self._reader.search = value
        self._reader.action_search_next(1)

    def _find_on_map(self, value: str) -> None:
        """Find a file, and go to the squares to see it, as the search goes to the code."""
        self._map.in_sidebar = False
        self._focus_pane(panel=False)
        self._map.grid.find(value)

    def _open_mark(self, title: str, whole: bool = False) -> None:
        """The comment is written in a dialog; cancelled, it is kept for the same lines."""
        file = self._reader.file
        start, end = self._reader.selection
        key = (file.path, 0, -1) if whole else (file.path, start, end)
        dialog = MarkDialog(title, self._drafts.get(key, ""))

        def done(comment: str | None) -> None:
            if comment is None:
                self._drafts[key] = dialog.draft
                return
            self._drafts.pop(key, None)
            self._workspace.add_mark(file, start, end, comment, whole)
            self._reader.clear_selection()
            self._marks_changed(file.path, 1)

        self.push_screen(dialog, done)

    def _marks_changed(self, path: str, difference: int) -> None:
        counts = {**self._snapshot.marks}
        counts[path] = counts.get(path, 0) + difference
        self._snapshot = replace(self._snapshot, marks=counts)
        self._reader.load_notes()
        self._reader.relayout()

    def action_search(self) -> None:
        if self._on_map:
            self._on_prompt = self._find_on_map
            self._open_prompt("Find a file")
            return
        self._on_prompt = self._search
        self._open_prompt("Search")

    def action_mark(self) -> None:
        if not self._reader.file.path or not self._reader.file.lines:
            self._say("Nothing to mark here")
            return
        # A mark starts a discussion about the code around it, not a comment on one line.
        self._open_mark("Mark and leave a comment")

    # What is compared: local changes, or the branch since its base

    def _branch_workspace(self, base: str = "") -> BranchWorkspace | None:
        """The branch against `base`, the configured base, or the remote's default branch."""
        local = self._local
        if local is None:
            return None
        base = base or self._base or local.repo.default_base() or ""
        try:
            return BranchWorkspace(local.repo, local.store, base)
        except (ValueError, GitError):
            return None

    def action_compare(self) -> None:
        local = self._local
        if local is None:
            self._say("Comparing works in a working tree, not in a pull request or commit")
            return
        current = "branch" if isinstance(self._workspace, BranchWorkspace) else "local"
        choices: list[tuple[str, Text]] = []
        try:
            for key, workspace in (("local", local), ("branch", self._branch_workspace())):
                if workspace is None:
                    continue
                snapshot = self._snapshot if key == current else workspace.scan()
                choices.append((key, self._describe(workspace, snapshot)))
        except (GitError, sqlite3.Error, OSError) as error:
            self._say(str(error), is_error=True)
            return
        choices.append(("other", Text("Other base…")))

        def chosen(key: str | None) -> None:
            if key == "local":
                self._switch(local)
            elif key == "branch" and (branch := self._branch_workspace()) is not None:
                self._switch(branch)
            elif key == "other":
                self._on_prompt = self._compare_with
                self._open_prompt("Compare with: a branch, tag or commit")

        self.push_screen(CompareOverlay(choices, current), chosen)

    def action_cycle(self, direction: int) -> None:
        """[ and ]: the other tab atop the files, uncommitted or branch. With two, both switch.
        On the Map: the next or previous view."""
        if self._on_map:
            self._map.cycle(direction)
            return
        local = self._local
        if local is None or len(self.screen_stack) > 1:
            if local is None:
                self._say("Comparing works in a working tree, not in a pull request or commit")
            return
        if isinstance(self._workspace, BranchWorkspace):
            self._switch(local)
        elif (branch := self._branch_workspace()) is not None:
            self._switch(branch)
        else:
            self._say("No main or master to compare with. B: Other base…")

    def _describe(self, workspace: RepoWorkspace, snapshot: Snapshot) -> Text:
        """A choice in B: what it compares, how big it is, and how much of it is reviewed."""
        progress = count_progress(workspace, snapshot)
        done = sum(a for a, _ in progress.values())
        total = sum(b for _, b in progress.values())
        count = len({*snapshot.changed, *snapshot.staged, *snapshot.unstaged})
        files = files_text(count) if count else "nothing to review"
        if (comparison := snapshot.comparison) is not None:
            title = Text("Branch vs ").append(sanitize(comparison.base), "cyan")
            commits = f"{comparison.commits} commit{'s' * (comparison.commits != 1)}"
            details = f"{commits} · {files}"
        else:
            title, details = Text("Uncommitted"), files
        if total:
            details += f" · {done}/{total} reviewed"
        return title.append(f"\n  {details}", "dim")  # Under the title, past CompareOverlay's ●

    def _compare_with(self, base: str) -> None:
        if not base:
            return
        branch = self._branch_workspace(base)
        if branch is None:
            self._say(f"No branch, tag or commit named {base}", is_error=True)
            return
        self._base = base  # Until diffmage exits; [review] base keeps one for good
        self._switch(branch)

    def _switch(self, workspace: Workspace) -> None:
        """Show another comparison, where it was last read or at its first change."""
        if self._reader.file.path:
            self._workspace.set_place(self._reader.file.path, self._reader.line)
        try:
            snapshot = workspace.scan()
        except (GitError, sqlite3.Error, OSError) as error:
            self._say(str(error), is_error=True)
            return
        self._workspace, self._snapshot, self._newer = workspace, snapshot, None
        self._reader.use(workspace)
        file, line = self._first_file()
        self._reader.open(file, line)
        self._count_progress()
        self._panel.show(file.path)
        self._panel.update(snapshot, self._progress_labels(), self._finished())
        self._focus_pane(panel=True)

    # Overlays

    def _open_path(self, path: str, line: int | None = None, follow: bool = True) -> None:
        """Show a file. follow: also move the files' cursor there, as when opened from a list."""
        self._newer = None
        try:
            file = self._snapshot.changed.get(path) or self._workspace.file(path)
        except GitError as error:
            self._say(str(error), is_error=True)
            return
        self._reader.open(file, line)
        if follow:
            self._panel.show(path)
            self._focus_pane(panel=False)

    def action_marks(self) -> None:
        def go(mark: Mark | None) -> None:
            if mark is not None:
                self._open_path(mark.path, mark.start)

        self.push_screen(MarksOverlay(self._workspace.all_marks()), go)

    def action_scan(self) -> None:
        def go(target: tuple[str, int] | None) -> None:
            if target is not None:
                self._open_path(*target)

        current = (self._reader.file.path, self._reader.line)
        self.push_screen(
            ScanOverlay(self._snapshot, self._workspace, current, self._note_color), go
        )

    def on_marks_overlay_copy_requested(self, event: MarksOverlay.CopyRequested) -> None:
        self.copy_to_clipboard(event.text)
        self._say("Marks copied")

    def on_marks_overlay_clear_requested(self, event: MarksOverlay.ClearRequested) -> None:
        self._workspace.delete_mark(event.mark)
        self._marks_changed(event.mark.path, 0 if event.mark.old_code else -1)  # Not counted

    def action_learn(self) -> None:
        block = self._reader.current_block
        learn = "" if block is None else block.explanation.learn
        if learn:
            self.push_screen(TextOverlay("Learn", Text(sanitize(learn))))
        else:
            self._say('Nothing to learn here. Agents write it with detail = "deep".')

    def action_help(self) -> None:
        self.push_screen(TextOverlay("", help_keys(HELP), [credits_text(star) for star in STARS]))

    def action_copy(self) -> None:
        self.copy_to_clipboard(self._reader.selected_text())
        self._reader.clear_selection()
        self._say("Code copied, without explanations")

    # Other programs

    def run_in_terminal(self, command: Sequence[str]) -> int:
        """Give the whole terminal to a program, and wait for it."""
        with self.suspend():
            status = subprocess.run(list(command), cwd=self._workspace.root, check=False).returncode
            if status != 0:
                input("\nPress enter to return to diffmage ")
        return status

    @staticmethod
    def _editor() -> list[str]:
        return shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi")

    def action_edit(self) -> None:
        file = self._reader.file
        if self._workspace.root is None or not file.path or not file.lines:
            self._say("Nothing to edit here")
            return
        near = file.lines[self._reader.line :]
        number = next((x.new_number for x in near if x.new_number is not None), 1)
        path = str(self._workspace.root / file.path)
        try:
            self.run_in_terminal([*self._editor(), f"+{number}", path])
        except (OSError, SuspendNotSupported) as error:
            self._say(f"Cannot open the editor: {error}", is_error=True)
