"""Command-line entry point for Mini Cochise."""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .tasks import ManifestError, load_tasks

SUBCOMMANDS = (
    ("list-tasks", "List tasks in tasks/manifest.json"),
    ("plan", "Ask the planner for the next task spec"),
    ("run", "Run one task"),
    ("replay", "Replay a run log"),
    ("analyze", "Analyze run logs"),
    ("serve", "Serve the local web API"),
    ("eval", "Run evaluation"),
)


def _not_implemented(args: argparse.Namespace) -> int:
    print(f"{args.name}: not implemented")
    return 0


def _list_tasks(args: argparse.Namespace) -> int:
    try:
        tasks = load_tasks()
    except ManifestError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for task in tasks:
        print(f"{task.id}\t{task.difficulty}\t{task.title}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mini-cochise",
        description="Mini Cochise: a lightweight, observable planning-and-execution agent.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="command")
    for name, help_text in SUBCOMMANDS:
        sub = subparsers.add_parser(name, help=help_text)
        handler = _list_tasks if name == "list-tasks" else _not_implemented
        sub.set_defaults(func=handler, name=name)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help()
        return 0
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
