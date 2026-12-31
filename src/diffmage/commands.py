"""The commands a person runs."""

from __future__ import annotations

import argparse
import shutil
from dataclasses import replace
from pathlib import Path

from diffmage import config, install, setup, store
from diffmage.git import GitError, Repo
from diffmage.store import Store
from diffmage.workspace import BranchWorkspace, LocalWorkspace, Workspace, open_commit


def run_command(args: list[str]) -> None:
    parser = _parser()
    options = parser.parse_args(args)
    try:
        match options.command:
            case "setup":
                setup.run(options.agent, options.remove)
            case "data":
                _show_data()
            case "forget":
                _forget(Path.cwd())
            case _:
                _read(options)
    except (GitError, config.ConfigError, setup.SetupError, ValueError) as error:
        parser.exit(1, f"diffmage: {error}\n")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="diffmage", description="Modern diff for controlled agentic engineering."
    )
    parser.add_argument("--comments", choices=config.CHOICES["comments"])
    parser.add_argument("--color", choices=config.COLORS, metavar="NAME", help="explanation colour")
    parser.add_argument("--sample", action="store_true", help="show invented data")
    parser.add_argument("--large", action="store_true", help="show an invented 10,000-line file")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.add_parser("browse", help="start in the tree of all files")
    review = commands.add_parser("review", help="read this branch as it would be merged")
    review.add_argument("base", nargs="?", default="", help="default: origin's main branch")
    pull = commands.add_parser("pr", help="read a GitHub pull request")
    pull.add_argument("number", type=int)
    show = commands.add_parser("show", help="read a commit with its explanations")
    show.add_argument("revision")
    agent = commands.add_parser("setup", help="connect an agent")
    agent.add_argument("agent", choices=["claude", "codex"])
    agent.add_argument("--remove", action="store_true", help="disconnect it")
    commands.add_parser("data", help="list what is stored")
    commands.add_parser("forget", help="delete what is stored about this repository")
    return parser


def _read(options: argparse.Namespace) -> None:
    install.offer_path()  # Run from a checkout: once, to put diffmage on the PATH
    install.offer()  # In the terminal, before the screen: an install lacking a new package
    workspace, settings = _open(options)

    from diffmage.app import DiffmageApp

    DiffmageApp(workspace, settings, browse=options.command == "browse").run()


def _open(options: argparse.Namespace) -> tuple[Workspace, config.Config]:
    folder: Path | None = None
    workspace: Workspace
    if options.sample or options.large:
        from diffmage.sample import large_workspace, sample_workspace

        workspace = large_workspace() if options.large else sample_workspace()
    else:
        repo = Repo.find(Path.cwd())
        _offer_moved(repo)
        data = Store.for_repo(repo)
        assert data is not None
        folder = data.folder
        if options.command == "pr":
            from diffmage.pull_request import fetch

            print(f"Fetching pull request {options.number}…")
            workspace = fetch(repo, data, options.number)
        elif options.command == "show":
            workspace = open_commit(repo, data, options.revision)
        else:
            workspace = LocalWorkspace(repo, data)
    settings = config.load(folder)
    if options.command == "review" and isinstance(workspace, LocalWorkspace):
        base = options.base or settings.review.base or workspace.repo.default_base()
        if not base:
            raise ValueError("No main or master branch: name one, as in diffmage review develop")
        workspace = BranchWorkspace(workspace.repo, workspace.store, base)
        settings = replace(settings, review=replace(settings.review, base=base))
    view = settings.view
    shown = config.View(options.comments or view.comments, options.color or view.color, view.wrap)
    return workspace, replace(settings, view=shown)


def _offer_moved(repo: Repo) -> None:
    entry = store.moved_from(repo)
    if entry is None:
        return
    print(f"This looks like the repository that was at {entry.location}")
    if _yes("Use its marks and explanations here?"):
        store.write_entry(entry.folder, repo)


def _show_data() -> None:
    known = store.entries()
    print(f"{store.data_home()}: {len(known)} repositories")
    for entry in known:
        counts = Store(entry.folder / "review.db").counts()
        text = ", ".join(f"{count} {name}" for name, count in counts.items() if count)
        print(f"\n{entry.location}\n  {entry.folder}\n  {text or 'nothing yet'}")


def _forget(start: Path) -> None:
    data = Store.for_repo(Repo.find(start), create=False)
    if data is None:
        print("Nothing is stored about this repository.")
        return
    counts = data.counts()
    print(", ".join(f"{count} {name}" for name, count in counts.items()))
    if _yes(f"Delete {data.folder}?"):
        shutil.rmtree(data.folder)
        print("Deleted.")


def _yes(question: str) -> bool:
    try:
        return input(f"{question} [y/N] ").strip().lower() in {"y", "yes"}
    except (EOFError, KeyboardInterrupt):
        return False
