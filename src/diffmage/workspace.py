"""What the reader shows: code from Git joined with personal data."""

from __future__ import annotations

import hashlib
import os
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from itertools import takewhile
from pathlib import Path

from diffmage.anchors import Anchor, Found, digest, locate
from diffmage.git import NotReadable, Repo, Tracking
from diffmage.model import Block, Line, LineKind, Mark, SourceFile
from diffmage.store import Store, StoredMark


@dataclass(frozen=True, slots=True)
class Comparison:
    """A branch compared with its base: what the top line and the files pane say about it."""

    base: str  # As the user named it, such as origin/main
    commits: int = 0
    uncommitted: int = 0  # Local changes, not part of the comparison


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Everything at one moment. Replaced as a whole, never modified."""

    token: str = ""
    paths: tuple[str, ...] = ()
    changed: Mapping[str, SourceFile] = field(default_factory=dict[str, SourceFile])
    marks: Mapping[str, int] = field(default_factory=dict[str, int])
    agents: tuple[str, ...] = ()
    summary: str = ""
    has_index: bool = False  # Local changes have staged and unstaged; others have neither
    staged: Mapping[str, str] = field(default_factory=dict[str, str])  # Path to status letter
    unstaged: Mapping[str, str] = field(default_factory=dict[str, str])
    tracking: Tracking | None = None  # Local changes and branches only
    comparison: Comparison | None = None  # Branches only

    @property
    def mark_count(self) -> int:
        return sum(self.marks.values())


class Workspace(ABC):
    """The reader's view of one set of code. `scope` names it in personal data."""

    name: str = ""
    scope: str = "local"
    root: Path | None = None  # Set when files can be edited here.

    @property
    def asks_why(self) -> bool:
        """Whether an agent may give a reason here. In a pull request it may not, so a missing
        reason there says nothing."""
        return not self.scope.startswith("pr:")

    @abstractmethod
    def token(self) -> str: ...
    @abstractmethod
    def scan(self) -> Snapshot: ...
    @abstractmethod
    def file(self, path: str) -> SourceFile: ...
    @abstractmethod
    def marks(self, file: SourceFile) -> list[Mark]: ...
    @abstractmethod
    def all_marks(self) -> list[Mark]: ...
    @abstractmethod
    def add_mark(
        self, file: SourceFile, start: int, end: int, comment: str, whole_file: bool = False
    ) -> None: ...
    @abstractmethod
    def delete_mark(self, mark: Mark) -> None: ...
    @abstractmethod
    def reviewed(self, file: SourceFile) -> frozenset[int]: ...
    @abstractmethod
    def set_reviewed(self, file: SourceFile, lines: frozenset[int]) -> None: ...

    def place(self) -> tuple[str, int] | None:
        """Where the reader was last time."""
        return None

    def set_place(self, path: str, line: int) -> None:
        return None


@dataclass(frozen=True, slots=True)
class Side:
    """One version of a file, with where each of its lines is in the display."""

    content: tuple[str, ...]
    display: tuple[int, ...]

    @property
    def digest(self) -> str:
        return digest(self.content)


def side_of(file: SourceFile, side: str) -> Side:
    def text(line: Line) -> str:
        return line.kind.value + line.text if side == "diff" else line.text

    excluded = {"new": LineKind.DELETED, "old": LineKind.ADDED}.get(side)
    kept = [(i, text(line)) for i, line in enumerate(file.lines) if line.kind is not excluded]
    return Side(tuple(t for _, t in kept), tuple(i for i, _ in kept))


def anchor_for(file: SourceFile, start: int, end: int) -> Anchor:
    """Anchor displayed lines to the new version, or to the old one if all are deleted.

    Deleted lines at the start of a range with new lines are what those lines replaced. The new
    version has no place for them, so their text is kept and they are found again just above."""
    lines = file.lines[start : end + 1]
    name = "new" if any(line.kind is not LineKind.DELETED for line in lines) else "old"
    side = side_of(file, name)
    inside = [i for i, shown in enumerate(side.display) if start <= shown <= end]
    anchor = Anchor.make(name, side.content, inside[0], inside[-1])
    if name == "new":
        lead = takewhile(lambda line: line.kind is LineKind.DELETED, lines)
        anchor = replace(anchor, replaced=tuple(line.text for line in lead))
    return anchor


