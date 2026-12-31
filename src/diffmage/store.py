"""Personal data, kept outside every repository."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from diffmage.anchors import Anchor
from diffmage.git import Repo
from diffmage.model import Explanation

SCHEMA_VERSION = 1
_SCHEMA = """
CREATE TABLE meta (revision INTEGER NOT NULL);
INSERT INTO meta VALUES (0);
CREATE TABLE explanation (
    id INTEGER PRIMARY KEY, path TEXT NOT NULL, anchor TEXT NOT NULL, what TEXT NOT NULL,
    how TEXT NOT NULL, why TEXT NOT NULL, learn TEXT NOT NULL,
    sources TEXT NOT NULL,  -- Unused, always "[]": kept so no data is migrated
    session TEXT NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX explanation_path ON explanation (path);
CREATE TABLE summary (
    scope TEXT NOT NULL, path TEXT NOT NULL, text TEXT NOT NULL, digest TEXT NOT NULL,
    PRIMARY KEY (scope, path)
);
CREATE TABLE mark (
    id INTEGER PRIMARY KEY, scope TEXT NOT NULL, path TEXT NOT NULL, anchor TEXT NOT NULL,
    comment TEXT NOT NULL, handled INTEGER NOT NULL DEFAULT 0,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE reviewed (scope TEXT NOT NULL, path TEXT NOT NULL, anchor TEXT NOT NULL);
CREATE INDEX reviewed_path ON reviewed (scope, path);
CREATE TABLE session (
    id TEXT PRIMARY KEY, agent TEXT NOT NULL, root TEXT NOT NULL, transcript TEXT NOT NULL,
    active INTEGER NOT NULL, live INTEGER NOT NULL, asked TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE proposal (
    root TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, messages TEXT NOT NULL
);
CREATE TABLE commit_link (
    sha TEXT NOT NULL, explanation INTEGER NOT NULL, PRIMARY KEY (sha, explanation)
);
CREATE TABLE place (scope TEXT PRIMARY KEY, path TEXT NOT NULL, line INTEGER NOT NULL)
"""


@dataclass(frozen=True, slots=True)
class StoredExplanation:
    id: int
    anchor: Anchor
    explanation: Explanation


@dataclass(frozen=True, slots=True)
class StoredMark:
    id: int
    scope: str
    path: str
    anchor: Anchor | None  # None for a whole file.
    comment: str
    handled: bool


@dataclass(frozen=True, slots=True)
class Session:
    id: str
    agent: str
    root: str
    transcript: str
    active: bool
    asked: frozenset[str]


def data_home() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    return Path(base) / "diffmage"


@dataclass(frozen=True, slots=True)
class Entry:
    """One repository's folder in the data directory."""

    folder: Path
    location: str
    root_commit: str
    remote: str


def entries() -> list[Entry]:
    found: list[Entry] = []
    for path in sorted((data_home() / "repos").glob("*/repo.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8", errors="surrogateescape"))
            found.append(Entry(path.parent, raw["location"], raw["root_commit"], raw["remote"]))
        except (OSError, ValueError, KeyError, TypeError):
            continue  # Damaged: its data stays, but nothing guesses whose it is.
    return found


def moved_from(repo: Repo) -> Entry | None:
    """Data of what looks like the same repository at a place that no longer exists."""
    location = os.fspath(repo.common_dir)
    known = entries()
    if any(entry.location == location for entry in known):
        return None
    same = [
        entry
        for entry in known
        if entry.root_commit
        and (entry.root_commit, entry.remote) == (repo.root_commit(), repo.remote_url())
        and not Path(entry.location).exists()
    ]
    return same[0] if len(same) == 1 else None


def write_entry(folder: Path, repo: Repo) -> None:
    raw = {
        "location": os.fspath(repo.common_dir),
        "root_commit": repo.root_commit(),
        "remote": repo.remote_url(),
    }
    temporary = folder / "repo.json.new"
    temporary.write_text(json.dumps(raw, indent=2), encoding="utf-8", errors="surrogateescape")
    temporary.chmod(0o600)
    temporary.replace(folder / "repo.json")


class Store:
    """Opens a connection per operation, so threads and processes can share the file."""

    def __init__(self, path: Path) -> None:
        self._path = path

    @property
    def folder(self) -> Path:
        return self._path.parent

    @classmethod
    def for_repo(cls, repo: Repo, create: bool = True) -> Store | None:
        location = os.fspath(repo.common_dir)
        for entry in entries():
            if entry.location == location:
                if create and not entry.root_commit and repo.root_commit():
                    write_entry(entry.folder, repo)  # It has its first commit now.
                return cls(entry.folder / "review.db")
        if not create:
            return None
        folder = data_home() / "repos" / secrets.token_hex(8)
        folder.mkdir(parents=True, mode=0o700)
        data_home().chmod(0o700)
        write_entry(folder, repo)
        return cls(folder / "review.db")

    @contextmanager
    def _read(self) -> Generator[sqlite3.Connection]:
        is_new = not self._path.exists()
        db = sqlite3.connect(self._path, timeout=5, isolation_level=None)
        try:
            if is_new:
                self._path.chmod(0o600)
                db.execute("PRAGMA journal_mode=WAL")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError("This data was written by a newer diffmage")
            if version < SCHEMA_VERSION:
                self._create(db)
            yield db
        finally:
            db.close()

    @staticmethod
    def _create(db: sqlite3.Connection) -> None:
        db.execute("BEGIN IMMEDIATE")
        # Another process may have created it while we waited for the lock.
        if db.execute("PRAGMA user_version").fetchone()[0] == 0:
            for statement in _SCHEMA.split(";"):
                db.execute(statement)
            db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        db.execute("COMMIT")

    @contextmanager
    def _write(self) -> Generator[sqlite3.Connection]:
        with self._read() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("UPDATE meta SET revision = revision + 1")
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def revision(self) -> int:
        with self._read() as db:
            return db.execute("SELECT revision FROM meta").fetchone()[0]

    # Explanations

    def explanations(self, path: str) -> list[StoredExplanation]:
        with self._read() as db:
            rows = db.execute(
                "SELECT id, anchor, what, how, why, learn, session, created"
                " FROM explanation WHERE path = ? ORDER BY id",
                (path,),
            ).fetchall()
        return [
            StoredExplanation(
                r[0],
                Anchor.from_json(r[1]),
                Explanation(r[2], r[3], r[4], r[5], r[6], r[7]),
            )
            for r in rows
        ]

    def put_explanations(
        self,
        path: str,
        session: str,
        items: Sequence[tuple[Anchor, Explanation]],
        replaced: Sequence[int] = (),
    ) -> None:
        with self._write() as db:
            db.executemany("DELETE FROM explanation WHERE id = ?", [(i,) for i in replaced])
            db.executemany(
                "DELETE FROM commit_link WHERE explanation = ?", [(i,) for i in replaced]
            )
            db.executemany(
                "INSERT INTO explanation (path, anchor, what, how, why, learn, sources, session)"
                " VALUES (?, ?, ?, ?, ?, ?, '[]', ?)",
                [(path, a.to_json(), e.what, e.how, e.why, e.learn, session) for a, e in items],
            )

    def set_summary(self, scope: str, path: str, text: str, content_digest: str) -> None:
        """An empty path is the summary of the whole change."""
        with self._write() as db:
            db.execute(
                "INSERT OR REPLACE INTO summary VALUES (?, ?, ?, ?)",
                (scope, path, text, content_digest),
            )

    def summary(self, scope: str, path: str) -> tuple[str, str] | None:
        """Text and the digest of the content it describes."""
        with self._read() as db:
            return db.execute(
                "SELECT text, digest FROM summary WHERE scope = ? AND path = ?", (scope, path)
            ).fetchone()

    def link_commit(self, sha: str, explanations: Sequence[int]) -> None:
        with self._write() as db:
            db.executemany(
                "INSERT OR IGNORE INTO commit_link VALUES (?, ?)", [(sha, i) for i in explanations]
            )

    def linked(self, sha: str) -> frozenset[int]:
        with self._read() as db:
            rows = db.execute("SELECT explanation FROM commit_link WHERE sha = ?", (sha,))
            return frozenset(row[0] for row in rows)

    # Marks, reviewed lines and the reader's place

    def marks(self) -> list[StoredMark]:
        with self._read() as db:
            rows = db.execute(
                "SELECT id, scope, path, anchor, comment, handled FROM mark ORDER BY path, id"
            ).fetchall()
        return [
            StoredMark(r[0], r[1], r[2], Anchor.from_json(r[3]) if r[3] else None, r[4], bool(r[5]))
            for r in rows
        ]

    def add_mark(self, scope: str, path: str, anchor: Anchor | None, comment: str) -> int:
        with self._write() as db:
            cursor = db.execute(
                "INSERT INTO mark (scope, path, anchor, comment) VALUES (?, ?, ?, ?)",
                (scope, path, anchor.to_json() if anchor else "", comment),
            )
            assert cursor.lastrowid is not None
            return cursor.lastrowid

    def delete_mark(self, mark: int) -> None:
        with self._write() as db:
            db.execute("DELETE FROM mark WHERE id = ?", (mark,))

    def set_handled(self, mark: int) -> bool:
        with self._write() as db:
            return db.execute("UPDATE mark SET handled = 1 WHERE id = ?", (mark,)).rowcount == 1

    def reviewed(self, scope: str, path: str) -> list[Anchor]:
        with self._read() as db:
            rows = db.execute(
                "SELECT anchor FROM reviewed WHERE scope = ? AND path = ?", (scope, path)
            ).fetchall()
        return [Anchor.from_json(row[0]) for row in rows]

    def set_reviewed(self, scope: str, path: str, anchors: Sequence[Anchor]) -> None:
        with self._write() as db:
            db.execute("DELETE FROM reviewed WHERE scope = ? AND path = ?", (scope, path))
            db.executemany(
                "INSERT INTO reviewed VALUES (?, ?, ?)",
                [(scope, path, a.to_json()) for a in anchors],
            )

    def place(self, scope: str) -> tuple[str, int] | None:
        with self._read() as db:
            return db.execute("SELECT path, line FROM place WHERE scope = ?", (scope,)).fetchone()

    def set_place(self, scope: str, path: str, line: int) -> None:
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO place VALUES (?, ?, ?)", (scope, path, line))

    # Commit messages an agent proposed

    def propose(self, root: Path, fingerprint: str, messages: Sequence[str]) -> None:
        with self._write() as db:
            db.execute(
                "INSERT OR REPLACE INTO proposal VALUES (?, ?, ?)",
                (str(root), fingerprint, json.dumps(list(messages))),
            )

    def proposal(self, root: Path) -> tuple[str, list[str]] | None:
        with self._read() as db:
            row = db.execute(
                "SELECT fingerprint, messages FROM proposal WHERE root = ?", (str(root),)
            ).fetchone()
        return None if row is None else (row[0], json.loads(row[1]))

    # Agent sessions

    def activate(self, session: str, agent: str, root: Path, transcript: str) -> None:
        with self._write() as db:
            db.execute(
                "INSERT INTO session (id, agent, root, transcript, active, live)"
                " VALUES (?, ?, ?, ?, 1, 1)"
                " ON CONFLICT (id) DO UPDATE SET agent = excluded.agent, root = excluded.root,"
                " transcript = excluded.transcript, active = 1, live = 1",
                (session, agent, str(root), transcript),
            )

    def deactivate(self, session: str) -> None:
        with self._write() as db:
            db.execute("UPDATE session SET active = 0 WHERE id = ?", (session,))

    def set_live(self, session: str, live: bool) -> None:
        with self._write() as db:
            db.execute("UPDATE session SET live = ? WHERE id = ?", (live, session))

    def set_asked(self, session: str, asked: frozenset[str]) -> None:
        with self._write() as db:
            db.execute(
                "UPDATE session SET asked = ? WHERE id = ?", (json.dumps(sorted(asked)), session)
            )

    def session(self, session: str) -> Session | None:
        with self._read() as db:
            row = db.execute(
                "SELECT id, agent, root, transcript, active, asked FROM session WHERE id = ?",
                (session,),
            ).fetchone()
        if row is None:
            return None
        return Session(row[0], row[1], row[2], row[3], bool(row[4]), frozenset(json.loads(row[5])))

    def active_agents(self, root: Path) -> tuple[str, ...]:
        with self._read() as db:
            rows = db.execute(
                "SELECT DISTINCT agent FROM session WHERE active AND live AND root = ?"
                " ORDER BY agent",
                (str(root),),
            ).fetchall()
        return tuple(row[0] for row in rows)

    def counts(self) -> dict[str, int]:
        with self._read() as db:
            return {
                table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("explanation", "mark", "reviewed", "session")
            }
