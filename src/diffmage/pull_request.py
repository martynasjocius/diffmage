"""Fetching a GitHub pull request through the user's own `gh` and `git`.

The working tree, the index and the branches are not touched. The commits go to a private
ref, refs/diffmage/pr/N, so that Git keeps them.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass

from diffmage.git import GitError, Repo
from diffmage.store import Store
from diffmage.workspace import RevisionWorkspace


@dataclass(frozen=True, slots=True)
class PullRequest:
    number: int
    title: str
    base_branch: str
    head: str
    url: str


def fetch(repo: Repo, store: Store, number: int) -> RevisionWorkspace:
    pull = _describe(repo, number)
    remote = _remote_of(repo, pull.url)
    ref, base_ref = f"refs/diffmage/pr/{number}", f"refs/diffmage/pr/{number}-base"
    repo.git(
        "fetch",
        "--quiet",
        "--no-tags",
        "--no-write-fetch-head",
        "--no-recurse-submodules",
        remote,
        f"+refs/pull/{number}/head:{ref}",
        f"+refs/heads/{pull.base_branch}:{base_ref}",
        writes=True,
    )
    return open_fetched(repo, store, number, pull.title)


def open_fetched(repo: Repo, store: Store, number: int, title: str = "") -> RevisionWorkspace:
    """A pull request as it was last fetched."""
    ref = f"refs/diffmage/pr/{number}"
    try:
        head = repo.git("rev-parse", "--verify", "--quiet", ref).decode().strip()
        base = repo.git("merge-base", f"{ref}-base", ref).decode().strip()
    except GitError as error:
        raise GitError(f"Open it first with: diffmage pr {number}") from error
    name = f"PR {number} {title}".strip()
    return RevisionWorkspace(repo, store, base, head, f"pr:{number}", name)


def _describe(repo: Repo, number: int) -> PullRequest:
    command = ["gh", "pr", "view", str(number), "--json", "number,title,baseRefName,headRefOid,url"]
    try:
        done = subprocess.run(
            command, cwd=repo.root, capture_output=True, check=True, stdin=subprocess.DEVNULL
        )
        raw = json.loads(done.stdout)
        return PullRequest(
            raw["number"], raw["title"], raw["baseRefName"], raw["headRefOid"], raw["url"]
        )
    except FileNotFoundError as error:
        raise GitError("Pull requests need the GitHub CLI: https://cli.github.com") from error
    except subprocess.CalledProcessError as error:
        raise GitError(error.stderr.decode("utf-8", "replace").strip()) from error
    except (ValueError, KeyError) as error:
        raise GitError("Unexpected answer from gh") from error


def _remote_of(repo: Repo, url: str) -> str:
    """The remote that hosts a pull request. A fork's remote has other requests."""
    wanted = re.fullmatch(r"https://([^/]+)/([^/]+/[^/]+)/pull/\d+", url)
    if wanted is None:
        raise GitError("Unexpected pull request address")
    host, name = wanted[1], wanted[2].casefold()
    for remote in repo.git("remote").decode().split():
        address = repo.git("remote", "get-url", remote).decode().strip().removesuffix(".git")
        tail = address.casefold().replace(":", "/")
        if tail.endswith(f"/{name}") and host in address:
            return remote
    raise GitError(f"No Git remote points to {host}/{wanted[2]}")