def shown_range(file: SourceFile, side: Side, anchor: Anchor, found: Found) -> tuple[int, int]:
    """Where a found anchor is on screen, with the deleted lines it replaces if they are still
    there, exactly, right above it. After a commit they are gone, and so not shown."""
    start, end = side.display[found.start], side.display[found.end]
    count = len(anchor.replaced)
    above = file.lines[max(0, start - count) : start]
    is_there = all(x.kind is LineKind.DELETED for x in above)
    is_there = is_there and tuple(x.text for x in above) == anchor.replaced
    if count and not found.outdated and is_there:
        start -= count
    return start, end


class RepoWorkspace(Workspace):
    """What local changes, pull requests and commits have in common."""

    def __init__(self, repo: Repo, store: Store) -> None:
        self.repo = repo
        self.store = store

    @property
    def _tree(self) -> Path:
        return self.repo.root

    @abstractmethod
    def _version(self) -> str:
        """Differs whenever the code may differ."""

    @abstractmethod
    def _paths(self) -> list[str]: ...
    @abstractmethod
    def _changed(self) -> dict[str, str]: ...
    @abstractmethod
    def _lines(self, path: str, status: str | None) -> list[Line]: ...

    def _allows(self, explanation: int, outdated: bool) -> bool:
        return True

    def _index(self) -> tuple[dict[str, str], dict[str, str]] | None:
        """Staged and unstaged files, where there is an index."""
        return None

    def _tracking(self) -> Tracking | None:
        """The branch and its distance from upstream, where there is a branch to commit to."""
        return None

    def _comparison(self) -> Comparison | None:
        return None

    def token(self) -> str:
        raw = f"{self.store.revision()}\0{self._version()}"
        return hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()

    def scan(self) -> Snapshot:
        token = self.token()  # First: a change during the scan is then seen next time.
        changed = self._changed()
        files = {path: self._load(path, status) for path, status in changed.items()}
        marks = self._open_marks(files)
        summary = self.store.summary(self.scope, "")
        text = ""
        if summary is not None:
            stale = summary[1] != change_digest(files)
            text = f"(may be outdated) {summary[0]}" if stale else summary[0]
        index = self._index()
        return Snapshot(
            token,
            tuple(sorted({*self._paths(), *changed})),
            files,
            marks,
            self.store.active_agents(self._tree),
            text,
            index is not None,
            *(index or ({}, {})),
            self._tracking(),
            self._comparison(),
        )

    def _open_marks(self, files: Mapping[str, SourceFile]) -> dict[str, int]:
        """Marks per file, counting only those whose code is still there.

        A mark on code that has changed since is kept, but no longer flagged: the code needs
        reading again anyway. It stays in the marks list until the user clears it.
        """
        counts: dict[str, int] = {}
        loaded = dict(files)
        for mark in self.store.marks():
            if mark.path not in loaded:
                loaded[mark.path] = self.file(mark.path)
            if not self._locate(mark, loaded[mark.path]).old_code:
                counts[mark.path] = counts.get(mark.path, 0) + 1
        return counts

    def file(self, path: str) -> SourceFile:
        changed = self._changed()
        if path not in changed and path not in self._paths():
            # Ignored files stay private, whoever asks.
            return SourceFile(path, "Not shown: not a file of this repository", ())
        return self._load(path, changed.get(path))

    def _load(self, path: str, status: str | None) -> SourceFile:
        try:
            lines = self._lines(path, status)
        except (NotReadable, OSError) as error:
            return SourceFile(path, f"Not shown: {error}", ())
        bare = SourceFile(path, "", tuple(lines))
        new = side_of(bare, "new")
        new_digest = new.digest
        blocks: list[Block] = []
        for stored in self.store.explanations(path):
            found = locate(stored.anchor, new.content, new_digest)
            if found is not None and self._allows(stored.id, found.outdated):
                start, end = shown_range(bare, new, stored.anchor, found)
                blocks.append(Block(start, end, stored.explanation, stored.id, found.outdated))
        return SourceFile(path, self._file_summary(path, new_digest), bare.lines, tuple(blocks))

    def _file_summary(self, path: str, content_digest: str) -> str:
        summary = self.store.summary(self.scope, path)
        if summary is None:
            return ""
        return summary[0] if summary[1] == content_digest else f"(may be outdated) {summary[0]}"

    def marks(self, file: SourceFile) -> list[Mark]:
        return [self._locate(m, file) for m in self.store.marks() if m.path == file.path]

    def all_marks(self) -> list[Mark]:
        files: dict[str, SourceFile] = {}
        for mark in (stored := self.store.marks()):
            if mark.path not in files:
                files[mark.path] = self.file(mark.path)
        return [self._locate(mark, files[mark.path]) for mark in stored]

    @staticmethod
    def _locate(mark: StoredMark, file: SourceFile) -> Mark:
        start, end, place, old_code = 0, -1, "whole file", ""
        if mark.anchor is not None:
            side = side_of(file, mark.anchor.side)
            found = locate(mark.anchor, side.content, side.digest)
            if found is None or found.outdated:
                place, old_code = "code changed since", "\n".join(mark.anchor.lines)
            else:
                start, end = shown_range(file, side, mark.anchor, found)
                place = file.place(start, end)
        return Mark(
            mark.path,
            start,
            end,
            place,
            mark.comment,
            mark.id,
            old_code,
            mark.handled,
            mark.anchor is None,
            mark.scope,
        )

    def add_mark(
        self, file: SourceFile, start: int, end: int, comment: str, whole_file: bool = False
    ) -> None:
        anchor = None if whole_file else anchor_for(file, start, end)
        self.store.add_mark(self.scope, file.path, anchor, comment)

    def delete_mark(self, mark: Mark) -> None:
        self.store.delete_mark(mark.id)

    def reviewed(self, file: SourceFile) -> frozenset[int]:
        """Reviewed is stricter than other notes: it matches the diff itself, so a deletion
        inside a reviewed range also makes it unreviewed."""
        side = side_of(file, "diff")
        side_digest = side.digest
        lines: set[int] = set()
        for anchor in self.store.reviewed(self.scope, file.path):
            found = locate(anchor, side.content, side_digest)
            if found is not None and not found.outdated:
                lines.update(range(found.start, found.end + 1))
        return frozenset(lines)

    def set_reviewed(self, file: SourceFile, lines: frozenset[int]) -> None:
        content = side_of(file, "diff").content
        anchors: list[Anchor] = []
        for start in (i for i in sorted(lines) if i - 1 not in lines):
            end = start
            while end + 1 in lines:
                end += 1
            anchors.append(Anchor.make("diff", content, start, end))
        self.store.set_reviewed(self.scope, file.path, anchors)

    def place(self) -> tuple[str, int] | None:
        return self.store.place(f"{self.scope} {self.repo.root}")

    def set_place(self, path: str, line: int) -> None:
        self.store.set_place(f"{self.scope} {self.repo.root}", path, line)


