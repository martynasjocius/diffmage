"""Reading Git. Only commit.py and pull_request.py write, through `git`."""

from __future__ import annotations

import contextlib
import os
import re
import stat
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from diffmage.model import Line, LineKind

MAX_BYTES = 1_000_000
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_SAFE = ("-c", "core.fsmonitor=false", "-c", "core.quotePath=false")
_ENCRYPTED = b"\0GITCRYPT\0"
_GIT_CRYPT = re.compile(r"git-crypt(?:-([A-Za-z0-9_-]+))?")  # And the name of its key
# git-crypt 0.8 prints nothing for plain files of up to 22 bytes, which would hide a change. So it
# only gets what has its header; the working tree's files, which Git passes here too, do not.
_DECRYPT = (
    'f() {{ if [ "$(head -c 10 <"$1" | od -An -tx1 | tr -d " \\n")" = '
    + _ENCRYPTED.hex()
    + ' ]; then git-crypt smudge {} <"$1"; else cat <"$1"; fi; }}; f'
)


@dataclass(frozen=True, slots=True)
class Tracking:
    """The branch, and how far it is from its upstream as last fetched. None: no upstream."""

    branch: str  # Empty when HEAD is detached
    ahead: int | None = None  # Commits to push
    behind: int | None = None  # Commits to pull


class GitError(Exception):
    """Git could not do what was asked."""


class NotReadable(Exception):
    """A file that is deliberately not shown as text. The message says why."""


