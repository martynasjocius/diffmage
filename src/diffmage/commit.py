"""Staging, committing what is staged, pushing, fetching and pulling. Never forces anything."""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from diffmage.git import GitError, Repo
from diffmage.model import SourceFile
from diffmage.workspace import LocalWorkspace, change_digest

TIMEOUT = 120  # Seconds, for a commit with slow hooks or a push over a slow network
# Updates the remote-tracking branches only: what is local stays as it is. Also run on a timer.
FETCH = ("git", "fetch", "--quiet")


@dataclass(frozen=True, slots=True)
class Ran:
    status: int
    output: str  # What the command printed, both streams together


Runner = Callable[[Sequence[str]], Ran]


def runner(root: Path) -> Runner:
    """Run Git beside the reader, without the terminal, keeping what it prints.

    Without a terminal, nothing can prompt: no stdin, credential prompts off, and a new session
    so ssh cannot open /dev/tty either. A command that needs to ask fails and says why, instead
    of drawing over the reader or waiting unseen. Agents, keychains and GUI pinentry still work.
    """

    def run(command: Sequence[str]) -> Ran:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        try:
            done = subprocess.run(
                list(command),
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                errors="replace",
                timeout=TIMEOUT,
                start_new_session=True,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return Ran(1, f"{command[0]} took longer than {TIMEOUT} s and was stopped")
        except OSError as error:
            return Ran(1, str(error))
        return Ran(done.returncode, done.stdout)

    return run


class CommitError(Exception):
    """Nothing was committed. The message says why."""


@dataclass(frozen=True, slots=True)
class Candidate:
    """A changed file, and what stands in the way of committing it."""

    file: SourceFile
    problems: tuple[str, ...]

    @property
    def is_ready(self) -> bool:
        return not self.problems


def candidates(workspace: LocalWorkspace, changed: Mapping[str, SourceFile]) -> list[Candidate]:
    result: list[Candidate] = []
    marked = {m.path for m in workspace.store.marks() if not m.handled}
    for path, file in changed.items():
        problems: list[str] = []
        left = file.changed_lines() - workspace.reviewed(file)
        if not file.is_changed:
            problems.append("cannot be reviewed here")
        elif left:
            problems.append(f"{len(left)} of {len(file.changed_lines())} lines not reviewed")
        if path in marked:
            problems.append("open marks")
        result.append(Candidate(file, tuple(problems)))
    return result


def ready_files(candidates: Sequence[Candidate]) -> dict[str, SourceFile]:
    return {c.file.path: c.file for c in candidates if c.is_ready}


def fingerprint(files: Mapping[str, SourceFile]) -> str:
    """What proposed messages are for. They are stale when it differs."""
    return change_digest(files)


def stage(repo: Repo, paths: Sequence[str]) -> None:
    """Stage whole files, as `git add` does, deletions included. Only on the user's key press."""
    # Where a link replaced a folder, `git add` refuses the files that were in the folder. They
    # are gone, so they leave the index; --force only matters if they were staged with edits.
    gone = {path for path in paths if _is_beyond_link(repo.root, path)}
    if gone:
        remove = ("rm", "--cached", "--force", "--quiet", "--ignore-unmatch")
        repo.git(*remove, "--", *_literal(sorted(gone)), writes=True)
    if rest := [path for path in paths if path not in gone]:
        repo.git("add", "--all", "--", *_literal(rest), writes=True)


def _is_beyond_link(root: Path, path: str) -> bool:
    return any((root / parent).is_symlink() for parent in Path(path).parents[:-1])


def unstage(repo: Repo, paths: Sequence[str]) -> None:
    """Take files out of the index again. Their content in the working tree is not touched."""
    if has_commits(repo):
        repo.git("restore", "--staged", "--", *_literal(paths), writes=True)
    else:
        repo.git("rm", "--cached", "--quiet", "-r", "--", *_literal(paths), writes=True)


def _literal(paths: Sequence[str]) -> list[str]:
    return [f":(top,literal){path}" for path in paths]


@dataclass(frozen=True, slots=True)
class Committed:
    sha: str
    differs: tuple[str, ...]  # Paths a hook changed after review.
    output: str = ""  # What Git and its hooks printed


def commit(
    workspace: LocalWorkspace, message: str, run: Runner, changed: Mapping[str, SourceFile]
) -> Committed:
    """Commit what is staged, as `git commit` does: no review check, the user decides.

    `run` runs Git, which may start hooks. `changed` is what was shown, so the explanations
    of fully staged files stay linked to the commit.
    """
    repo = workspace.repo
    if not message.strip():
        raise CommitError("The message is empty")
    old_head = repo.base()
    staged, unstaged = repo.index(old_head)
    if not staged:
        raise CommitError("Nothing staged: space in the files stages a file, a stages all")
    tree = _tree(repo)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt") as text:
        text.write(message.rstrip() + "\n")
        text.flush()
        ran = run(["git", "commit", "--quiet", "-F", text.name])
    head = repo.base()  # Not the exit status: a post-commit hook may fail after committing.
    if head == old_head:
        said = ran.output.strip()
        raise CommitError(
            "Git did not commit. Nothing was changed." + (f"\n\n{said}" if said else "")
        )
    whole = [changed[path] for path in staged if path in changed and path not in unstaged]
    workspace.store.link_commit(head, [b.id for f in whole for b in f.blocks if not b.outdated])
    actual = repo.git("rev-parse", "HEAD^{tree}").decode().strip()
    differs = () if actual == tree else tuple(repo.changed_between(tree, actual))
    return Committed(head, differs, ran.output.strip())


def _tree(repo: Repo) -> str:
    return repo.git("write-tree", writes=True).decode().strip()


@dataclass(frozen=True, slots=True)
class Push:
    remote: str
    branch: str
    commits: tuple[str, ...]
    is_new_branch: bool

    @property
    def command(self) -> list[str]:
        new = ["--set-upstream"] if self.is_new_branch else []
        return ["git", "push", *new, self.remote, f"HEAD:refs/heads/{self.branch}"]


def outgoing(repo: Repo) -> Push:
    """What a push would send, and where."""
    try:
        branch = repo.git("symbolic-ref", "--quiet", "--short", "HEAD").decode().strip()
    except GitError as error:
        raise CommitError("Not on a branch") from error
    if not has_commits(repo):
        raise CommitError("Nothing is committed yet")
    remote = _config(repo, f"branch.{branch}.remote")
    merge = _config(repo, f"branch.{branch}.merge").removeprefix("refs/heads/")
    if remote and remote != "." and merge and _has(repo, "@{upstream}"):
        log = ["log", "--format=%h %s", "@{upstream}..HEAD"]
        return Push(remote, merge, _log(repo, log), False)
    remotes = repo.git("remote").decode().split()
    if not remotes:
        raise CommitError("This repository has no remote")
    if "origin" not in remotes and len(remotes) > 1:
        raise CommitError("Several remotes and no upstream. Push once with your Git tool.")
    target = "origin" if "origin" in remotes else remotes[0]
    log = ["log", "--format=%h %s", "HEAD", "--not", f"--remotes={target}"]
    return Push(target, branch, _log(repo, log), True)


@dataclass(frozen=True, slots=True)
class Pull:
    remote: str
    upstream: str  # The remote's branch
    branch: str  # The local one
    commits: tuple[str, ...]  # As last fetched; the pull fetches again

    @property
    def command(self) -> list[str]:
        # A fast-forward or nothing: a merge or rebase needs decisions made in one's own Git tool.
        return ["git", "pull", "--ff-only", "--no-rebase"]


def incoming(repo: Repo) -> Pull:
    """What a pull would bring, from the branch's upstream."""
    try:
        branch = repo.git("symbolic-ref", "--quiet", "--short", "HEAD").decode().strip()
    except GitError as error:
        raise CommitError("Not on a branch") from error
    remote = _config(repo, f"branch.{branch}.remote")
    merge = _config(repo, f"branch.{branch}.merge").removeprefix("refs/heads/")
    if not (remote and remote != "." and merge and _has(repo, "@{upstream}")):
        raise CommitError("No upstream to pull from")
    log = ["log", "--format=%h %s", "HEAD..@{upstream}"]
    return Pull(remote, merge, branch, _log(repo, log))


def has_commits(repo: Repo) -> bool:
    return _has(repo, "HEAD")


def _log(repo: Repo, args: list[str]) -> tuple[str, ...]:
    return tuple(repo.git(*args).decode("utf-8", "replace").splitlines())


def _has(repo: Repo, revision: str) -> bool:
    try:
        repo.git("rev-parse", "--verify", "--quiet", revision)
    except GitError:
        return False
    return True


def _config(repo: Repo, key: str) -> str:
    try:
        return repo.git("config", "--get", key).decode().strip()
    except GitError:
        return ""