def change_digest(files: Mapping[str, SourceFile]) -> str:
    """Identifies the content of a whole change."""
    return digest([f"{path} {side_of(file, 'diff').digest}" for path, file in files.items()])


class LocalWorkspace(RepoWorkspace):
    """Uncommitted changes, and every other file, of one working tree."""

    def __init__(self, repo: Repo, store: Store) -> None:
        super().__init__(repo, store)
        self.name = repo.root.name
        self.root = repo.root

    def _version(self) -> str:
        return self.repo.status_token()

    def _paths(self) -> list[str]:
        return self.repo.files()

    def _changed(self) -> dict[str, str]:
        return self.repo.changed(self.repo.base())

    def _index(self) -> tuple[dict[str, str], dict[str, str]]:
        return self.repo.index(self.repo.base())

    def _tracking(self) -> Tracking:
        return self.repo.tracking()

    def _lines(self, path: str, status: str | None) -> list[Line]:
        if status is not None:
            return self.repo.diff(self.repo.base(), path, status)
        return [
            Line(LineKind.CONTEXT, n, n, text) for n, text in enumerate(self.repo.read(path), 1)
        ]


class RevisionWorkspace(RepoWorkspace):
    """The change between two commits: a pull request, or one commit."""

    def __init__(
        self,
        repo: Repo,
        store: Store,
        base: str,
        head: str,
        scope: str,
        name: str,
        only: frozenset[int] | None = None,
    ) -> None:
        super().__init__(repo, store)
        self.base, self.head = base, head
        self.scope, self.name = scope, name
        self._only = only

    def _allows(self, explanation: int, outdated: bool) -> bool:
        # An explanation of other code would mislead here, even when marked as outdated.
        return not outdated and (self._only is None or explanation in self._only)

    def _version(self) -> str:
        return f"{self.base} {self.head}"

    def _paths(self) -> list[str]:
        return self.repo.files_at(self.head)

    def _changed(self) -> dict[str, str]:
        return self.repo.changed_between(self.base, self.head)

    def _lines(self, path: str, status: str | None) -> list[Line]:
        if status is not None:
            return self.repo.diff_between(self.base, self.head, path, status)
        text = self.repo.read_at(self.head, path)
        return [Line(LineKind.CONTEXT, n, n, t) for n, t in enumerate(text, 1)]


