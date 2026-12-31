"""The top line and help's credits: the tabs, the branch and how far it is from its upstream,
the version at the right end, and the hat beside who made diffmage. Text only, from what it is
given; the app decides when to draw it.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, metadata

from rich.text import Text

from diffmage.git import Tracking
from diffmage.install import checkout_project
from diffmage.keys import help_keys as keycap_help
from diffmage.keys import keycap
from diffmage.text import sanitize


@dataclass(frozen=True, slots=True)
class About:
    version: str = ""
    author: str = ""
    homepage: str = ""


def _about() -> About:
    """Version, author and homepage, all from pyproject.toml: one place to change them.

    Run from a checkout, the file itself is read: an editable install keeps the metadata of the
    day it was installed, so a later version or author would not show. Otherwise the installed
    package's metadata, made from the same file.
    """
    project = checkout_project()
    if project:
        authors = [a["name"] for a in project.get("authors", []) if "name" in a]
        homepage = project.get("urls", {}).get("Homepage", "")
        return About(project.get("version", ""), ", ".join(authors), homepage)
    try:
        meta = metadata("diffmage")
    except PackageNotFoundError:
        return About()
    urls = dict(u.split(", ", 1) for u in meta.get_all("Project-URL") or [] if ", " in u)
    return About(meta.get("Version") or "", meta.get("Author") or "", urls.get("Homepage", ""))


ABOUT = _about()
VERSION = ABOUT.version


KEY_COLUMN = 18  # Where HELP's descriptions start in its text
KEYS_DRAWN = 24  # And on the screen, after the keycaps


def help_keys(help: str) -> Text:
    return keycap_help(help, KEY_COLUMN, KEYS_DRAWN)


MARK = ("    ▄█▀ ✦", "  ▄████▄", " ▀▀▀▀▀▀▀▀")  # A mage's hat, beside the credits
MARK_WIDTH = 13
MARK_STYLE = "magenta"
STAR_STYLE = "yellow"
STARS = ("✦", "✧")  # The star twinkles: filled, then hollow, every two seconds


def credits_text(star: str = STARS[0]) -> Text:
    """What is running, who made it and where to find them: help's first lines, beside the hat.
    The name is bright and the version quiet, as Claude Code shows its own. The licence is left
    to the LICENSE file."""
    name = (
        Text().append("diffmage", "bold").append(f" {VERSION}" if VERSION else "", "bright_black")
    )
    who = " · ".join(filter(None, (ABOUT.author and f"by {ABOUT.author}", ABOUT.homepage)))
    lines = [name, Text(who, "bright_black")]
    text = Text()
    for i, row in enumerate(MARK):  # The two lines beside its top two rows
        hat, has_star, rest = row.partition("✦")
        text.append("\n" if i else "").append(hat, MARK_STYLE)
        text.append(star if has_star else "", STAR_STYLE)
        text.append(rest + " " * (MARK_WIDTH - len(row))).append_text(
            lines[i] if i < len(lines) else Text()
        )
    text.rstrip()  # The hat's last row has no line beside it
    return text


MAX_BRANCH = 40  # Characters of a branch name in the top line; 20 cut real names short


def tracking_label(tracking: Tracking, short: bool = False) -> Text:
    """The branch, ↑ commits to push and ↓ commits to pull, or ✓ when even with its upstream.
    short: without "no upstream", for a branch under review, where the room is needed."""
    branch = sanitize(tracking.branch) or "detached"
    shown = branch[:MAX_BRANCH] + "…" if len(branch) > MAX_BRANCH + 1 else branch
    label = Text(f"  {shown}", "cyan")
    if tracking.ahead is None or tracking.behind is None:
        return label if short else label.append(" no upstream", "dim")
    if not tracking.ahead and not tracking.behind:
        return label.append(" ✓", "green")
    if tracking.ahead:
        label.append(f" ↑{tracking.ahead}", "bold yellow")  # Green is the agent's, as in ● claude
    if tracking.behind:
        label.append(f" ↓{tracking.behind}", "bold yellow")
    return label


TABS = ("Review", "Map")  # The reader's two tabs, first on the top line; 1 and 2 switch
TABS_END = " │ "  # Between the tabs and the status, so they do not read as one run
TAB_STYLE = "bold bright_yellow"  # As the border of the pane with the keys


def tabs_label(on_map: bool, busy: str = "") -> Text:
    """Both tabs, each after its key (1, 2), the one in use lit and the other grey, so there is
    always a sign of the other and of how to get there. `busy` is a spinner frame after Map
    while its tests run, seen from Review too."""
    text = Text()
    for i, name in enumerate(TABS):
        text.append("  " if i else "").append_text(keycap(str(i + 1))).append(" ")
        text.append(name, TAB_STYLE if (i == 1) == on_map else "bright_black")
    if busy:
        text.append(f" {busy}", TAB_STYLE)
    return text


def header_end(used: int, width: int) -> Text:
    """The version at the right end of the top line, shortened, then left out where there is no
    room for it: the tabs and the status come first."""
    labels = (f"diffmage {VERSION}", f"v{VERSION}") if VERSION else ()
    for label in labels:
        room = width - used - len(label)
        if room >= 2:
            return Text(" " * room).append(label, "bright_black")
    return Text()
