"""Pre-wired lazy CLI router for Strata v2 (Phase 0)."""

from __future__ import annotations

import argparse
import importlib
import sys
from collections.abc import Sequence

SUBCOMMANDS: dict[str, tuple[str, str]] = {
    "facts": ("strata.facts", "cmd_facts"),
    "audit": ("strata.audit", "cmd_audit"),
    "readme": ("strata.readme.cli_cmd", "cmd_readme"),
    "install-hook": ("strata.install", "cmd_install_hook"),
    "hook": ("strata.hooks", "cmd_hook"),
    "split": ("strata.split", "cmd_split"),
    "classify": ("strata.classify", "cmd_classify"),
}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="strata",
        description="Fact-verified commit classification and personalized README generation.",
    )
    parser.add_argument("command", choices=sorted(SUBCOMMANDS), help="Subcommand to run")
    parser.add_argument("args", nargs=argparse.REMAINDER, help="Subcommand arguments")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list or args_list[0] in ("-h", "--help"):
        build_parser().print_help()
        return 0
    cmd = args_list[0]
    if cmd not in SUBCOMMANDS:
        build_parser().print_usage(sys.stderr)
        print(f"strata: unknown subcommand {cmd!r}", file=sys.stderr)
        return 2
    module_name, func_name = SUBCOMMANDS[cmd]
    try:
        module = importlib.import_module(module_name)
        handler = getattr(module, func_name)
    except ModuleNotFoundError as exc:
        print(f"strata {cmd}: module not installed yet ({exc.name})", file=sys.stderr)
        return 2
    return int(handler(args_list[1:]) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
