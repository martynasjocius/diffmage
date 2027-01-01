"""Real repositories, the store, the agent's tools and the hooks."""

import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from textual.worker import WorkerCancelled

from diffmage import config, hooks, mcp_server, messages
from diffmage.app import DiffmageApp
from diffmage.code_view import CodeView
from diffmage.git import LineKind, NotReadable, Repo, parse_patch
from diffmage.mcp_server import ExplanationInput
from diffmage.store import Store, data_home
from diffmage.workspace import LocalWorkspace
from tests.conftest import Git

OLD = "one\ntwo\nthree\nfour\nfive\nsix\nseven\neight\n"


def commit(git: Git, root: Path, text: str = OLD, name: str = "a.py") -> None:
    (root / name).write_text(text)
    git("add", "-A")
    git("commit", "-qm", "x")


def shown(workspace: LocalWorkspace, path: str = "a.py") -> list[str]:
    return [line.kind.value + line.text for line in workspace.file(path).lines]


# Git


def test_whole_file_with_changes(workspace: LocalWorkspace, root: Path, git: Git) -> None:
    commit(git, root)
    (root / "a.py").write_text(OLD.replace("three", "3"))
    assert shown(workspace)[:5] == [" one", " two", "-three", "+3", " four"]
    assert len(shown(workspace)) == 9


def test_before_the_first_commit(workspace: LocalWorkspace, root: Path) -> None:
    (root / "a.py").write_text("x\n")
    assert shown(workspace) == ["+x"]