@dataclass(frozen=True, slots=True)
class Repo:
    root: Path
    common_dir: Path

    @classmethod
    def find(cls, start: Path) -> Repo:
        # One directory per call: a path may contain a newline.
        root = _run(start, "rev-parse", "--show-toplevel").removesuffix(b"\n")
        common = _run(start, "rev-parse", "--git-common-dir").removesuffix(b"\n")
        return cls(Path(os.fsdecode(root)), (start / os.fsdecode(common)).resolve())

    def root_commit(self) -> str:
        """The oldest commit, which survives moving and cloning."""
        try:
            out = self.git("rev-list", "--max-parents=0", "HEAD")
        except GitError:
            return ""
        return min(out.decode().split(), default="")

    def remote_url(self) -> str:
        try:
            url = self.git("config", "--get", "remote.origin.url").decode().strip()
        except GitError:
            return ""
        return re.sub(r"//[^/@]*@", "//", url)  # A URL can hold a password.

    def git(self, *args: str, writes: bool = False) -> bytes:
        return _run(self.root, *args, locks=writes)

    def base(self) -> str:
        """What local changes are compared with: HEAD, or nothing before the first commit."""
        try:
            return self.git("rev-parse", "--verify", "--quiet", "HEAD").decode().strip()
        except GitError:
            return self.git("hash-object", "-t", "tree", "/dev/null").decode().strip()

    def commit_of(self, name: str) -> str | None:
        """The commit a branch, tag or id names, or None. Never read as an option."""
        if not name or name.startswith("-"):
            return None
        try:
            out = self.git("rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
        except GitError:
            return None
        return out.decode().strip() or None

    def default_base(self) -> str | None:
        """What a branch is reviewed against: the remote's default branch as last fetched, since
        a local main is often behind; else main or master. None when there is none."""
        names = ["origin/main", "origin/master", "main", "master"]
        with contextlib.suppress(GitError):
            known = self.git("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
            names.insert(0, known.decode().strip())
        return next((name for name in names if self.commit_of(name)), None)

    def merge_base(self, one: str, other: str) -> str | None:
        """Where two histories meet, or None when they never do."""
        try:
            return self.git("merge-base", one, other).decode().strip() or None
        except GitError:
            return None

    def count_commits(self, base: str, head: str) -> int:
        return int(self.git("rev-list", "--count", f"{base}..{head}"))

    def files(self) -> list[str]:
        """Tracked and untracked files that are not ignored, and still exist."""
        out = self.git("ls-files", "-z", "--cached", "--others", "--exclude-standard")
        return sorted({p for p in split(out) if os.path.lexists(self.root / p)})

    def changed(self, base: str) -> dict[str, str]:
        """Path to status letter, for every local change."""
        result = self._in_working_tree(base)
        for path in split(self.git("ls-files", "-z", "--others", "--exclude-standard")):
            result[path] = "A"
        return dict(sorted(result.items()))

    def changed_between(self, base: str, head: str) -> dict[str, str]:
        return dict(sorted(self._name_status(base, head).items()))

    def _name_status(self, *revisions: str) -> dict[str, str]:
        fields = split(
            self.git("diff", "--no-ext-diff", "--no-renames", "--name-status", "-z", *revisions)
        )
        return dict(zip(fields[1::2], fields[::2], strict=True))

    def _in_working_tree(self, *base: str) -> dict[str, str]:
        """What differs from a commit, or from the index when none is given."""
        found = self._name_status(*base)
        for path in [p for p, status in found.items() if status == "M" and self._is_empty(p)]:
            if self._is_same(path, *base):
                del found[path]
        return found

    def _is_empty(self, path: str) -> bool:
        try:
            found = (self.root / path).lstat()
        except OSError:
            return False
        return stat.S_ISREG(found.st_mode) and not found.st_size

    def _is_same(self, path: str, *base: str) -> bool:
        """`git diff` skips filters for an empty file. With one such as git-crypt's, which turns
        nothing into something, it then reports a change that is not there, for ever."""
        raw = self.git(
            *("diff", "--no-ext-diff", "--no-renames", "--raw", "--no-abbrev", "-z"),
            *(*base, "--", f":(top,literal){path}"),
        )
        if not raw:
            return True
        old_mode, new_mode, old_id = raw.decode("utf-8", "surrogateescape").split()[:3]
        new_id = self.git("hash-object", f"--path={path}", "--", path).decode().strip()
        return (old_mode.removeprefix(":"), old_id) == (new_mode, new_id)

    def index(self, base: str) -> tuple[dict[str, str], dict[str, str]]:
        """Path to status letter: what is staged, and what is not. Untracked files are "?".

        A file staged and then edited again is in both.
        """
        staged = dict(sorted(self._name_status("--cached", base).items()))
        unstaged = self._in_working_tree()  # The index against the working tree
        for path in split(self.git("ls-files", "-z", "--others", "--exclude-standard")):
            unstaged[path] = "?"
        return staged, dict(sorted(unstaged.items()))

    def staged(self, base: str) -> list[str]:
        out = self.git(
            "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z", "--cached", base
        )
        return split(out)

    def tracking(self) -> Tracking:
        """Counted against the remote-tracking branch, so only as fresh as the last fetch."""
        try:
            branch = self.git("symbolic-ref", "--quiet", "--short", "HEAD").decode().strip()
        except GitError:
            return Tracking("")
        try:
            counts = self.git("rev-list", "--left-right", "--count", "HEAD...@{upstream}")
        except GitError:
            return Tracking(branch)  # No upstream, or nothing committed yet
        ahead, behind = (int(n) for n in counts.split())
        return Tracking(branch, ahead, behind)

    def status_token(self) -> str:
        """Differs whenever a listed file, or what Git thinks of it, differs: staging too."""
        base = self.base()
        staged, unstaged = self.index(base)
        parts = [base, repr(staged), repr(unstaged), repr(self.tracking())]  # Push and fetch too
        for path, status in self.changed(base).items():
            try:
                info = os.lstat(self.root / path)
                parts.append(f"{status} {path} {info.st_mtime_ns} {info.st_size}")
            except OSError:
                parts.append(f"{status} {path}")
        return "\0".join(parts)

    def read(self, path: str) -> list[str]:
        """The lines of a file in the working tree."""
        return as_lines(self._bytes(path))

    def read_at(self, revision: str, path: str) -> list[str]:
        """The lines of a file in a commit."""
        entry = split(self.git("ls-tree", "-z", "--full-tree", revision, "--", f":(literal){path}"))
        if not entry:
            raise NotReadable("Not in this version")
        mode, kind, blob = entry[0].split("\t", 1)[0].split()
        if mode == "120000":
            raise NotReadable("Symbolic link")
        if kind != "blob":
            raise NotReadable("Not a regular file")
        if int(self.git("cat-file", "-s", blob)) > MAX_BYTES:
            raise NotReadable("Larger than 1 MB")
        data = self.git("cat-file", "blob", blob)
        if data.startswith(_ENCRYPTED) and (decrypt := self._git_crypt(path)):
            with contextlib.suppress(GitError):  # Without the key it stays unreadable
                data = self.git(*decrypt, "cat-file", "--textconv", f"--path={path}", blob)
        if b"\0" in data:
            raise NotReadable("Binary file")
        return as_lines(data)

    def files_at(self, revision: str) -> list[str]:
        return split(self.git("ls-tree", "-r", "-z", "--full-tree", "--name-only", revision))

    def diff(self, base: str, path: str, status: str) -> list[Line]:
        """A whole file of the working tree with its changes inline."""
        if status == "A" and not self._in_index(path):
            return [
                Line(LineKind.ADDED, None, n, text) for n, text in enumerate(self.read(path), 1)
            ]
        if status != "D":
            self._bytes(path)  # Refuses what should not be shown.
        # A mode change has no lines of its own.
        return self._patch(path, base) or self._unchanged(self.read(path))

    def diff_staged(self, base: str, path: str) -> list[Line]:
        return self._patch(path, "--cached", base)

    def diff_between(self, base: str, head: str, path: str, status: str) -> list[Line]:
        if status != "D":
            self.read_at(head, path)  # Refuses what should not be shown.
        return self._patch(path, base, head) or self._unchanged(self.read_at(head, path))

    @staticmethod
    def _unchanged(lines: list[str]) -> list[Line]:
        return [Line(LineKind.CONTEXT, n, n, text) for n, text in enumerate(lines, 1)]

    def _in_index(self, path: str) -> bool:
        return bool(self.git("ls-files", "-z", "--cached", "--", f":(top,literal){path}"))

    def _patch(self, path: str, *what: str) -> list[Line]:
        def diff(textconv: str, *options: str) -> bytes:
            return self.git(
                *options,
                "diff",
                "--no-ext-diff",
                textconv,
                "--no-color",
                "--no-renames",
                "--no-indent-heuristic",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                f"-U{MAX_BYTES}",
                *what,
                "--",
                f":(top,literal){path}",
            )

        out = diff("--no-textconv")
        lines = parse_patch(out)
        if lines or b"\nBinary files " not in out:
            return lines
        if decrypt := self._git_crypt(path):
            with contextlib.suppress(GitError):  # Without the key it stays unreadable
                out = diff("--textconv", *decrypt)
                if b"\0" not in out and b"\nBinary files " not in out:
                    return parse_patch(out)
        raise NotReadable("Binary file")

    def encrypted(self, paths: Sequence[str]) -> set[str]:
        """Those of the paths that git-crypt keeps encrypted in Git, by either attribute it uses."""
        result: set[str] = set()
        for i in range(0, len(paths), 500):  # A command line has a length limit
            out = self.git("check-attr", "-z", "filter", "diff", "--", *paths[i : i + 500])
            fields = [os.fsdecode(part) for part in out.split(b"\0")[:-1]]  # A value may be empty
            for path, value in zip(fields[::3], fields[2::3], strict=True):
                if value.startswith("git-crypt"):
                    result.add(path)
        return result

    def staged_decrypted(self, path: str) -> str:
        """The staged change of a file that git-crypt encrypts, as text. Empty when it is not such
        a file, when its key is missing, and when it is binary underneath."""
        if not (decrypt := self._git_crypt(path)):
            return ""
        options = ("--cached", "--no-ext-diff", "--textconv", "--no-color", "--no-renames")
        try:
            out = self.git(*decrypt, "diff", *options, "--", f":(top,literal){path}")
        except GitError:
            return ""
        return "" if b"\0" in out or b"\nBinary files " in out else out.decode("utf-8", "replace")

    def _git_crypt(self, path: str) -> tuple[str, ...]:
        """Options to read a file that git-crypt keeps encrypted in Git, or nothing.

        Git would run whatever program the repository's settings name for this. So the command is
        given here, and only for files marked as git-crypt's. Git must not store the result.
        """
        driver = self.git("check-attr", "-z", "diff", "--", path).split(b"\0")[2].decode()
        if not (match := _GIT_CRYPT.fullmatch(driver)):
            return ()
        command = _DECRYPT.format(f"--key-name={match[1]}" if match[1] else "")
        settings = (f"diff.{driver}.textconv={command}", f"diff.{driver}.cachetextconv=false")
        return tuple(x for setting in settings for x in ("-c", setting))

    def _bytes(self, path: str) -> bytes:
        full = self.root / path
        if full.is_symlink():
            raise NotReadable("Symbolic link")
        if not full.resolve().is_relative_to(self.root.resolve()):
            raise NotReadable("Outside the repository")
        if not full.is_file():
            raise NotReadable("Not a regular file")
        if full.stat().st_size > MAX_BYTES:
            raise NotReadable("Larger than 1 MB")
        data = full.read_bytes()
        if b"\0" in data:
            raise NotReadable("Binary file")
        return data


def parse_patch(patch: bytes) -> list[Line]:
    """The lines of a single-file patch. Counts decide where a hunk ends, so file content
    that looks like a patch header cannot confuse it."""
    result: list[Line] = []
    old = new = old_left = new_left = 0
    for raw in as_lines(patch):
        if old_left <= 0 and new_left <= 0:
            if match := _HUNK.match(raw):
                old, new = int(match[1]), int(match[3])
                old_left = int(match[2]) if match[2] is not None else 1
                new_left = int(match[4]) if match[4] is not None else 1
            continue
        if raw.startswith("\\"):
            continue  # "No newline at end of file"
        kind = LineKind(raw[:1] or " ")
        in_old, in_new = kind is not LineKind.ADDED, kind is not LineKind.DELETED
        result.append(Line(kind, old if in_old else None, new if in_new else None, raw[1:]))
        old, new = old + in_old, new + in_new
        old_left, new_left = old_left - in_old, new_left - in_new
    return result


def as_lines(data: bytes) -> list[str]:
    """Split on newlines only: str.splitlines would also split on form feeds and others."""
    text = data.decode("utf-8", "replace")
    lines = text.split("\n")
    return lines[:-1] if lines[-1] == "" else lines


def split(data: bytes) -> list[str]:
    return [part.decode("utf-8", "surrogateescape") for part in data.split(b"\0") if part]


def _run(cwd: Path, *args: str, locks: bool = False) -> bytes:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": str(int(locks)), "LC_ALL": "C"}
    env["GIT_TERMINAL_PROMPT"] = "0"  # There is nobody to answer in a captured call.
    try:
        done = subprocess.run(
            ["git", *_SAFE, *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            check=True,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.CalledProcessError as error:
        raise GitError(error.stderr.decode("utf-8", "replace").strip()) from error
    except OSError as error:
        raise GitError(str(error)) from error
    return done.stdout
