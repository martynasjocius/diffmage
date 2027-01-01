"""User settings from ~/.config/diffmage/config.toml. Every value has a default.

A config.toml in a repository's data folder overrides them for that repository. Nothing is
read from the repository itself, because a repository is not the user.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, cast

CHOICES = {
    "detail": ("brief", "normal", "deep"),
    "granularity": ("function", "block", "fine"),
    "scope": ("changed", "context"),
    "when": ("turn-end", "on-request"),
    "comments": ("full", "one-line", "hidden"),
    "decrypt": ("none", "code"),
}
COLORS = tuple(
    prefix + name
    for prefix in ("", "bright_")
    for name in ("black", "red", "green", "yellow", "blue", "magenta", "cyan", "white")
)
KEYS = (
    *("down", "up", "right", "left", "half_page_down", "half_page_up", "top", "bottom"),
    *(
        "next_block",
        "previous_block",
        "next_unreviewed",
        "previous_unreviewed",
        "select",
        "reviewed",
        "toggle",
        "toggle_all",
    ),
    *("changes_only", "search", "search_next", "search_previous", "back", "learn"),
    *("mark", "marks", "copy", "files", "scan", "edit", "refresh", "commit", "push", "pull"),
    *("fetch", "compare", "compare_previous", "compare_next", "help"),
    *("panel", "quit", "review", "map", "zoom"),
)

RETIRED_KEYS = ("sources",)  # Actions that are gone: a setting for one is ignored, not an error


class ConfigError(Exception):
    """The settings file has a mistake. The message says where."""


@dataclass(frozen=True, slots=True)
class Explain:
    detail: str = "normal"
    what_lines: int = 1
    how_lines: int = 3
    why_lines: int = 3
    granularity: str = "block"
    scope: str = "changed"
    when: str = "turn-end"


@dataclass(frozen=True, slots=True)
class View:
    comments: str = "full"
    color: str = "magenta"
    wrap: bool = True


# Claude's own default model, as in the user's other sessions.
SUGGEST = (
    "claude -p --tools '' --strict-mcp-config --disable-slash-commands --no-session-persistence"
)


@dataclass(frozen=True, slots=True)
class Commit:
    # Reads a prompt on stdin and prints three commit messages. Empty: no suggestions.
    suggest: str = SUGGEST
    # Which git-crypt files that command may read decrypted. Of the others it gets only the name.
    decrypt: str = "none"
    # Seconds between fetches in the background, so ↓ in the top line stays current. 0: off.
    fetch_every: int = 20


@dataclass(frozen=True, slots=True)
class Review:
    # What a branch is compared with. Empty: origin's default branch, else main or master.
    base: str = ""


@dataclass(frozen=True, slots=True)
class Map:
    # Size: yellow over the first number of lines, red over the second
    function_lines: tuple[int, int] = (50, 100)
    file_lines: tuple[int, int] = (1000, 2000)
    # Coverage, in percent: red under the first, yellow under the second
    coverage: tuple[int, int] = (50, 90)


LIMITS = ("function_lines", "file_lines")  # Two growing line counts each


@dataclass(frozen=True, slots=True)
class Activate:
    always: tuple[str, ...] = ()  # Repositories whose sessions start activated.


@dataclass(frozen=True, slots=True)
class Config:
    explain: Explain = Explain()
    view: View = View()
    activate: Activate = Activate()
    commit: Commit = Commit()
    review: Review = Review()
    map: Map = Map()
    keys: dict[str, str] = field(default_factory=dict[str, str])

    def is_always_active(self, root: Path) -> bool:
        return any(Path(p).expanduser().resolve() == root.resolve() for p in self.activate.always)


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "diffmage" / "config.toml"


def load(folder: Path | None = None) -> Config:
    """User settings, then those of a repository's data folder."""
    result = _merge(Config(), config_path())
    return result if folder is None else _merge(result, folder / "config.toml")


def _merge(base: Config, path: Path) -> Config:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return base
    except (OSError, ValueError) as error:
        raise ConfigError(f"{path}: {error}") from error
    sections = {
        "explain": base.explain,
        "view": base.view,
        "activate": base.activate,
        "commit": base.commit,
        "review": base.review,
        "map": base.map,
    }
    for name, values in raw.items():
        if not isinstance(values, dict) or (name != "keys" and name not in sections):
            raise ConfigError(f"{path}: unknown section [{name}]")
        values = cast("dict[str, Any]", values)
        if name == "keys":
            base = replace(base, keys={**base.keys, **_keys(path, values)})
        else:
            base = replace(base, **{name: _section(path, name, values, sections[name])})
    return base


def _keys(path: Path, values: dict[str, Any]) -> dict[str, str]:
    values = {key: value for key, value in values.items() if key not in RETIRED_KEYS}
    for key, value in values.items():
        if key not in KEYS:
            raise ConfigError(f"{path}: keys.{key}: unknown action")
        if not isinstance(value, str) or not value:
            raise ConfigError(f"{path}: keys.{key}: must be text")
    return values


def _section(path: Path, name: str, values: dict[str, Any], current: Any) -> Any:
    known = {item.name for item in fields(current)}
    for key, value in values.items():
        where = f"{path}: {name}.{key}"
        if key not in known:
            raise ConfigError(f"{where}: unknown setting")
        if key == "always":
            items = cast("list[object]", value) if isinstance(value, list) else [None]
            if not all(isinstance(item, str) for item in items):
                raise ConfigError(f"{where}: must be a list of paths")
            values = {**values, key: tuple(items)}
            continue
        if key in LIMITS:
            values = {**values, key: _limits(where, value)}
            continue
        if key == "coverage":
            values = {**values, key: _percents(where, value)}
            continue
        if type(value) is not type(getattr(current, key)):
            raise ConfigError(f"{where}: wrong type")
        allowed = COLORS if key == "color" else CHOICES.get(key)
        if allowed and value not in allowed:
            raise ConfigError(f"{where}: must be one of {', '.join(allowed)}")
        if key == "fetch_every":
            if not 0 <= value <= 3600:
                raise ConfigError(f"{where}: must be from 0 (off) to 3600 seconds")
        elif type(value) is int and not 1 <= value <= 20:
            raise ConfigError(f"{where}: must be from 1 to 20")
    return replace(current, **values)


def _percents(where: str, value: object) -> tuple[int, int]:
    """Two percentages, the second larger: [50, 90]."""
    items = cast("list[object]", value) if isinstance(value, list) else []
    numbers = [item for item in items if type(item) is int and 0 < item <= 100]
    if len(items) != 2 or len(numbers) != 2 or numbers[0] >= numbers[1]:
        raise ConfigError(f"{where}: must be two growing percentages, such as [50, 90]")
    return numbers[0], numbers[1]


def _limits(where: str, value: object) -> tuple[int, int]:
    """Two line counts, the second larger: [50, 100]."""
    items = cast("list[object]", value) if isinstance(value, list) else []
    numbers = [item for item in items if type(item) is int and item > 0]
    if len(items) != 2 or len(numbers) != 2 or numbers[0] >= numbers[1]:
        raise ConfigError(f"{where}: must be two growing line counts, such as [50, 100]")
    return numbers[0], numbers[1]
