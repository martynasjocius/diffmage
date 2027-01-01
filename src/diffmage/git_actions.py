"""Commit, push, pull and fetch: Git run beside the reader, in a thread, with a dialog that waits
for it (fetch on the timer opens none). A base class of `DiffmageApp`, which owns the state and
the screen; what this needs from it is declared at the top, so the type checker sees each use.
"""

from __future__ import annotations

from rich.text import Text
from textual import work
from textual.app import App

from diffmage import commit, messages
from diffmage.code_view import CodeView
from diffmage.commit_overlays import (
    CommitDialog,
    ConfirmPull,
    ConfirmPush,
    StageAll,
    pull_text,
    pull_title,
    push_text,
    push_title,
)
from diffmage.git import GitError
from diffmage.model import Line, LineKind, SourceFile
from diffmage.overlays import TextOverlay, Working
from diffmage.text import sanitize
from diffmage.workspace import LocalWorkspace, Snapshot, Workspace

FETCH_INTRO = "Remote-tracking branches only: your files and branches stay as they are."


class GitActions(App[None]):
    """The app's Git actions. `DiffmageApp.__init__` sets up the state; the methods declared
    here, before the actions, are the app's own, which it overrides."""

    # State of Git's work
    run_git: commit.Runner | None  # Tests set it; else Git runs in the repository
    _git_busy: bool  # Committing, pushing or pulling: the timer's fetch waits
    _fetching: bool
    _fetch_failed: bool
    _working: Working | None
    _commit_draft: str
    _suggest_command: list[str]
    _decrypt: str
    _suggested: dict[str, list[str]]
    # The app's
    _workspace: Workspace
    _local: LocalWorkspace | None
    _snapshot: Snapshot
    _reader: CodeView
    _newer: SourceFile | None

    def _say(self, text: str, is_error: bool = False) -> None:
        raise NotImplementedError

    def _apply(self, snapshot: Snapshot, current: SourceFile | None) -> None:
        raise NotImplementedError

    def _poll(self) -> object:  # A worker: it looks for changes in a thread
        raise NotImplementedError

    def _focus_pane(self, panel: bool) -> None:
        raise NotImplementedError

    # Commit and push

    def action_commit(self) -> None:
        """Offer to stage everything if some changes are not staged, then choose a message."""
        workspace = self._local
        if workspace is None:
            self._say("Only local changes can be committed")
            return
        if workspace is not self._workspace:
            self._say("Commit from uncommitted changes: B")
            return
        snapshot = self._snapshot
        total = len({*snapshot.changed, *snapshot.staged, *snapshot.unstaged})
        if not total:
            self._say("Nothing to commit. P pushes.")
            return
        if not snapshot.unstaged:
            self._choose_message(workspace)
            return

        def answered(stage_all: bool | None) -> None:
            if stage_all is None:
                return
            if stage_all:
                try:
                    commit.stage(workspace.repo, list(snapshot.unstaged))
                except GitError as error:
                    self._say(str(error), is_error=True)
                    return
                self._apply(workspace.scan(), self._current_file())
            self._choose_message(workspace)

        self.push_screen(StageAll(len(snapshot.staged), total), answered)

    def _choose_message(self, workspace: LocalWorkspace) -> None:
        snapshot = self._snapshot
        if not snapshot.staged:
            self._say("Nothing staged")
            return
        paths = {*snapshot.changed, *snapshot.staged, *snapshot.unstaged}
        total = len(paths)
        staged = [snapshot.changed[p] for p in snapshot.staged if p in snapshot.changed]
        try:
            closed = messages.closed(workspace.repo, sorted(paths), self._decrypt)
            # What the writing session recorded
            reasons = messages.intent(snapshot.summary, staged, closed)
            key = messages.key(messages.staged_diff(workspace.repo, self._decrypt) + reasons)
        except GitError as error:
            self._say(str(error), is_error=True)
            return

        # In a thread, only when asked. Kept while the staged content and its reasons stay the same.
        def suggest() -> list[str]:
            found = messages.suggest(workspace.repo, self._suggest_command, reasons, self._decrypt)
            self._suggested = {key: found}
            return found

        cached = self._suggested.get(key, [])
        dialog = CommitDialog(list(snapshot.staged), total, suggest, self._commit_draft, cached)

        def chosen(message: str | None) -> None:
            self._commit_draft = dialog.draft
            if message:
                self._commit(workspace, message)

        self.push_screen(dialog, chosen)

    def _git(self, workspace: LocalWorkspace) -> commit.Runner:
        return self.run_git or commit.runner(workspace.repo.root)

    def _start_working(self, title: str, doing: str, intro: Text | None = None) -> None:
        """A dialog that waits for Git, in place of a notification that it started."""
        self._working = Working(title, doing, intro)
        self.push_screen(self._working)

    def _end_working(self) -> None:
        working, self._working = self._working, None
        if working is not None and self.screen is working:
            self.pop_screen()

    def _commit(self, workspace: LocalWorkspace, message: str) -> None:
        subject = message.strip().splitlines()[0] if message.strip() else ""
        self._start_working("Commit", "Committing…", Text(sanitize(subject)))
        self._git_busy = True
        self._commit_in_background(workspace, message, self._snapshot.changed)

    @work(thread=True, exclusive=True, group="git")
    def _commit_in_background(
        self, workspace: LocalWorkspace, message: str, changed: dict[str, SourceFile]
    ) -> None:
        """Beside the reader, so the screen stays as it is while Git and its hooks run."""
        try:
            done = commit.commit(workspace, message, self._git(workspace), changed)
        except (commit.CommitError, GitError, OSError) as error:
            if self.is_running:
                self.call_from_thread(self._not_committed, str(error))
            return
        if self.is_running:
            self.call_from_thread(self._committed, workspace, done)

    def _not_committed(self, problem: str) -> None:
        self._git_busy = False
        self._end_working()
        reason, _, said = problem.partition("\n\n")
        self._say(reason, is_error=True)
        if said:  # What a refusing hook printed
            self._show_output("Not committed", said)

    def _committed(self, workspace: LocalWorkspace, done: commit.Committed) -> None:
        self._git_busy = False
        self._end_working()
        self._say(f"Committed {done.sha[:7]}. P pushes.")
        if done.differs:
            text = Text("The commit differs from what was staged, probably by a hook:\n", "red")
            for path in done.differs:
                text.append(f"  {sanitize(path)}\n", "red")
            text.append("Check it with: ", "red").append(f"diffmage show {done.sha[:8]}\n")
            self.push_screen(TextOverlay("Committed", text))
        self._apply(workspace.scan(), self._current_file())
        if done.output:  # What hooks printed
            self._show_output(f"Committed {done.sha[:7]}", done.output)

    def _current_file(self) -> SourceFile | None:
        path = self._reader.file.path
        return self._workspace.file(path) if path else None

    def _show_output(self, title: str, text: str) -> None:
        """What Git printed, in the code pane, until a file is opened there."""
        rows = text.splitlines() or ["(Git printed nothing)"]
        lines = tuple(Line(LineKind.CONTEXT, None, i, row) for i, row in enumerate(rows, 1))
        self._newer = None
        self._reader.open(SourceFile("", title, lines))
        self._focus_pane(panel=False)  # When narrow, only the pane with the keys is shown

    def action_push(self) -> None:
        workspace = self._local
        if workspace is None:
            self._say("Nothing to push here")
            return
        try:
            push = commit.outgoing(workspace.repo)
        except (commit.CommitError, GitError) as error:
            self._say(str(error))
            return
        if not push.commits:
            self._say("Nothing to push")
            return

        def chosen(choice: commit.Push | None) -> None:
            if choice is not None:
                self._start_working(push_title(choice), "Pushing…", push_text(choice))
                self._git_busy = True
                self._push_in_background(workspace, choice)

        self.push_screen(ConfirmPush(push), chosen)

    @work(thread=True, exclusive=True, group="git")
    def _push_in_background(self, workspace: LocalWorkspace, push: commit.Push) -> None:
        ran = self._git(workspace)(push.command)
        if self.is_running:  # Not after ctrl+q, the one key that works while Git does
            self.call_from_thread(self._pushed, ran)

    def _pushed(self, ran: commit.Ran) -> None:
        self._git_busy = False
        self._end_working()
        if ran.status == 0:  # The code pane's title says so
            self._show_output("Pushed", ran.output)
        else:
            self._say("Not pushed. Nothing was forced.", is_error=True)
            self._show_output("Not pushed", ran.output)
        self._poll()  # The ↑ count goes at once

    def action_pull(self) -> None:
        workspace = self._local
        if workspace is None:
            self._say("Nothing to pull here")
            return
        try:
            pull = commit.incoming(workspace.repo)
        except (commit.CommitError, GitError) as error:
            self._say(str(error))
            return
        if not pull.commits:
            self._say("Nothing to pull. f fetches.")
            return

        def chosen(choice: commit.Pull | None) -> None:
            if choice is not None:
                self._start_working(pull_title(choice), "Pulling…", pull_text(choice))
                self._git_busy = True
                self._pull_in_background(workspace, choice)

        self.push_screen(ConfirmPull(pull), chosen)

    @work(thread=True, exclusive=True, group="git")
    def _pull_in_background(self, workspace: LocalWorkspace, pull: commit.Pull) -> None:
        ran = self._git(workspace)(pull.command)
        if self.is_running:
            self.call_from_thread(self._pulled, ran)

    def _pulled(self, ran: commit.Ran) -> None:
        self._git_busy = False
        self._end_working()
        if ran.status == 0:  # The code pane's title says so
            self._show_output("Pulled", ran.output)
        else:
            self._say("Not pulled. Nothing was merged or rebased.", is_error=True)
            self._show_output("Not pulled", ran.output)
        self._poll()  # The new code and the ↓ count at once

    # Fetch: remote-tracking branches only, so ↓ in the top line is current

    def action_fetch(self) -> None:
        workspace = self._local
        if workspace is None:
            self._say("Nothing to fetch here")
            return
        if self._fetching:
            self._say("Already fetching")
            return
        self._start_working("Fetch", "Fetching…", Text(FETCH_INTRO, "dim"))
        self._fetching = True
        self._fetch_in_background(workspace, quiet=False)

    def _auto_fetch(self) -> None:
        """On the timer: only with an upstream to count ↓ against, never during other Git work."""
        workspace = self._local
        tracking = self._snapshot.tracking
        if workspace is None or self._fetching or self._git_busy:
            return
        if tracking is None or tracking.ahead is None:
            return
        self._fetching = True
        self._fetch_in_background(workspace, quiet=True)

    @work(thread=True, group="fetch")
    def _fetch_in_background(self, workspace: LocalWorkspace, quiet: bool) -> None:
        ran = self._git(workspace)(commit.FETCH)
        if self.is_running:
            self.call_from_thread(self._fetched, ran, quiet)

    def _fetched(self, ran: commit.Ran, quiet: bool) -> None:
        self._fetching = False
        if not quiet:  # The timer's own fetch opened nothing
            self._end_working()
        if ran.status == 0:
            self._fetch_failed = False
            if not quiet:
                self._say("Fetched")
            self._poll()
            return
        if not quiet or not self._fetch_failed:  # The timer says it once, not every 20 s
            lines = ran.output.strip().splitlines()
            self._say(f"Not fetched: {lines[-1] if lines else 'git fetch failed'}", is_error=True)
        self._fetch_failed = True
