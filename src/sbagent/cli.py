"""Command-line entry point: ``agent <command>``."""

from __future__ import annotations

import argparse
import logging
import sys

from . import __version__
from .config import Config, load_config
from .logging_setup import setup_logging

log = logging.getLogger("sbagent")


def _lazy(module: str, func: str):
    """Import command modules only when used (keeps `agent --help` fast)."""

    def run(cfg: Config, args: argparse.Namespace) -> int:
        import importlib

        return getattr(importlib.import_module(f"sbagent.commands.{module}"), func)(
            cfg, args
        )

    return run


COMMANDS = {
    "login": (
        "Log in to SilverBullet via OAuth (browser)",
        _lazy("connection", "cmd_login"),
    ),
    "check": ("Test the MCP and LLM connections", _lazy("connection", "cmd_check")),
    "tools": ("Dump the MCP tool list and schemas", _lazy("connection", "cmd_tools")),
    "call": (
        "Debug: call one MCP tool with JSON arguments",
        _lazy("connection", "cmd_call"),
    ),
    "setup": (
        "Install the agent's pages (rules, Lua commands)",
        _lazy("notes", "cmd_setup"),
    ),
    "map": ("Sync and print the note base map", _lazy("notes", "cmd_map")),
    "import": ("Import Markdown files", _lazy("notes", "cmd_import")),
    "fix": ("Fix spelling/grammar/formatting of a page", _lazy("notes", "cmd_fix")),
    "restore": ("Restore a page from a local backup", _lazy("notes", "cmd_restore")),
    "serve": ("Run the long-lived service", _lazy("notes", "cmd_serve")),
}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="agent", description="SilverBullet note agent")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument(
        "-c",
        "--config",
        help="path to config.yaml (default: $SBAGENT_CONFIG, ./config.yaml, /config/config.yaml)",
    )
    p.add_argument(
        "-n", "--dry-run", action="store_true", help="print diffs instead of writing"
    )
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = p.add_subparsers(dest="command", required=True, metavar="command")
    for name, (help_text, _) in COMMANDS.items():
        sp = sub.add_parser(name, help=help_text)
        if name == "login":
            sp.add_argument(
                "--force", action="store_true", help="discard existing tokens first"
            )
        elif name == "check":
            sp.add_argument("--only", choices=["all", "mcp", "llm"], default="all")
        elif name == "tools":
            sp.add_argument(
                "--out", help="write the JSON dump to this file (default: stdout)"
            )
        elif name == "call":
            sp.add_argument("tool", help="tool name, e.g. read")
            sp.add_argument(
                "arguments",
                nargs="?",
                default="",
                help='JSON, e.g. \'{"page": "index"}\'',
            )
            sp.add_argument(
                "--allow-write", action="store_true", help="permit write/edit/lua"
            )
        elif name == "setup":
            sp.add_argument(
                "--force", action="store_true", help="update the commands page"
            )
        elif name == "map":
            sp.add_argument("--no-llm", action="store_true", help="skip summaries")
            sp.add_argument(
                "--publish", action="store_true", help="write the map page once"
            )
        elif name == "import":
            sp.add_argument(
                "files",
                nargs="+",
                help="Markdown files or folders to import (originals are kept)",
            )
            sp.add_argument(
                "--folder",
                help="target folder, e.g. 'Test/' (default: the LLM chooses)",
            )
        elif name == "fix":
            sp.add_argument("page", help="page name, e.g. 'Test/My Note'")
        elif name == "restore":
            sp.add_argument(
                "page", nargs="?", help="page name (omit to list pages with backups)"
            )
            sp.add_argument(
                "--list", action="store_true", help="list the page's backups"
            )
            sp.add_argument(
                "--version-id", help="backup id to restore (default: latest)"
            )
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config(args.config)
    except Exception as exc:  # noqa: BLE001 - user-facing message
        print(f"Config error: {exc}", file=sys.stderr)
        return 1
    if args.dry_run:
        cfg.dry_run = True
    setup_logging("DEBUG" if args.verbose else cfg.logging.level, cfg.log_dir)
    _, handler = COMMANDS[args.command]
    try:
        return handler(cfg, args)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        log.debug("command failed", exc_info=True)
        print(f"Error: {exc}", file=sys.stderr)
        if not args.verbose:
            print("(run with -v for the full traceback)", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
