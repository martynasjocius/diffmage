"""Invented data for the mockup. Nothing here is read from a real project or agent."""

from __future__ import annotations

from dataclasses import dataclass

from diffmage.model import (
    Block,
    Explanation,
    Line,
    LineKind,
    Mark,
    SourceFile,
)
from diffmage.workspace import Snapshot, Workspace


@dataclass(frozen=True, slots=True)
class _Note:
    """An explanation for the lines from the one containing `first` to the one containing `last`."""

    first: str
    last: str
    explanation: Explanation


def _file(path: str, summary: str, patch: str, notes: tuple[_Note, ...] = ()) -> SourceFile:
    lines: list[Line] = []
    old = new = 1
    for raw in patch.strip("\n").split("\n"):
        kind = LineKind(raw[:1] or " ")
        lines.append(
            Line(
                kind,
                old if kind is not LineKind.ADDED else None,
                new if kind is not LineKind.DELETED else None,
                raw[1:],
            )
        )
        old += kind is not LineKind.ADDED
        new += kind is not LineKind.DELETED
    blocks: list[Block] = []
    for note in notes:
        start = next(i for i, line in enumerate(lines) if note.first in line.text)
        end = next(i for i, line in enumerate(lines) if i >= start and note.last in line.text)
        blocks.append(Block(start, end, note.explanation, len(blocks)))
    return SourceFile(path, summary, tuple(lines), tuple(blocks))


_CLIENT = _file(
    "src/http/client.py",
    "Adds safe retries to the HTTP client",
    '''
 """HTTP client used by all services."""
 
 import random
 import time
 
 from http.errors import ConnectionFailed, RetriesExhausted
 from http.messages import Request, Response
 from http.transport import Transport
 
+IDEMPOTENT = frozenset({"GET", "HEAD", "OPTIONS", "PUT", "DELETE"})
+MAX_ATTEMPTS = 3
+BASE_DELAY = 0.2
+MAX_DELAY = 5.0
+
 
 class Client:
     def __init__(self, transport: Transport) -> None:
         self._transport = transport
 
     def send(self, request: Request) -> Response:
-        return self._transport.execute(request)
+        if request.method not in IDEMPOTENT:
+            return self._transport.execute(request)
+
+        for attempt in range(MAX_ATTEMPTS):
+            try:
+                return self._transport.execute(request)
+            except ConnectionFailed as error:
+                if attempt + 1 == MAX_ATTEMPTS:
+                    raise RetriesExhausted(request, MAX_ATTEMPTS) from error
+                time.sleep(backoff(attempt))
+        raise AssertionError("unreachable")
 
     def close(self) -> None:
         self._transport.close()
+
+
+def backoff(attempt: int) -> float:
+    ceiling = min(MAX_DELAY, BASE_DELAY * 2**attempt)
+    return random.uniform(0, ceiling)
''',
    (
        _Note(
            "IDEMPOTENT = ",
            "IDEMPOTENT = ",
            Explanation(
                what="Lists the methods that are safe to send twice.",
                why="These are the methods the HTTP standard defines as idempotent. TRACE is "
                "left out because this client never sends it.",
                learn="Idempotent means that repeating a request has the same intended effect "
                "on the server as sending it once. The response may still differ: a second "
                "DELETE may answer 404.",
            ),
        ),
        _Note(
            "if request.method not in",
            "return self._transport.execute(request)",
            Explanation(
                what="Sends unsafe requests once, without retrying.",
                how="Checks the method first and leaves early. Only idempotent methods reach "
                "the loop below.",
                why="Retrying a POST after a lost connection could charge a customer twice. An "
                "idempotency key was rejected because the server does not support one.",
            ),
        ),
        _Note(
            "for attempt in range",
            "raise AssertionError",
            Explanation(
                what="Tries up to three times and waits between attempts.",
                how="Returns on the first success. Only a failed connection is retried; an HTTP "
                "error response is returned to the caller as before.",
                why="Three attempts was the limit agreed in the plan.",
            ),
        ),
        _Note(
            "if attempt + 1 == MAX_ATTEMPTS",
            "raise RetriesExhausted",
            Explanation(
                what="Reports the last failure instead of sleeping once more.",
                how="Chains the original error with “from”, so its traceback is kept.",
            ),
        ),
        _Note(
            "def backoff",
            "return random.uniform",
            Explanation(
                what="Chooses a random delay whose upper limit doubles each time.",
                how="The limit grows 0.2, 0.4, 0.8 seconds and never passes MAX_DELAY. The delay "
                "is anywhere from zero up to it.",
                why="Without randomness, clients that failed together would also retry together.",
                learn="This is called exponential backoff with full jitter. Jitter spreads load, "
                "at the price of some very short delays.",
            ),
        ),
    ),
)