def test_staged_and_unstaged_are_one_change(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    commit(git, root)
    (root / "a.py").write_text(OLD.replace("one", "1"))
    git("add", "-A")
    (root / "a.py").write_text(OLD.replace("one", "1").replace("eight", "8"))
    assert [x for x in shown(workspace) if x[0] != " "] == ["-one", "+1", "-eight", "+8"]


def test_awkward_names_and_contents(workspace: LocalWorkspace, root: Path, git: Git) -> None:
    names = ["with space.py", "žąsis.py", "new\nline.py", "*.py", "-dash.py", ":(top)x.py"]
    for name in names:
        (root / name).write_text("-- a\n++ b\n@@ -1 +1 @@\n\x0cform feed\r\nno newline")
    git("add", "-A")
    git("commit", "-qm", "x")
    for name in names:
        (root / name).write_text("++ b\n@@ -9,9 +9,9 @@\n\x0cform feed\r\nno newline!")
    changed = workspace.scan().changed
    assert set(changed) == set(names)
    for name in names:
        new = [x.text for x in changed[name].lines if x.kind is not LineKind.DELETED]
        assert new == ["++ b", "@@ -9,9 +9,9 @@", "\x0cform feed\r", "no newline!"]


def test_what_is_not_shown(workspace: LocalWorkspace, root: Path, git: Git, tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("secret")
    (root / "link").symlink_to(tmp_path / "secret")
    (root / "binary").write_bytes(b"\0\1")
    (root / "large").write_text("x" * 1_000_001)
    (root / ".gitignore").write_text("ignored\n")
    (root / "ignored").write_text("x")
    scan = workspace.scan()
    assert "ignored" not in scan.paths
    for name in ("link", "binary", "large"):
        assert scan.changed[name].lines == ()
        assert scan.changed[name].summary.startswith("Not shown")


def test_empty_files_behind_a_filter(workspace: LocalWorkspace, root: Path, git: Git) -> None:
    """With a filter such as git-crypt's, `git diff` calls every empty file changed."""
    git("config", "filter.crypt.clean", "echo secret; cat")
    git("config", "filter.crypt.smudge", "tail -n +2")
    (root / ".gitattributes").write_text("*.txt filter=crypt\n")
    for name in ("same.txt", "mode.txt", "žąsis *.txt"):
        (root / name).touch()
    commit(git, root, "was full\n", "emptied.txt")
    assert dict(workspace.scan().changed) == {}
    assert dict(workspace.scan().unstaged) == {}

    (root / "emptied.txt").write_text("")
    (root / "mode.txt").chmod(0o755)
    (root / "new.txt").touch()
    scan = workspace.scan()
    assert set(scan.changed) == {"emptied.txt", "mode.txt", "new.txt"}
    assert set(scan.unstaged) == {"emptied.txt", "mode.txt", "new.txt"}


def test_deleted_file(workspace: LocalWorkspace, root: Path, git: Git) -> None:
    commit(git, root)
    (root / "a.py").unlink()
    assert shown(workspace)[0] == "-one"


def test_reading_does_not_run_repository_programs(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    commit(git, root)
    for key in ("diff.external", "core.fsmonitor", "diff.evil.textconv"):
        git("config", key, f"touch {root}/pwned; false")
    (root / ".gitattributes").write_text("*.py diff=evil\n")
    (root / "a.py").write_text("changed\n")
    workspace.scan()
    assert not (root / "pwned").exists()


@pytest.fixture
def encrypted(root: Path, git: Git) -> None:
    """A repository unlocked with git-crypt: readable files, encrypted in Git."""
    if not shutil.which("git-crypt"):
        pytest.skip("needs git-crypt")
    subprocess.run(["git-crypt", "init"], cwd=root, check=True, capture_output=True)
    (root / ".gitattributes").write_text(
        "* filter=git-crypt diff=git-crypt\n.gitattributes !filter !diff\n"
    )


def test_git_crypt_files_are_shown(
    workspace: LocalWorkspace, root: Path, git: Git, encrypted: None
) -> None:
    for name in ("žąsis *.md", "gone.md", "binary"):
        (root / name).write_bytes(b"\0\1" if name == "binary" else b"one\ntwo\n")
    commit(git, root, "one\ntwo\n")
    old = workspace.repo.base()
    (root / "a.py").write_text("one\n2\n")
    (root / "žąsis *.md").write_text("one\n2\n")
    (root / "gone.md").unlink()
    (root / "binary").write_bytes(b"\0\2")
    (root / "staged.md").write_text("new\n")
    git("add", "staged.md")
    assert shown(workspace) == shown(workspace, "žąsis *.md") == [" one", "-two", "+2"]
    assert shown(workspace, "gone.md") == ["-one", "-two"]
    assert shown(workspace, "staged.md") == ["+new"]
    assert workspace.file("binary").summary == "Not shown: Binary file"

    git("add", "-A")
    git("commit", "-qm", "y")
    repo, new = workspace.repo, workspace.repo.base()
    lines = repo.diff_between(old, new, "žąsis *.md", "M")
    assert [x.kind.value + x.text for x in lines] == [" one", "-two", "+2"]
    assert repo.read_at(old, "žąsis *.md") == ["one", "two"]
    with pytest.raises(NotReadable, match="Binary"):
        repo.read_at(new, "binary")


def test_short_git_crypt_files_lose_nothing(
    workspace: LocalWorkspace, root: Path, git: Git, encrypted: None
) -> None:
    """git-crypt prints nothing for plain files of up to 22 bytes."""
    sizes = (1, 9, 10, 11, 21, 22, 23, 24)
    for size in sizes:
        (root / f"-{size}.md").write_text("a" * size)
    commit(git, root)
    first = workspace.repo.base()
    for size in sizes:
        (root / f"-{size}.md").write_text("b" * size)
        assert shown(workspace, f"-{size}.md") == ["-" + "a" * size, "+" + "b" * size]
        assert workspace.repo.read_at(first, f"-{size}.md") == ["a" * size]
    (root / "-9.md").write_text("")
    assert shown(workspace, "-9.md") == ["-" + "a" * 9]


def test_git_crypt_with_a_named_key(
    workspace: LocalWorkspace, root: Path, git: Git, encrypted: None
) -> None:
    subprocess.run(["git-crypt", "init", "-k", "two"], cwd=root, check=True, capture_output=True)
    (root / ".gitattributes").write_text("*.py filter=git-crypt-two diff=git-crypt-two\n")
    commit(git, root, "one\n")
    (root / "a.py").write_text("two\n")
    assert shown(workspace) == ["-one", "+two"]


def test_suggestions_do_not_get_decrypted_text(
    workspace: LocalWorkspace, root: Path, git: Git, encrypted: None
) -> None:
    commit(git, root, "private\n")
    (root / "a.py").write_text("secret\n")
    git("add", "-A")
    diff = messages.staged_diff(workspace.repo)
    assert "a.py" in diff and "secret" not in diff and "private" not in diff


def test_suggestions_get_decrypted_text_only_of_code(
    workspace: LocalWorkspace, root: Path, git: Git, encrypted: None
) -> None:
    others = ("a.md", "b.yaml", "c.json", "d.sql", ".env", "no-suffix", "e.unknown")
    for name in ("deep/tool.py", *others):
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text(f"old {name}\n")
    (root / "binary.py").write_bytes(b"\0\1")
    commit(git, root)
    for name in ("deep/tool.py", *others):
        (root / name).write_text(f"new {name}\n")
    (root / "binary.py").write_bytes(b"\0\2")
    (root / "added.SH").write_text('added\nAPI_KEY = "hunter2hunter2"\n')
    git("add", "-A")
    (root / "deep/tool.py").write_text("not staged\n")
    diff = messages.staged_diff(workspace.repo, "code")
    assert "-old deep/tool.py\n+new deep/tool.py\n" in diff and "+added" in diff
    assert "not staged" not in diff and "\0" not in diff
    assert "hunter2" not in diff and "[redacted]" in diff
    for name in others:
        assert name in diff and f"old {name}" not in diff and f"new {name}" not in diff


@pytest.mark.parametrize("decrypt", ["none", "code"])
async def test_what_the_app_sends_of_encrypted_files(
    workspace: LocalWorkspace,
    root: Path,
    git: Git,
    encrypted: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    decrypt: str,
) -> None:
    commit(git, root, "old\n", "b.md")
    commit(git, root, "old\n")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    workspace.store.activate("s1", "claude", root, "")
    for name in ("a.py", "b.md"):
        (root / name).write_text(f"text of {name}\n")
        version = mcp_server.get_change([name])["files"][0]["version"]
        note = ExplanationInput(start=1, end=1, what=f"What {name} does.", why="Because.")
        mcp_server.put_explanations("s1", name, version, f"Role of {name}", [note], "All of it.")
    git("add", "-A")
    sent = tmp_path / "sent"
    script = tmp_path / "model.py"
    script.write_text(
        f"import sys\nopen({str(sent)!r}, 'w').write(sys.stdin.read())\nprint('Hi')\n"
    )
    command = f"{sys.executable} {script}"
    app = DiffmageApp(workspace, config.Config(commit=config.Commit(command, decrypt)))
    async with app.run_test() as pilot:
        await pilot.press("c")
        await pilot.pause()
        await pilot.press("enter")  # Suggest messages
        await pilot.pause()
        await app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
    text = sent.read_text()
    assert "a.py" in text and "b.md" in text
    for secret in ("text of b.md", "What b.md", "Role of b.md", "All of it."):
        assert secret not in text
    for code in ("text of a.py", "What a.py", "Role of a.py"):
        assert (code in text) == (decrypt == "code")


def test_closed_files_are_the_encrypted_ones_that_may_not_be_read(
    workspace: LocalWorkspace, root: Path
) -> None:
    (root / ".gitattributes").write_text(
        "in/** filter=git-crypt diff=git-crypt\nkey/** filter=git-crypt-two\nout/** filter=\n"
    )
    paths = ["in/a.py", "in/ž b.md", "key/c.md", "out/a.py", "out/b.md"]
    assert messages.closed(workspace.repo, paths, "none") == {"in/a.py", "in/ž b.md", "key/c.md"}
    assert messages.closed(workspace.repo, paths, "code") == {"in/ž b.md", "key/c.md"}
    many = [f"in/{n}.md" for n in range(1001)]
    assert messages.closed(workspace.repo, many, "code") == set(many)
    assert messages.closed(workspace.repo, [], "code") == set()


def test_git_crypt_runs_only_itself(
    workspace: LocalWorkspace, root: Path, git: Git, encrypted: None
) -> None:
    commit(git, root)
    git("config", "diff.git-crypt.textconv", f"touch {root}/pwned; false")
    git("config", "diff.git-crypt.command", f"touch {root}/pwned; false")
    (root / "a.py").write_text("changed\n")
    assert shown(workspace)[-1] == "+changed"
    attributes = f"* filter=git-crypt diff=git-crypt-x;touch${{IFS}}{root}/pwned\n"
    (root / ".gitattributes").write_text(attributes)
    assert workspace.file("a.py").summary == "Not shown: Binary file"
    assert not (root / "pwned").exists()


def test_git_crypt_without_its_key(
    workspace: LocalWorkspace, root: Path, git: Git, encrypted: None
) -> None:
    commit(git, root)
    first = workspace.repo.base()
    shutil.rmtree(root / ".git/git-crypt")
    with pytest.raises(NotReadable, match="Binary"):
        workspace.repo.read_at(first, "a.py")


def test_patch_content_cannot_pose_as_a_header() -> None:
    patch = b"--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n--- a/y\n+@@ -1 +1 @@\n z\n"
    assert [x.text for x in parse_patch(patch)] == ["-- a/y", "@@ -1 +1 @@", "z"]


# Personal data


def test_nothing_is_written_to_the_repository(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    commit(git, root)
    before = sorted(p for p in root.rglob("*"))
    file = workspace.file("a.py")
    workspace.add_mark(file, 0, 0, "hm")
    workspace.set_reviewed(file, frozenset({0}))
    assert sorted(p for p in root.rglob("*")) == before
    assert data_home().stat().st_mode & 0o77 == 0
    (db,) = data_home().rglob("review.db")
    assert db.stat().st_mode & 0o77 == 0


def test_marks_follow_code_and_survive_commit(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    commit(git, root)
    (root / "a.py").write_text(OLD.replace("three", "3"))
    file = workspace.file("a.py")
    workspace.add_mark(file, 3, 3, "why 3?")
    (root / "a.py").write_text("zero\n" + OLD.replace("three", "3"))
    git("commit", "-qam", "y")
    (mark,) = workspace.all_marks()
    assert (mark.place, mark.old_code) == ("4", "")
    (root / "a.py").write_text("gone\n")
    (mark,) = workspace.all_marks()
    assert mark.old_code == "3"


def test_a_mark_whose_code_changed_is_kept_but_not_flagged(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    commit(git, root)
    commit(git, root, "x = 1\n", "b.py")
    workspace.add_mark(workspace.file("a.py"), 2, 2, "why three?")
    workspace.add_mark(workspace.file("b.py"), 0, 0, "x?")
    workspace.add_mark(workspace.file("b.py"), 0, 0, "the file", whole_file=True)
    assert workspace.scan().marks == {"a.py": 1, "b.py": 2}
    (root / "a.py").write_text(OLD.replace("three", "3"))  # The marked line changed
    (root / "b.py").write_text("x = 2\n")
    snapshot = workspace.scan()
    assert snapshot.marks == {"b.py": 1}  # Only the whole-file mark still has a place
    assert snapshot.mark_count == 1
    places = sorted((m.path, m.place) for m in workspace.all_marks())
    assert places == [
        ("a.py", "code changed since"),
        ("b.py", "code changed since"),
        ("b.py", "whole file"),
    ]


def test_mark_on_a_deleted_line(workspace: LocalWorkspace, root: Path, git: Git) -> None:
    commit(git, root)
    (root / "a.py").write_text(OLD.replace("three\n", ""))
    workspace.add_mark(workspace.file("a.py"), 2, 2, "needed?")
    assert workspace.all_marks()[0].place == "old 3"


def test_any_change_makes_reviewed_code_unreviewed(
    workspace: LocalWorkspace, root: Path, git: Git
) -> None:
    commit(git, root)
    (root / "a.py").write_text(OLD.replace("three", "3"))
    file = workspace.file("a.py")
    workspace.set_reviewed(file, frozenset(range(1, 6)))
    assert workspace.reviewed(workspace.file("a.py")) == frozenset(range(1, 6))
    # A deletion inside leaves the new text of these lines intact elsewhere, but was never seen.
    (root / "a.py").write_text(OLD.replace("three", "3").replace("four\n", ""))
    assert workspace.reviewed(workspace.file("a.py")) == frozenset()


# Agent


@pytest.fixture
def active(workspace: LocalWorkspace, root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    transcript = root.parent / "chat.jsonl"
    entries: list[dict[str, Any]] = [
        {
            "type": "user",
            "timestamp": "2026-12-02T10:00:00Z",
            "message": {"content": "Never retry\n  POST, please"},
        },
        {
            "type": "user",
            "message": {"content": [{"type": "tool_result", "content": "hidden tool words"}]},
        },
        {
            "type": "assistant",
            "timestamp": "2026-12-02T10:01:00Z",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "name": "WebFetch",
                        "input": {"url": "https://example.com/a"},
                    }
                ]
            },
        },
    ]
    transcript.write_text("not json\n" + "\n".join(map(json.dumps, entries)))
    call({"tool_name": "x__activate", "hook_event_name": "PostToolUse"}, "activation", transcript)
    return "s1"


def call(
    event: dict[str, Any],
    name: str,
    transcript: Path | None = None,
    capsys: pytest.CaptureFixture[str] | None = None,
) -> Any:
    raw = {
        "session_id": "s1",
        "cwd": os.environ["CLAUDE_PROJECT_DIR"],
        "transcript_path": str(transcript or ""),
        **event,
    }
    old, sys.stdin = sys.stdin, io.StringIO(json.dumps(raw))
    try:
        hooks.run([name])
    finally:
        sys.stdin = old
    out = capsys.readouterr().out if capsys else ""
    return json.loads(out) if out else None


def asked(answer: Any) -> str:
    return answer["hookSpecificOutput"]["additionalContext"]


def put(path: str = "a.py", **item: Any) -> str:
    version = mcp_server.get_change([path])["files"][0]["version"]
    defaults: dict[str, Any] = {"start": 1, "end": 1, "what": "Does it."}
    entry = ExplanationInput(**{**defaults, **item})
    return mcp_server.put_explanations("s1", path, version, "Summary", [entry])


def test_explaining(workspace: LocalWorkspace, root: Path, git: Git, active: str) -> None:
    commit(git, root)
    (root / "a.py").write_text(OLD.replace("three", "3"))
    put(start=3, end=3, why="Because.")
    (block,) = workspace.file("a.py").blocks
    assert block.explanation.created[:4].isdigit()  # When it was written, kept by the store
    assert (block.start, block.end, block.explanation.why) == (3, 3, "Because.")
    assert workspace.file("a.py").summary == "Summary"
    put(start=3, end=3, what="Better.")
    (block,) = workspace.file("a.py").blocks
    assert block.explanation.what == "Better."
    git("commit", "-qam", "y")
    assert len(workspace.file("a.py").blocks) == 1


def test_agents_get_changes_with_code_around_them(
    workspace: LocalWorkspace, root: Path, git: Git, active: str
) -> None:
    """A long file with a small change no longer takes the room meant for the others."""
    long = [f"line {n}" for n in range(1, 3001)]
    commit(git, root, "\n".join(long) + "\n", "long.md")
    long[1499] = "changed"
    (root / "long.md").write_text("\n".join(long) + "\n")
    (root / "small.py").write_text("x = 1\n")
    files = mcp_server.get_change()["files"]
    assert sorted(f["path"] for f in files) == ["long.md", "small.py"]  # Both, in one answer
    rows = next(f for f in files if f["path"] == "long.md")["code"].splitlines()
    assert rows[0] == "       …   1489 unchanged lines"
    assert "    1500 + changed" in rows and "    1490   line 1490" in rows  # Ten lines around
    assert rows[-1] == "       …   1490 unchanged lines"
    assert len(rows) == 2 + 10 + 2 + 10  # Folds, context, the old and the new line, context
    commit(git, root, "\n".join(long) + "\n", "same.md")
    (whole,) = mcp_server.get_change(["same.md"])["files"]
    assert len(whole["code"].splitlines()) == 3000  # Asked for by name, unchanged: whole


def test_a_block_takes_the_deleted_lines_it_replaces(
    workspace: LocalWorkspace, root: Path, git: Git, active: str
) -> None:
    commit(git, root)
    (root / "a.py").write_text(OLD.replace("three", "3"))  # Shown: one, two, -three, +3, four
    code = mcp_server.get_change(["a.py"])["files"][0]["code"]
    assert "   old 3 - three" in code.splitlines()  # The agent can name the deleted line
    put(start=3, end=3)
    assert [(b.start, b.end) for b in workspace.file("a.py").blocks] == [(3, 3)]
    put(start="old 3", end=3)  # The same block, now with what it replaced: one block, not two
    file = workspace.file("a.py")
    assert [(b.start, b.end) for b in file.blocks] == [(2, 3)]
    assert file.stops() == [(2, 3)]  # One stop for the whole edit
    workspace.add_mark(file, 2, 3, "both?")
    assert workspace.all_marks()[0].place == "old 3-3"
    for wrong in ("old 9", "old 1", "old x"):
        with pytest.raises(ValueError, match="deleted line"):
            put(start=wrong, end=3)
    git("commit", "-qam", "y")  # The deleted line is gone, the block stays on what is left
    assert [(b.start, b.end) for b in workspace.file("a.py").blocks] == [(2, 2)]


async def test_the_agent_reads_why_a_tool_failed(
    workspace: LocalWorkspace, root: Path, git: Git, active: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through the MCP SDK, which passes on the text of a ToolError only."""
    commit(git, root)
    server = mcp_server.build()
    args: dict[str, Any] = {"session_id": "s1", "path": "a.py", "version": "old", "summary": ""}
    args["explanations"] = []
    with pytest.raises(ToolError, match=r"changed since you read it\. Call get_change again\.$"):
        await server.call_tool("put_explanations", args)
    # A server older than diffmage's code, as in a long session, says to reconnect.
    monkeypatch.setattr(mcp_server, "STARTED", 0.0)
    with pytest.raises(ToolError, match=r"changed since.*updated after this server started"):
        await server.call_tool("put_explanations", args)
    await server.call_tool("get_change", {"paths": ["a.py"]})  # Raises if it fails


def test_what_agents_may_not_do(
    workspace: LocalWorkspace, root: Path, git: Git, active: str
) -> None:
    commit(git, root)
    with pytest.raises(ValueError, match="unchanged"):
        put(why="A guess.")
    with pytest.raises(ValueError, match="not in"):
        put(start=99, end=99)
    version = mcp_server.get_change(["a.py"])["files"][0]["version"]
    (root / "a.py").write_text("other\n")
    entry = ExplanationInput(start=1, end=1, what="x")
    with pytest.raises(ValueError, match="changed since"):
        mcp_server.put_explanations("s1", "a.py", version, "", [entry])
    with pytest.raises(ValueError, match="not active"):
        mcp_server.put_explanations("other", "a.py", version, "", [entry])


def test_paths_outside_the_repository_are_not_read(
    workspace: LocalWorkspace, root: Path, active: str
) -> None:
    (root.parent / "secret").write_text("secret")
    (entry,) = mcp_server.get_change(["../secret"])["files"]
    assert entry["code"] == ""


def test_sources_from_an_older_session_are_ignored(
    workspace: LocalWorkspace, root: Path, git: Git, active: str
) -> None:
    """A session keeps the server it started with, which may still send sources."""
    (root / "a.py").write_text("x\n")
    old = {"kind": "chat", "origin": "", "quote": "never retry POST"}
    assert put(why="Because.", sources=[old]) == "Saved 1 explanations for a.py."
    (block,) = workspace.file("a.py").blocks
    assert block.explanation.why == "Because."


def test_marks_reach_the_agent(
    workspace: LocalWorkspace, root: Path, git: Git, active: str
) -> None:
    (root / "src").mkdir()
    (root / "src/a.py").write_text("x\n")
    (root / "src2.py").write_text("y\n")
    workspace.add_mark(workspace.file("src/a.py"), 0, 0, "hm")
    workspace.add_mark(workspace.file("src2.py"), 0, 0, "other")
    (mark,) = mcp_server.get_marks("src")["marks"]
    assert (mark["path"], mark["lines"], mark["comment"], mark["code"]) == (
        "src/a.py",
        "1",
        "hm",
        "x",
    )
    assert len(mcp_server.get_marks()["marks"]) == 2
    mcp_server.set_mark_handled(mark["id"])
    assert mcp_server.get_marks("src")["marks"][0]["handled"]
    with pytest.raises(ValueError):
        mcp_server.set_mark_handled(999)


def test_stop_asks_once_for_each_change(
    workspace: LocalWorkspace, root: Path, active: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert call({}, "stop", capsys=capsys) is None
    (root / "a.py").write_text("x\n")
    assert "a.py:1" in asked(call({}, "stop", capsys=capsys))
    assert call({}, "stop", capsys=capsys) is None
    (root / "b.py").write_text("y\n")
    answer = call({}, "stop", capsys=capsys)
    assert "b.py:1" in asked(answer) and "a.py" not in asked(answer)
    (root / "d.py").write_text("import os\n\nfrom a import b\n")
    assert call({}, "stop", capsys=capsys) is None
    (root / "c.py").write_text("z\n")
    assert call({"stop_hook_active": True}, "stop", capsys=capsys) is None
    assert call({"session_id": "inactive"}, "stop", capsys=capsys) is None
    call({"tool_name": "mcp__plugin_diffmage_diffmage__deactivate"}, "activation")
    assert call({}, "stop", capsys=capsys) is None


def _two_more_repositories(tmp_path: Path) -> tuple[Path, Path]:
    """Beside the session's own: one its agent will edit, and one the user reviews alone."""
    other, third = tmp_path / "other", tmp_path / "third"
    for folder, text in ((other, "y\n"), (third, "z\n")):
        folder.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=folder, check=True)
        (folder / "b.py").write_text(text)
    return other, third


def _edited_by_the_session(tmp_path: Path, path: str) -> None:
    """The agent writes the file with its edit tool, as its chat records."""
    write = {"type": "tool_use", "name": "Write", "input": {"file_path": path, "content": "y\n"}}
    with (tmp_path / "chat.jsonl").open("a") as chat:
        chat.write("\n" + json.dumps({"type": "assistant", "message": {"content": [write]}}))


def test_a_session_explains_every_repository_it_edits(
    workspace: LocalWorkspace,
    root: Path,
    active: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One session, two repositories, a reader in each; a third the user reviews alone. Reach
    comes only from the session's own edits, never from a path the agent names."""
    other, third = _two_more_repositories(tmp_path)
    b, c = str(other / "b.py"), str(third / "b.py")
    with pytest.raises(ValueError, match="does not reach"):
        mcp_server.get_change([b], session_id="s1")  # Not before the agent edited there
    _edited_by_the_session(tmp_path, b)

    answer = asked(call({}, "stop", capsys=capsys))
    assert f"{Repo.find(other).root}/b.py:1" in answer
    assert "other repositories" in answer and str(third) not in answer
    (entry,) = mcp_server.get_change([b], session_id="s1")["files"]
    assert entry["path"] == b  # As asked, to be passed back
    note = ExplanationInput(start=1, end=1, what="Holds y.")
    assert mcp_server.put_explanations("s1", b, entry["version"], "", [note]).startswith("Saved 1")
    store = Store.for_repo(Repo.find(other), create=False)
    assert store is not None
    there = LocalWorkspace(Repo.find(other), store)
    assert there.file("b.py").blocks[0].explanation.what == "Holds y."
    assert there.scan().agents == ("claude",)  # Its reader shows the agent
    assert call({}, "stop", capsys=capsys) is None  # Asked once, as at home
    with pytest.raises(ValueError, match="does not reach"):
        mcp_server.get_change([c], session_id="s1")  # Never edited: out of reach, even by name
    assert Store.for_repo(Repo.find(third), create=False) is None  # And nothing was stored


def test_a_session_reads_the_marks_of_every_repository_it_edits(
    workspace: LocalWorkspace,
    active: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Marks come from the repositories the session edited, never from one it did not."""
    other, third = _two_more_repositories(tmp_path)
    b, c = str(other / "b.py"), str(third / "b.py")
    _edited_by_the_session(tmp_path, b)
    store = Store.for_repo(Repo.find(other))
    assert store is not None
    there = LocalWorkspace(Repo.find(other), store)
    there.add_mark(there.file("b.py"), 0, 0, "why y?")
    third_repo = Repo.find(third)
    third_store = Store.for_repo(third_repo)
    assert third_store is not None
    hidden = LocalWorkspace(third_repo, third_store)
    hidden.add_mark(hidden.file("b.py"), 0, 0, "private")  # Reviewed, never edited by the agent
    alone = mcp_server.get_marks()
    assert alone["marks"] == [] and "session_id" in alone["note"]  # Without it: first only
    marks = mcp_server.get_marks(session_id="s1")
    (mark,) = marks["marks"]
    assert marks["searched"] == [str(workspace.repo.root), str(there.repo.root)]
    assert "note" not in marks
    assert (mark["path"], mark["comment"], mark["code"]) == (
        f"{there.repo.root}/b.py",
        "why y?",
        "y",
    )
    assert mcp_server.get_marks(str(there.repo.root), session_id="s1")["marks"] == [mark]
    assert mcp_server.get_marks("a.py", session_id="s1")["marks"] == []
    mcp_server.set_mark_handled(mark["id"], mark["path"], "s1")
    assert mcp_server.get_marks(session_id="s1")["marks"][0]["handled"]
    with pytest.raises(ValueError, match="does not reach"):
        mcp_server.set_mark_handled(1, c, "s1")  # Its marks stay private

    call({"hook_event_name": "SessionEnd"}, "session")
    assert there.scan().agents == ()
    call({"hook_event_name": "SessionStart"}, "session")
    assert there.scan().agents == ("claude",)
    call({"tool_name": "mcp__plugin_diffmage_diffmage__deactivate"}, "activation")
    with pytest.raises(ValueError, match="does not reach"):
        mcp_server.get_change([b], session_id="s1")


def test_a_subagents_edits_reach_at_once(
    workspace: LocalWorkspace, root: Path, active: str, tmp_path: Path
) -> None:
    """Edits a subagent made count, and reach holds when asked, before any turn has ended."""
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=other, check=True)
    (other / "b.py").write_text("y\n")
    write = {"type": "tool_use", "name": "Edit", "input": {"file_path": str(other / "b.py")}}
    record = {"type": "assistant", "isSidechain": True, "message": {"content": [write]}}
    subagents = tmp_path / "chat" / "subagents"  # Beside chat.jsonl, as Claude keeps them
    subagents.mkdir(parents=True)
    (subagents / "agent-1.jsonl").write_text(json.dumps(record) + "\n")
    repo = Repo.find(other)
    store = Store.for_repo(repo)
    assert store is not None
    there = LocalWorkspace(repo, store)
    there.add_mark(there.file("b.py"), 0, 0, "why?")
    (mark,) = mcp_server.get_marks(session_id="s1")["marks"]  # No stop hook has run
    assert (mark["path"], mark["comment"]) == (f"{repo.root}/b.py", "why?")
    assert there.scan().agents == ("claude",)


def test_hooks_leave_other_repositories_alone(
    root: Path, git: Git, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    assert call({}, "stop", capsys=capsys) is None
    assert call({"hook_event_name": "SessionStart"}, "session", capsys=capsys) is None
    assert not data_home().exists()
    hooks.run(["nonsense"])


def test_session_presence(workspace: LocalWorkspace, root: Path, active: str) -> None:
    assert workspace.scan().agents == ("claude",)
    call({"hook_event_name": "SessionEnd"}, "session")
    assert workspace.scan().agents == ()
    call({"hook_event_name": "SessionStart"}, "session")
    assert workspace.scan().agents == ("claude",)


def test_hooks_do_not_import_heavy_libraries() -> None:
    code = (
        "import sys, diffmage.cli, diffmage.hooks;"
        "print([m for m in ('textual', 'rich', 'mcp', 'pygments', 'pydantic') if m in sys.modules])"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, check=True, text=True)
    assert out.stdout.strip() == "[]"


# Settings


def test_settings(tmp_path: Path) -> None:
    assert config.load() == config.Config()
    folder = tmp_path / "config/diffmage"
    folder.mkdir(parents=True)
    path = folder / "config.toml"
    path.write_text('[view]\ncomments = "one-line"\n[explain]\ndetail = "brief"\n')
    assert config.load().view.comments == "one-line"
    path.write_text("[commit]\nfetch_every = 0\n")
    assert config.load().commit.fetch_every == 0  # Off
    path.write_text('[commit]\ndecrypt = "code"\n')
    assert config.load().commit.decrypt == "code"
    gone = 'granularity = "fine"\nscope = "context"\nwhat_lines = 1\nhow_lines = 9\nwhy_lines = 2\n'
    path.write_text(f'[explain]\ndetail = "deep"\nwhen = "on-request"\n{gone}')
    assert config.load().explain == config.Explain(when="on-request")  # Ignored as well
    path.write_text('[keys]\nsources = "o"\nscan = "S"\nlearn = "L"\nhelp = "H"\n')
    assert config.load().keys == {"help": "H"}  # A removed action's key is ignored, not an error
    bad_ones = ("[view]\ncolor = 1", "[view]\ncolour = 'red'", "[explain]\nlines = 0", "[x]")
    for bad in (*bad_ones, "[commit]\nfetch_every = -1", "[keys]\nnothing = 'n'"):
        path.write_text(bad)
        with pytest.raises(config.ConfigError):
            config.load()
    for value in ('"all"', '["src"]', "true"):
        path.write_text(f"[commit]\ndecrypt = {value}\n")
        with pytest.raises(config.ConfigError):
            config.load()


# Reader


async def test_live_updates(workspace: LocalWorkspace, root: Path, git: Git, active: str) -> None:
    commit(git, root)
    (root / "a.py").write_text(OLD.replace("six", "6"))
    app = DiffmageApp(workspace)
    async with app.run_test(size=(65, 28)) as pilot:
        await pilot.press("tab")  # From the files into the code
        view = app.query_one(CodeView)
        await pilot.press("right")
        line = view.line

        async def poll() -> None:
            app._poll()  # pyright: ignore[reportPrivateUsage]
            for _ in range(5):  # The timer's own poll may replace this one; it does the same.
                try:
                    await app.workers.wait_for_complete()  # pyright: ignore[reportUnknownMemberType]
                    break
                except WorkerCancelled:
                    continue
            await pilot.pause()

        # An explanation appears by itself, and the cursor stays.
        put(start=6, end=6)
        await poll()
        assert len(view.file.blocks) == 1
        assert view.line == line

        # Changed code appears by itself, and the cursor follows its line.
        text = view.file.lines[view.line]
        assert len(view.file.lines) == 9
        (root / "a.py").write_text("zero\n" + OLD.replace("six", "6"))
        await poll()
        assert len(view.file.lines) == 10
        assert view.file.lines[view.line].text == text.text

        await pilot.press("m", "h", "m", "ctrl+s")
        assert workspace.all_marks()[0].comment == "hm"
        await pilot.press("space")
        assert workspace.reviewed(view.file)


async def test_empty_and_unreadable_files(workspace: LocalWorkspace, root: Path, git: Git) -> None:
    (root / "empty.py").write_text("")
    (root / "binary").write_bytes(b"\0")
    app = DiffmageApp(workspace)
    async with app.run_test(size=(65, 28)) as pilot:
        await pilot.press("tab")  # From the files into the code
        for keys in (["G"], ["b", "g", "l"]):
            await pilot.press(*keys)
            await pilot.pause()
            await pilot.press("j", "k", "G", "space", "m", "v", "y", "x", "enter", "e", "d")
            await pilot.press("right", "ctrl+d", "l")
        assert app.is_running


async def test_repository_without_files(workspace: LocalWorkspace) -> None:
    app = DiffmageApp(workspace)
    async with app.run_test(size=(65, 28)) as pilot:
        await pilot.press("tab")  # From the files into the code
        await pilot.press("escape", "j", "space", "m", "M", "q")
        assert app.is_running
