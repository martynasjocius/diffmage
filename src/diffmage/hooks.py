"""Agent hooks. A hook must never break a session, so every failure is silent.

Standard library only: the agent waits while this runs.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any

from diffmage.git import GitError, Repo
from diffmage.store import Session, Store

ASK = """\
diffmage is active and these changes have no explanation yet:
{places}
Explain them with the diffmage tools: call get_change, then put_explanations for each file, \
using what was discussed in this session. Leave trivial lines out; this \
request is made only once for each change. Do not change any code. Do not repeat the explanations \
or mention this request; just say in a few words that the explanations are in diffmage.{elsewhere}
Your diffmage session_id is {session}."""
ELSEWHERE = """
Absolute paths are in other repositories you edited: pass them to the tools as they are."""
ACTIVE = (
    "diffmage is now active for this session. Its diffmage session_id is {session}: pass it to "
    "the diffmage tools, get_marks included, to reach every repository you edit."
)
MAX_PLACES = 30
# Not worth an agent's time or the reader's. Other trivial lines are asked about once.
IMPORT = re.compile(r"\s*(import|from|use|using|require|#include|package)\b|\s*$")

Event = dict[str, Any]


def run(args: list[str]) -> None:
    """`args` is the kind of event, then optionally which agent it comes from."""
    try:
        event = json.load(sys.stdin)
        agent = args[1] if len(args) > 1 else "claude"
        handler = {"activation": activation, "stop": stop, "session": session}[args[0]]
        answer = handler(event, agent)
        if answer is not None:
            print(json.dumps(answer))
    except Exception as error:
        if os.environ.get("DIFFMAGE_DEBUG"):
            print(f"diffmage hook: {error!r}", file=sys.stderr)


def _open(event: Event, create: bool) -> tuple[Repo, Store] | None:
    folder = os.environ.get("CLAUDE_PROJECT_DIR") or event["cwd"]
    repo = Repo.find(Path(folder))
    store = Store.for_repo(repo, create)
    return None if store is None else (repo, store)


def _context(event: Event, text: str) -> Event:
    name = event["hook_event_name"]
    return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": text}}


def activation(event: Event, agent: str) -> Event | None:
    """After the activate or deactivate tool. Only a hook learns a Claude session's id."""
    is_on = event["tool_name"].endswith("__activate")
    opened = _open(event, create=is_on)
    if opened is None:
        return None
    repo, store = opened
    if not is_on:
        store.deactivate(event["session_id"])
        for other in others(repo, _transcript(event, store)):
            if (other_store := Store.for_repo(other, create=False)) is not None:
                other_store.deactivate(event["session_id"])
        return None
    store.activate(event["session_id"], agent, repo.root, event.get("transcript_path") or "")
    return _context(event, ACTIVE.format(session=event["session_id"]))


def session(event: Event, agent: str) -> Event | None:
    """Session start and end, so the reader knows whether an active agent is there."""
    from diffmage import config

    is_start = event["hook_event_name"] == "SessionStart"
    always = False
    if is_start and config.load().activate.always:
        repo = Repo.find(Path(os.environ.get("CLAUDE_PROJECT_DIR") or event["cwd"]))
        always = config.load().is_always_active(repo.root)
    opened = _open(event, create=always)
    if opened is None:
        return None
    repo, store = opened
    known = store.session(event["session_id"])
    if known is not None:
        store.set_live(event["session_id"], is_start)
        for other in others(repo, known.transcript):
            other_store = Store.for_repo(other, create=False)
            if other_store is not None and other_store.session(known.id) is not None:
                other_store.set_live(known.id, is_start)
        # Activation given by hand, or taken away, outlives a resume.
        return (
            _context(event, ACTIVE.format(session=known.id)) if known.active and is_start else None
        )
    if not always:
        return None
    store.activate(event["session_id"], agent, repo.root, event.get("transcript_path") or "")
    return _context(event, ACTIVE.format(session=event["session_id"]))


def stop(event: Event, agent: str) -> Event | None:
    """When a turn ends: ask once for explanations of changes that have none."""
    if event.get("stop_hook_active"):
        return None
    opened = _open(event, create=False)
    if opened is None:
        return None
    repo, store = opened
    known = store.session(event["session_id"])
    if known is None or not known.active:
        return None
    # Only now: most turns end in sessions that are not active, and should not wait for this.
    from diffmage import config

    if config.load(store.folder).explain.when != "turn-end":
        return None
    places = _unexplained(repo, store, known, "")
    elsewhere = ""
    for other, other_store, there in reach(repo, known):
        # The agent edited files there in this session, so it explains them there too.
        if found := _unexplained(other, other_store, there, other.root):
            places += found
            elsewhere = ELSEWHERE
    if not places:
        return None
    if len(places) > MAX_PLACES:
        places[MAX_PLACES:] = [f"- and {len(places) - MAX_PLACES} more"]
    reason = ASK.format(places="\n".join(places), session=known.id, elsewhere=elsewhere)
    if agent == "claude":
        # The same effect as blocking, without being shown as an error.
        return _context({**event, "hook_event_name": "Stop"}, reason)
    return {"decision": "block", "reason": reason}


def _unexplained(repo: Repo, store: Store, known: Session, root: Path | str) -> list[str]:
    """Changes in `repo` the agent was not yet asked about, named from `root` ("" for the
    repository the session started in, so its paths stay relative)."""
    from diffmage.anchors import digest
    from diffmage.model import LineKind
    from diffmage.workspace import LocalWorkspace

    places: list[str] = []
    asked: set[str] = set()
    for path, file in LocalWorkspace(repo, store).scan().changed.items():
        for start, end in file.unexplained():
            lines = file.lines[start : end + 1]
            added = [line.text for line in lines if line.kind is LineKind.ADDED]
            if all(IMPORT.match(text) for text in added):
                continue
            key = digest([path, *(line.text for line in lines)])
            asked.add(key)
            if key not in known.asked:
                name = f"{root}/{path}" if root else path
                places.append(f"- {name}:{file.place(start, end)}")
    if frozenset(asked) != known.asked:
        store.set_asked(known.id, frozenset(asked))
    return places


def reach(repo: Repo, known: Session) -> list[tuple[Repo, Store, Session]]:
    """The other repositories an active session reaches, each with its data and the session
    active there: activated now if it was not yet, so this holds whenever it is asked, not only
    after a turn ended. The caller has checked that the session is active in `repo`."""
    found: list[tuple[Repo, Store, Session]] = []
    for other in others(repo, known.transcript):
        store = Store.for_repo(other)
        if store is None:
            continue
        there = store.session(known.id)
        if there is None or not there.active:
            store.activate(known.id, known.agent, other.root, known.transcript)
            there = store.session(known.id)
        if there is not None:
            found.append((other, store, there))
    return found


def others(repo: Repo, transcript: str) -> list[Repo]:
    """The other repositories in which the agent edited files, by its own transcript. This is
    the only way a session reaches past the repository it started in: never by a path an
    agent names. Files a shell command changed are not seen."""
    from diffmage.transcript import edited_files

    found: dict[Path, Repo] = {}
    folders: set[Path] = set()
    for name in edited_files(transcript):
        folder = (repo.root / name).parent  # An absolute name stays as it is
        if folder in folders:
            continue
        folders.add(folder)
        try:
            other = Repo.find(folder)
        except (GitError, OSError):
            continue  # Gone since, or not in a repository
        if other.root != repo.root:
            found.setdefault(other.root, other)
    return list(found.values())


def _transcript(event: Event, store: Store) -> str:
    known = store.session(event["session_id"])
    return (known.transcript if known else "") or event.get("transcript_path") or ""
