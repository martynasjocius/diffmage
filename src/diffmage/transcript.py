"""Reading an agent's transcript: what the user said, and which files the agent edited. Each
vendor's format has its own reader.

The formats are the vendors' own and may change. Anything unexpected is skipped, so a
change means a missing message or file, never a wrong one.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast

Record = dict[str, Any]
MAX_QUOTE = 300
# Claude's edit tools, and the argument naming the file
EDIT_TOOLS = {
    "Edit": "file_path",
    "MultiEdit": "file_path",
    "Write": "file_path",
    "NotebookEdit": "notebook_path",
}
_SECRETS = re.compile(
    r"(sk-[\w-]{16,}|gh[pousr]_\w{20,}|github_pat_\w{20,}|glpat-[\w-]{20,}|AKIA[0-9A-Z]{16}"
    r"|xox[abprs]-[\w-]{10,}|AIza[\w-]{30,}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]+"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(-----END [A-Z ]*PRIVATE KEY-----|$)"
    r"|(?i:(?:password|passwd|secret|api_?key|token)\s*[=:]\s*)\S{6,})"
)


@dataclass(frozen=True, slots=True)
class Message:
    """Something a person could read in the chat. No tool calls and no hidden reasoning."""

    who: str  # "you" or "agent"
    text: str
    when: str


@dataclass(frozen=True, slots=True)
class Transcript:
    messages: tuple[Message, ...] = ()


def read(path: str) -> Transcript:
    """Read a transcript of either agent. A missing or unknown one is empty."""
    records = list(_records(path))
    if any("payload" in record for record in records[:20]):
        return Transcript(tuple(_codex(records)))
    return Transcript(tuple(_claude(records)))


def find_codex(thread: str) -> str:
    """The transcript file of a Codex thread, or an empty string."""
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if not thread.replace("-", "").isalnum():
        return ""
    return str(next((home / "sessions").rglob(f"*{thread}.jsonl"), ""))


def edited_files(path: str) -> list[str]:
    """Files the agent or its subagents changed with edit tools, each once. As the transcript
    names them: Claude's are absolute, Codex's may be relative to where it runs. A file
    changed by a shell command is not here."""
    found: dict[str, None] = {}
    # Most lines hold no edit: they are not even parsed.
    records = (
        r for part in _with_subagents(path) for r in _records(part, ('_path"', '"FileChange"'))
    )
    for record in records:
        content = _dict(record.get("message")).get("content")
        for block in _dicts(content):
            argument = EDIT_TOOLS.get(str(block.get("name")))
            if block.get("type") == "tool_use" and argument:
                found[str(_dict(block.get("input")).get(argument) or "")] = None
        item = _dict(_dict(record.get("payload")).get("item"))
        if item.get("type") == "FileChange":
            found |= dict.fromkeys(map(str, _dict(item.get("changes"))))
    found.pop("", None)
    return list(found)


def _with_subagents(path: str) -> list[str]:
    """A transcript, then those of its subagents: Claude keeps them beside it, in
    <session>/subagents/, and a subagent's edits are the session's too."""
    if not path:
        return []
    folder = Path(path).with_suffix("") / "subagents"
    return [path, *sorted(map(str, folder.glob("agent-*.jsonl")))]


def _claude(records: list[Record]) -> Iterator[Message]:
    for record in records:
        kind = record.get("type")
        if kind not in {"user", "assistant"} or record.get("isMeta") or record.get("isSidechain"):
            continue
        when = _when(record.get("timestamp"))
        content = _dict(record.get("message")).get("content")
        blocks = (
            [{"type": "text", "text": content}] if isinstance(content, str) else _dicts(content)
        )
        text = "\n".join(str(b.get("text", "")) for b in blocks if b.get("type") == "text")
        if text.strip():
            yield Message("you" if kind == "user" else "agent", text, when)


def _codex(records: list[Record]) -> Iterator[Message]:
    for record in records:
        payload = _dict(record.get("payload"))
        if payload.get("type") != "item_completed":
            continue
        item = _dict(payload.get("item"))
        if item.get("type") not in {"UserMessage", "AgentMessage"}:
            continue
        text = "\n".join(str(b.get("text", "")) for b in _dicts(item.get("content")))
        if text.strip():
            who = "you" if item["type"] == "UserMessage" else "agent"
            yield Message(who, text, _when(record.get("timestamp")))


def _records(path: str, needles: tuple[str, ...] = ()) -> Iterator[Record]:
    """The transcript's records; with `needles`, only lines holding one of them are read."""
    try:
        with Path(path).open(encoding="utf-8", errors="replace") as file:
            for line in file:
                if needles and not any(needle in line for needle in needles):
                    continue
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    yield cast("Record", record)
    except OSError:
        return


def _dict(value: object) -> Record:
    return cast("Record", value) if isinstance(value, dict) else {}


def _dicts(value: object) -> list[Record]:
    items = cast("list[object]", value) if isinstance(value, list) else []
    return [cast("Record", item) for item in items if isinstance(item, dict)]


def _when(value: object) -> str:
    try:
        return datetime.fromisoformat(str(value)).astimezone().strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return ""


def recent_chat(transcript: Transcript, limit: int = 40) -> list[str]:
    """What the user said, for an agent whose context was compacted."""
    spoken = [m for m in transcript.messages if m.who == "you"][-limit:]
    return [f"{m.when}: {excerpt(m.text)}" for m in spoken]


def excerpt(text: str) -> str:
    # Redact before cutting, or half a secret could escape the pattern.
    short = redact(" ".join(text.split()))
    return short if len(short) <= MAX_QUOTE else f"{short[:MAX_QUOTE]}…"


def redact(text: str) -> str:
    """Hide well-known kinds of secret. Best effort: it cannot know them all."""
    return _SECRETS.sub("[redacted]", text)
