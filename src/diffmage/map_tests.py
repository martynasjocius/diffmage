"""How to run a project's tests for a coverage report: its stack, the command, and which of the
tools that needs are installed. Only ever run after the user said yes to the exact command.

The report is written into diffmage's own folder for the repository, never into the repository:
nothing is written there but what the user does. The tests themselves may still write what they
always write (`.venv`, `target/`, caches), as they would when the user runs them.

A stack is recognised only from files that say so (a lock file, a dependency, a manifest), and a
tool counts as installed only when it is found on disk or on PATH. Nothing is installed: what is
missing is said, with the command that installs it.
"""

from __future__ import annotations

import json
import shutil
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

Which = Callable[[str], str | None]  # shutil.which, or a stand-in in tests

UNKNOWN = "no test setup diffmage knows: Python (uv or .venv), Jest, Vitest or Rust"


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    found: bool
    install: str = ""  # The command that installs it, said when it is missing


@dataclass(frozen=True, slots=True)
class Plan:
    stack: str  # "Python · pytest · uv", as said in the question
    command: tuple[str, ...]
    report: Path  # The file the command writes
    tools: tuple[Tool, ...]
    env: dict[str, str] = field(default_factory=dict[str, str])
    note: str = ""  # Anything to know before saying yes

    @property
    def is_ready(self) -> bool:
        return all(tool.found for tool in self.tools)

    @property
    def missing(self) -> list[Tool]:
        return [tool for tool in self.tools if not tool.found]


class Unsupported(Exception):
    """A stack is recognised, but diffmage cannot get a report from it yet."""


def plan(root: Path, out: Path, which: Which = shutil.which) -> Plan | None:
    """How to get a report for this repository into `out`, or None when nothing says how.
    Raises Unsupported for a stack that is recognised but not handled."""
    if (root / "pyproject.toml").is_file() or (root / "setup.py").is_file():
        return _python(root, out, which)
    if (root / "package.json").is_file():
        return _javascript(root, out)
    if (root / "Cargo.toml").is_file():
        return _rust(out, which)
    if (root / "go.mod").is_file():
        raise Unsupported("Go writes its own coverage format, which diffmage cannot read yet")
    return None


def _python(root: Path, out: Path, which: Which) -> Plan | None:
    if not _uses_pytest(root):
        return None
    report = out / "coverage.xml"
    flags = ("-q", "-p", "no:cacheprovider", "--cov", f"--cov-report=xml:{report}")
    env = {"COVERAGE_FILE": str(out / ".coverage"), "PYTHONDONTWRITEBYTECODE": "1"}
    if (root / "uv.lock").is_file():
        uv = Tool("uv", which("uv") is not None, "see https://docs.astral.sh/uv/")
        return Plan(
            "Python · pytest · uv",
            ("uv", "run", "--with", "pytest-cov", "pytest", *flags),
            report,
            (uv,),
            env,
            "uv fetches pytest-cov for this run only; the project is not changed",
        )
    python = root / ".venv" / "bin" / "python"
    if not python.is_file():
        return Plan(
            "Python · pytest",
            (str(python), "-m", "pytest", *flags),
            report,
            (Tool(".venv", False, "python -m venv .venv, then install the project into it"),),
            env,
        )
    has_cov = any(root.glob(".venv/lib/python*/site-packages/pytest_cov"))
    tools = (
        Tool(".venv", True),
        Tool("pytest-cov", has_cov, ".venv/bin/python -m pip install pytest-cov"),
    )
    return Plan(
        "Python · pytest · .venv", (str(python), "-m", "pytest", *flags), report, tools, env
    )


def _uses_pytest(root: Path) -> bool:
    """Said by the project: pytest in its settings or dependencies, or a conftest.py."""
    if (root / "conftest.py").is_file() or (root / "tests" / "conftest.py").is_file():
        return True
    if (root / "pytest.ini").is_file():
        return True
    try:
        text = (root / "pyproject.toml").read_text(encoding="utf-8")
        tomllib.loads(text)
    except (OSError, tomllib.TOMLDecodeError):
        return False
    return "pytest" in text


def _javascript(root: Path, out: Path) -> Plan | None:
    try:
        package = json.loads((root / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(package, dict):
        return None
    names: set[str] = set()
    for key in ("dependencies", "devDependencies"):
        section = package.get(key)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        if isinstance(section, dict):
            names.update(str(name) for name in section)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
    add = _add_command(root)
    binary = root / "node_modules" / ".bin"
    report = out / "lcov.info"
    if "vitest" in names:
        providers = ("@vitest/coverage-v8", "@vitest/coverage-istanbul")
        has_provider = any((root / "node_modules" / p).is_dir() for p in providers)
        tools = (
            Tool("vitest", (binary / "vitest").is_file(), f"{add} vitest"),
            Tool("@vitest/coverage-v8", has_provider, f"{add} @vitest/coverage-v8"),
        )
        command = (
            str(binary / "vitest"),
            "run",
            "--coverage.enabled",
            "--coverage.reporter=lcov",
            f"--coverage.reportsDirectory={out}",
        )
        return Plan("JavaScript · Vitest", command, report, tools)
    if "jest" in names:
        tools = (Tool("jest", (binary / "jest").is_file(), f"{add} jest"),)
        command = (
            str(binary / "jest"),
            "--coverage",
            "--coverageReporters=lcov",
            f"--coverageDirectory={out}",
        )
        return Plan("JavaScript · Jest", command, report, tools)
    return None


def _add_command(root: Path) -> str:
    """How this project adds a development dependency, by its lock file."""
    if (root / "pnpm-lock.yaml").is_file():
        return "pnpm add -D"
    if (root / "yarn.lock").is_file():
        return "yarn add -D"
    if (root / "bun.lockb").is_file() or (root / "bun.lock").is_file():
        return "bun add -d"
    return "npm install -D"


def _rust(out: Path, which: Which) -> Plan:
    report = out / "lcov.info"
    tools = (
        Tool("cargo", which("cargo") is not None, "see https://rustup.rs"),
        Tool("cargo-llvm-cov", which("cargo-llvm-cov") is not None, "cargo install cargo-llvm-cov"),
    )
    command = ("cargo", "llvm-cov", "--lcov", "--output-path", str(report))
    return Plan("Rust · cargo-llvm-cov", command, report, tools)
