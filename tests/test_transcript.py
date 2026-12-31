"""Transcripts are synthetic. Real chats never enter this repository."""

import json
from pathlib import Path
from typing import Any

from diffmage.transcript import edited_files, excerpt, find_codex, read, recent_chat, redact

Record = dict[str, Any]


def write(path: Path, records: list[Record]) -> str:
    path.write_text("\n".join(map(json.dumps, records)) + "\n{damaged")
    return str(path)


def said(kind: str, content: Any, time: str = "2026-12-02T10:00:00Z", **extra: Any) -> Record:
    return {"type": kind, "timestamp": time, "message": {"content": content}, **extra}


def used(name: str, **args: Any) -> list[Record]:
    return [{"type": "tool_use", "name": name, "input": args}]


def item(item_type: str, /, **fields: Any) -> Record:
    payload: Record = {"type": "item_completed", "item": {"type": item_type, **fields}}
    return {"timestamp": "2026-12-02T10:00:00Z", "payload": payload}


def claude(tmp_path: Path) -> str:
    file = str(tmp_path / "a.py")
    return write(
        tmp_path / "claude.jsonl",
        [
            said("user", "Please add retries"),
            said("assistant", [{"type": "thinking", "thinking": "private"}]),
            said("assistant", used("Write", file_path=file, content="def retry():\n    pass")),
            said("user", [{"type": "tool_result", "content": "noise"}]),
            said("user", "Now make it three times"),
            said("assistant", used("Edit", file_path=file, new_string="ATTEMPTS = 3\n")),
            said("assistant", used("WebFetch", url="https://example.com/x")),
            said("user", "invisible", isMeta=True),
            said("assistant", [{"type": "text", "text": "Done."}]),
            {"type": "unknown", "message": 3},
            said("user", None),
        ],
    )


def test_claude_transcript(tmp_path: Path) -> None:
    chat = read(claude(tmp_path))
    assert [(m.who, m.text) for m in chat.messages] == [
        ("you", "Please add retries"),
        ("you", "Now make it three times"),
        ("agent", "Done."),
    ]  # Tool calls, hidden reasoning and meta records are not chat
    assert [line.split(": ", 1)[1] for line in recent_chat(chat)] == [
        "Please add retries",
        "Now make it three times",
    ]
    assert edited_files(claude(tmp_path)) == [str(tmp_path / "a.py")]  # Once, though edited twice


def test_codex_transcript(tmp_path: Path) -> None:
    path = write(
        tmp_path / "codex.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "x"}},
            item("UserMessage", content=[{"type": "text", "text": "Add retries"}]),
            item("Reasoning", summary_text=["private"]),
            item("AgentMessage", content=[{"type": "text", "text": "Done."}]),
            item("Extension", kind="web.search", results=[{"url": "https://example.com/y"}]),
            item(
                "FileChange",
                changes={
                    "a.py": {
                        "type": "update",
                        "unified_diff": "@@\n-x\n+def retry():\n",
                    },
                    "b.py": {"type": "add", "content": "ATTEMPTS = 3\n"},
                },
            ),
        ],
    )
    chat = read(path)
    assert [(m.who, m.text) for m in chat.messages] == [("you", "Add retries"), ("agent", "Done.")]
    assert edited_files(path) == ["a.py", "b.py"]


def test_missing_transcripts_are_empty(tmp_path: Path) -> None:
    assert read(str(tmp_path / "none")).messages == ()
    assert read("").messages == ()
    assert read(str(tmp_path)).messages == ()


def test_secrets_are_redacted() -> None:
    key = "sk-" + "a" * 30
    assert "hunter22" not in redact("password = hunter22")
    assert key not in excerpt("x" * 290 + " " + key)  # Redacted before it is cut
    assert redact("nothing here") == "nothing here"
    assert len(excerpt("y " * 400)) == 301  # Cut, with "…"


def test_codex_thread_ids_cannot_be_patterns(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    folder = tmp_path / "sessions/2026"
    folder.mkdir(parents=True)
    (folder / "rollout-x-abc-123.jsonl").write_text("")
    assert find_codex("abc-123").endswith("rollout-x-abc-123.jsonl")
    assert find_codex("*") == find_codex("") == find_codex("../x") == ""
