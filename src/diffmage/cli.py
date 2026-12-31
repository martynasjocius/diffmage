"""Command line entry point. Each command imports only what it needs, because agents
wait for hooks and the MCP library is slow to load."""

from __future__ import annotations

import sys


def main() -> None:
    if sys.argv[1:2] == ["hook"]:
        from diffmage.hooks import run

        run(sys.argv[2:])
        return
    if sys.argv[1:2] == ["mcp"]:
        from diffmage.mcp_server import serve

        serve()
        return

    from diffmage.commands import run_command

    run_command(sys.argv[1:])