_ERRORS = _file(
    "src/http/errors.py",
    "Adds an error for exhausted retries",
    '''
 """Errors raised by the HTTP client."""
 
+from http.messages import Request
+
 
 class ConnectionFailed(Exception):
     """The connection broke before a response arrived."""
+
+
+class RetriesExhausted(Exception):
+    """Every attempt failed to connect."""
+
+    def __init__(self, request: Request, attempts: int) -> None:
+        super().__init__(f"{request.method} {request.url} failed after {attempts} attempts")
+        self.request = request
''',
    (
        _Note(
            "class RetriesExhausted",
            "self.request = request",
            Explanation(
                what="Tells the caller that all attempts failed.",
                how="Keeps the request, so that a caller can log it or queue it for later.",
            ),
        ),
    ),
)

_TESTS = _file(
    "tests/test_retry.py",
    "Tests that POST is sent once and GET is retried",
    """
+from http.client import Client
+from http.errors import ConnectionFailed, RetriesExhausted
+
+import pytest
+
+from tests.fakes import FailingTransport, request
+
+
+def test_post_is_never_retried() -> None:
+    transport = FailingTransport()
+    with pytest.raises(ConnectionFailed):
+        Client(transport).send(request("POST"))
+    assert transport.calls == 1
+
+
+def test_get_is_retried(monkeypatch: pytest.MonkeyPatch) -> None:
+    monkeypatch.setattr("time.sleep", lambda seconds: None)
+    transport = FailingTransport()
+    with pytest.raises(RetriesExhausted):
+        Client(transport).send(request("GET"))
+    assert transport.calls == 3
""",
    (
        _Note(
            "def test_post_is_never",
            "assert transport.calls == 1",
            Explanation(
                what="Guards against the double charge coming back.",
                how="The fake transport always fails, so any retry would raise the call count.",
                why="This is the rule you stressed most in the discussion.",
            ),
        ),
        _Note(
            "def test_get_is_retried",
            "assert transport.calls == 3",
            Explanation(
                what="Checks that GET gets exactly three attempts.",
                how="Replaces time.sleep, so the test does not really wait.",
            ),
        ),
    ),
)

_CONFIG = _file(
    "src/config.py",
    "Unchanged",
    '''
 """Settings read from the environment."""
 
 import os
 
 
 def timeout() -> float:
     try:
         return float(os.environ.get("HTTP_TIMEOUT", "10"))
     except Exception:
         return 10
 
 
 def base_url() -> str:
     return os.environ["BASE_URL"].rstrip("/")
''',
)

_SCHEMA = _file(
    "db/001_payments.sql",
    "Unchanged",
    """
 CREATE TABLE payments (
     id BIGINT PRIMARY KEY,
     amount_cents BIGINT NOT NULL,
     created_at TIMESTAMPTZ NOT NULL DEFAULT now()
 );
""",
)


class SampleWorkspace(Workspace):
    """Invented data, kept in memory only."""

    def __init__(self, name: str, files: tuple[SourceFile, ...]) -> None:
        self.name = name
        self._files = {file.path: file for file in files}
        self._marks: list[Mark] = []
        self._reviewed: dict[str, frozenset[int]] = {}

    def token(self) -> str:
        return ""

    def scan(self) -> Snapshot:
        marks: dict[str, int] = {}
        for mark in self._marks:
            marks[mark.path] = marks.get(mark.path, 0) + 1
        changed = {path: file for path, file in self._files.items() if file.is_changed}
        return Snapshot(
            "",
            tuple(sorted(self._files)),
            changed,
            marks,
            summary="Retries failed requests where that is safe. Start with client.py.",
        )

    def file(self, path: str) -> SourceFile:
        return self._files[path]

    def marks(self, file: SourceFile) -> list[Mark]:
        return [mark for mark in self._marks if mark.path == file.path]

    def all_marks(self) -> list[Mark]:
        return list(self._marks)

    def add_mark(
        self, file: SourceFile, start: int, end: int, comment: str, whole_file: bool = False
    ) -> None:
        if whole_file:
            start, end = 0, -1
        place = "whole file" if whole_file else file.place(start, end)
        number = len(self._marks)
        self._marks.append(
            Mark(file.path, start, end, place, comment, number, whole_file=whole_file)
        )

    def delete_mark(self, mark: Mark) -> None:
        self._marks.remove(mark)

    def reviewed(self, file: SourceFile) -> frozenset[int]:
        return self._reviewed.get(file.path, frozenset())

    def set_reviewed(self, file: SourceFile, lines: frozenset[int]) -> None:
        self._reviewed[file.path] = lines


def sample_workspace() -> SampleWorkspace:
    return SampleWorkspace("sample-app", (_CLIENT, _ERRORS, _TESTS, _CONFIG, _SCHEMA))


def large_workspace(functions: int = 2_000) -> SampleWorkspace:
    """A file of five lines per function, for judging speed."""
    patch = "\n".join(
        f"+def step_{n}(value: int) -> int:\n+    if value > {n}:\n"
        f'+        return value - {n}  # "step"\n+    return value\n '
        for n in range(functions)
    )
    note = Explanation("Subtracts a fixed step from larger values.", "Returns small values as is.")
    plain = _file("src/large.py", "A very large file", patch)
    blocks = tuple(Block(n * 5, n * 5 + 3, note, n) for n in range(functions))
    return SampleWorkspace(
        "large-app", (SourceFile(plain.path, plain.summary, plain.lines, blocks),)
    )
