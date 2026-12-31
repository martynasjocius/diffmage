"""The files beside the code: changed files, or all of them. Kept up to date by the app.

Moving the cursor shows that file in the reader, and enter goes into it. Space stages or
unstages a file or folder, and a does it for everything. The tree stays as it is; staged files
turn green. Where there is nothing to stage, as on a branch, space marks a file or folder
reviewed, and reviewed files turn green the same way.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import ClassVar

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding, BindingType
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Input, Tree
from textual.widgets.tree import TreeNode

from diffmage.overlays import FindInput, VimTree
from diffmage.text import sanitize
from diffmage.workspace import Snapshot

FOLDER_STYLE = "bright_blue"  # Folders apart from files at a glance
TABS = ("Uncommitted", "Branch")  # What can be compared, as tabs in the top border; [ ] switch


class FileTree(VimTree[str]):
    """Nodes carry a path, folders carry nothing."""

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("space", "stage", show=False),
        Binding("a", "stage_all", show=False),
    ]

    class StageToggled(Message):
        def __init__(self, node: TreeNode[str], everything: bool = False) -> None:
            super().__init__()
            self.node = node
            self.everything = everything  # a, not space

    def action_stage(self) -> None:
        if self.cursor_node is not None:
            self.post_message(self.StageToggled(self.cursor_node))

    def action_stage_all(self) -> None:
        self.post_message(self.StageToggled(self.root, everything=True))


class FilePanel(Vertical):
    DEFAULT_CSS = """
    FilePanel { width: 30%; min-width: 24; max-width: 42; height: 1fr; }
    FilePanel.alone { width: 1fr; max-width: 100%; }
    FilePanel FileTree {
        height: 1fr; border: none; background: ansi_default; padding: 0;
        scrollbar-size-vertical: 1; scrollbar-background: ansi_default; overflow-x: hidden;
    }
    FilePanel FileTree > .tree--guides { color: ansi_bright_black; }
    /* The open file looks the same whichever pane has the keys: the border says which does */
    FilePanel FileTree > .tree--cursor {
        color: $block-cursor-foreground; background: $block-cursor-background;
        text-style: $block-cursor-text-style;
    }
    """

    BINDINGS: ClassVar[list[BindingType]] = [
        Binding("slash", "find", show=False),
        Binding("m", "mark", show=False),
    ]

    class Highlighted(Message):
        """The cursor is on a file: show it."""

        def __init__(self, path: str) -> None:
            super().__init__()
            self.path = path

    class Chosen(Message):
        """Enter on a file: read it."""

        def __init__(self, path: str) -> None:
            super().__init__()
            self.path = path

    class MarkRequested(Message):
        def __init__(self, path: str) -> None:
            super().__init__()
            self.path = path

    class ReviewRequested(Message):
        """Space where nothing can be staged: these files reviewed, or not."""

        def __init__(self, paths: tuple[str, ...]) -> None:
            super().__init__()
            self.paths = paths

    class StageRequested(Message):
        """Space: stage these files, or unstage them."""

        def __init__(self, paths: tuple[str, ...], stage: bool) -> None:
            super().__init__()
            self.paths = paths
            self.stage = stage

    def __init__(self, snapshot: Snapshot, current: str, all_files: bool) -> None:
        super().__init__()
        self._snapshot = snapshot
        self._progress: dict[str, str] = {}
        self._finished: frozenset[str] = frozenset()  # Every change reviewed
        self._current = current
        self.all_files = all_files
        self._filter = ""
        self._folders: dict[str, TreeNode[str]] = {}
        self._expanded: set[str] = set()
        self.has_tabs = False  # Set by the app where it can compare a branch: not for a PR

    def compose(self) -> ComposeResult:
        yield FindInput(placeholder="Find", classes="find")
        tree = FileTree("")
        tree.show_root = False
        tree.guide_depth = 2
        yield tree

    def on_mount(self) -> None:
        self.query_one(FindInput).display = False
        self._fill()

    @property
    def file_tree(self) -> FileTree:
        return self.query_one(FileTree)

    def update(
        self, snapshot: Snapshot, progress: dict[str, str], finished: frozenset[str] = frozenset()
    ) -> None:
        """Show the files as they are now, keeping the cursor and open folders where they were."""
        node = self.file_tree.cursor_node
        if node is not None and node.data is not None:
            self._current = node.data
        self._expanded = {key for key, folder in self._folders.items() if folder.is_expanded}
        self._snapshot = snapshot
        self._progress = progress
        self._finished = finished
        self._fill()

    def show(self, path: str) -> None:
        """Put the cursor on a file opened some other way, such as from the marks list."""
        self._current = path
        self._fill()

    def neighbour(self, path: str, direction: int) -> str | None:
        """The next or previous file with changes to read, in the order shown."""
        changed = self._snapshot.changed
        files = [
            node.data
            for node in _nodes_under(self.file_tree.root)
            if node.data is not None and node.data in changed and changed[node.data].stops()
        ]
        if path not in files:
            return files[0] if files and direction > 0 else None
        index = files.index(path) + direction
        return files[index] if 0 <= index < len(files) else None

    def toggle_scope(self) -> None:
        self.all_files = not self.all_files
        self._fill()

    def action_find(self) -> None:
        find = self.query_one(FindInput)
        find.display = True
        find.focus()

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        self._filter = event.value.casefold()
        self._fill()

    def on_find_input_closed(self, event: FindInput.Closed) -> None:
        find = self.query_one(FindInput)
        if not event.keep:
            find.value = ""
        find.display = bool(find.value)
        self.file_tree.focus()

    def action_mark(self) -> None:
        node = self.file_tree.cursor_node
        if node is not None and node.data is not None:
            self.post_message(self.MarkRequested(node.data))

    def on_tree_node_highlighted(self, event: Tree.NodeHighlighted[str]) -> None:
        event.stop()
        if event.node is not self.file_tree.cursor_node:
            # Stale: the cursor passed over this row while the tree was filled again and is
            # elsewhere now. Opening it would leave the file opened at a line, as from the Map
            # or the marks, for this one, and then reopen that file at its first change.
            return
        if event.node.data is not None and event.node.data != self._current:
            self._current = event.node.data
            self.post_message(self.Highlighted(event.node.data))

    def on_tree_node_selected(self, event: Tree.NodeSelected[str]) -> None:
        event.stop()
        if event.node.data is not None:
            self.post_message(self.Chosen(event.node.data))

    def on_file_tree_stage_toggled(self, event: FileTree.StageToggled) -> None:
        """A file or a folder: stage it if anything in it is unstaged, else unstage it."""
        event.stop()
        snapshot = self._snapshot
        if not snapshot.has_index:
            # Every file at once would say "reviewed" without reading: one file or folder at a time.
            paths = tuple(p for p in _files_under(event.node) if p in snapshot.changed)
            if paths and not event.everything:
                self.post_message(self.ReviewRequested(paths))
            return
        paths = list(_files_under(event.node))
        stage = any(path in snapshot.unstaged for path in paths)
        paths = [p for p in paths if p in (snapshot.unstaged if stage else snapshot.staged)]
        if paths:
            self.post_message(self.StageRequested(tuple(paths), stage))

    # Drawing

    def _fill(self) -> None:
        snapshot = self._snapshot
        changed = sorted({*snapshot.changed, *snapshot.staged, *snapshot.unstaged})
        comparison = snapshot.comparison
        self.border_title = self._title(len(changed))
        left_out = comparison.uncommitted if comparison else 0
        self.border_subtitle = f"+{left_out} uncommitted, not shown" if left_out else None
        tree = self.file_tree
        tree.clear()
        folders: dict[str, TreeNode[str]] = {"": tree.root}
        is_open = not self.all_files or bool(self._filter)
        current: TreeNode[str] | None = None
        for full in snapshot.paths if self.all_files else changed:
            if self._filter not in full.casefold():
                continue
            *parents, name = full.split("/")
            path = ""
            for parent in parents:
                above, path = path, f"{path}/{parent}"
                if path not in folders:
                    expand = is_open or path in self._expanded
                    label = Text(sanitize(parent), FOLDER_STYLE)
                    folders[path] = folders[above].add(label, expand=expand)
            node = folders[path].add_leaf(self._label(full, name), full)
            if full == self._current or (self._filter and current is None):
                current = node
        tree.root.expand()
        self._folders = folders
        if current is not None:
            above_node = current.parent
            while above_node is not None:
                above_node.expand()
                above_node = above_node.parent
            tree.go_to(current)
            if current.data is not None and current.data != self._current:
                self._current = current.data  # The first match of a search
                self.post_message(self.Highlighted(current.data))

    def _title(self, count: int) -> Text:
        """What is listed. Where a branch can be compared, both are tabs, as in lazygit: the one in
        use with its count, the other grey."""
        if self.all_files:
            return Text("All files")
        if not self.has_tabs:
            return Text(f"Changed · {count}")
        current = TABS[self._snapshot.comparison is not None]
        title = Text()
        for i, name in enumerate(TABS):
            title.append(" - " if i else "", "bright_black")
            title.append(
                f"{name} {count}" if name == current else name,
                "" if name == current else "bright_black",
            )
        return title

    def _label(self, path: str, name: str) -> Text:
        """Green with ✓ when staged, ◐ when only partly: staged means reviewed and accepted.
        Where nothing is staged, as on a branch, green with ✓ when every change is reviewed."""
        snapshot = self._snapshot
        staged, unstaged = path in snapshot.staged, path in snapshot.unstaged
        if not snapshot.has_index:
            staged = path in self._finished
        label = Text()
        if not snapshot.has_index and snapshot.changed:
            label.append("✓ " if staged else "  ", "green")
        elif snapshot.has_index:
            if staged and unstaged:
                label.append("◐ ", "yellow")
            elif staged:
                label.append("✓ ", "green")
            else:
                label.append("  ")
        status = snapshot.staged.get(path) or snapshot.unstaged.get(path)
        if status and not self.all_files:
            label.append(f"{status} ", "dim")
        label.append(sanitize(name), "green" if staged and not unstaged else "")
        if self.all_files and path in snapshot.changed:
            label.append(" ±", "green")
        if progress := self._progress.get(path):
            label.append(f" {progress}", "dim")
        if marks := snapshot.marks.get(path):
            label.append(f" ⚑{marks}", "bright_yellow")
        return label


def _nodes_under(node: TreeNode[str]) -> Iterable[TreeNode[str]]:
    for child in node.children:
        yield child
        yield from _nodes_under(child)


def _files_under(node: TreeNode[str]) -> Iterable[str]:
    if node.data is not None:
        yield node.data
    for child in _nodes_under(node):
        if child.data is not None:
            yield child.data
