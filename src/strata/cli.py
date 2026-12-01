"""Top-level CLI router for Strata subcommands."""

from __future__ import annotations

import importlib
import sys


def _dispatch(module_name: str, func_name: str, argv: list[str]) -> int:
    try:
        mod = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:
        print(
            f"strata: command module '{module_name}' is not available on this branch ({exc}).",
            file=sys.stderr,
        )
        return 2
    fn = getattr(mod, func_name)
    return int(fn(argv))


def _print_help() -> None:
    print(
        "usage: strata <command> [args]\n\n"
        "commands:\n"
        "  install-hook   Install or uninstall Strata Git hooks\n"
        "  hook           Run internal Git hook handlers (prepare-commit-msg, commit-msg)\n"
        "  classify       Classify staged changes and print suggestion/JSON\n"
        "  split          Inspect or stage one prefix group from mixed staged changes\n"
        "  facts          Extract deterministic RepoFacts (Track A)\n"
        "  audit          Run README Trust & Drift audit (Track A)\n"
        "  readme         Generate and verify README sections (Track A)\n"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help"}:
        _print_help()
        return 0

    cmd, rest = args[0], args[1:]
    routes = {
        "install-hook": ("strata.install", "cmd_install_hook"),
        "hook": ("strata.hooks", "cmd_hook"),
        "split": ("strata.split", "cmd_split"),
        "classify": ("strata.classify", "cmd_classify"),
        "facts": ("strata.facts", "cmd_facts"),
        "audit": ("strata.audit", "cmd_audit"),
        "readme": ("strata.readme.cli_cmd", "cmd_readme"),
    }
    target = routes.get(cmd)
    if target is None:
        print(f"strata: unknown command '{cmd}'", file=sys.stderr)
        _print_help()
        return 2
    return _dispatch(target[0], target[1], rest)


if __name__ == "__main__":
    raise SystemExit(main())