def open_commit(repo: Repo, store: Store, revision: str) -> RevisionWorkspace:
    """One commit, with the explanations it was made with."""
    if revision.startswith("-"):
        raise ValueError("Not a commit")
    head = repo.git("rev-parse", "--verify", f"{revision}^{{commit}}").decode().strip()
    parents = repo.git("rev-list", "--parents", "-n", "1", head).decode().split()[1:]
    base = parents[0] if parents else repo.git("hash-object", "-t", "tree", os.devnull).decode()
    title = repo.git("log", "-1", "--format=%h %s", head).decode("utf-8", "replace").strip()
    linked = store.linked(head)
    return RevisionWorkspace(
        repo, store, base.strip(), head, f"commit:{head}", title, linked or None
    )


class BranchWorkspace(RevisionWorkspace):
    """The current branch since it left its base: what merging it would bring, as GitHub shows a
    pull request. Committed code only, so the page holds still while an agent keeps working; the
    files pane says how many local changes are left out.

    Follows HEAD: a new commit shows at once. Reviewed state belongs to the branch, apart from
    that of local changes, so skimming them does not count as reviewing the branch. It is tied to
    the code, so it survives a rebase wherever the code stays the same.
    """

    def __init__(self, repo: Repo, store: Store, base: str) -> None:
        if repo.commit_of(base) is None:
            raise ValueError(f"No branch or commit named {base}")
        self.base_ref = base
        self.root = repo.root  # e opens the file in the working tree, which may differ
        super().__init__(repo, store, "", "", "", repo.root.name)
        self._local: tuple[str, ...] = ()
        self._version()

    def _version(self) -> str:
        """Also resolves what is compared, as HEAD and the base move."""
        head = self.repo.commit_of("HEAD") or ""
        base = self.repo.commit_of(self.base_ref) or ""
        meets = self.repo.merge_base(base, head) if head and base else None
        self.base = meets or base or head  # Unrelated histories: all of the base's difference
        self.head = head
        self.scope = f"branch:{self.repo.tracking().branch or 'detached'}"
        self._local = tuple(self.repo.changed(self.repo.base()))
        return f"{self.base} {self.head} {self.scope} {self._local}"

    def _paths(self) -> list[str]:
        return self.repo.files_at(self.head) if self.head else []

    def _changed(self) -> dict[str, str]:
        return self.repo.changed_between(self.base, self.head) if self.head else {}

    def _tracking(self) -> Tracking:
        return self.repo.tracking()

    def _file_summary(self, path: str, content_digest: str) -> str:
        """The branch's own, else one written for local changes, but only for this exact code:
        an agent's summary of other code would mislead here."""
        own = super()._file_summary(path, content_digest)
        local = self.store.summary("local", path)
        if own or local is None or local[1] != content_digest:
            return own
        return local[0]

    def _comparison(self) -> Comparison:
        commits = self.repo.count_commits(self.base, self.head) if self.head else 0
        return Comparison(self.base_ref, commits, len(self._local))
