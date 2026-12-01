"""Git hook installer and uninstaller with Windows/Git Bash POSIX-path support."""

from __future__ import annotations

import argparse
import os
import stat
import sys
from pathlib import Path

from strata.git import get_repo_root, run_git

_MANAGED_MARKER = "# managed-by: strata"
_HOOK_NAMES = ("prepare-commit-msg", "commit-msg")


def _resolve_hooks_dir(repo_root: Path) -> Path:
    proc = run_git(repo_root, "rev-parse", "--git-path", "hooks", check=True)
    raw = Path(proc.stdout.strip())
    return raw if raw.is_absolute() else (repo_root / raw).resolve()


def _render_shim(hook_name: str, python_exe: str) -> str:
    # Git for Windows runs hooks in sh, which wants forward slashes. Path.as_posix() only does
    # this on Windows, so replace them directly (same result on every OS).
    posix_python = python_exe.replace("\\", "/")
    return f'#!/bin/sh\n{_MANAGED_MARKER}\n"{posix_python}" -m strata.cli hook {hook_name} "$@"\n'


def _make_executable(path: Path) -> None:
    if os.name != "nt":
        current = path.stat().st_mode
        path.chmod(current | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def install_hooks(
    repo_root: Path,
    *,
    uninstall: bool = False,
    python_exe: str | None = None,
) -> dict[str, str]:
    """Install or uninstall Strata Git hooks with automatic `.strata-bak` backups."""
    hooks_dir = _resolve_hooks_dir(repo_root)
    hooks_dir.mkdir(parents=True, exist_ok=True)
    exe = python_exe or sys.executable
    status: dict[str, str] = {}

    for hook_name in _HOOK_NAMES:
        target = hooks_dir / hook_name
        backup = hooks_dir / f"{hook_name}.strata-bak"

        if uninstall:
            if target.is_file() and _MANAGED_MARKER in target.read_text(
                encoding="utf-8", errors="replace"
            ):
                target.unlink()
                if backup.is_file():
                    backup.replace(target)
                    status[hook_name] = "restored-backup"
                else:
                    status[hook_name] = "removed"
            else:
                status[hook_name] = "not-managed"
            continue

        if target.is_file():
            existing = target.read_text(encoding="utf-8", errors="replace")
            if _MANAGED_MARKER not in existing and not backup.exists():
                target.replace(backup)
                status[hook_name] = "installed-with-backup"
            else:
                status[hook_name] = "updated"
        else:
            status[hook_name] = "installed"

        target.write_text(_render_shim(hook_name, exe), encoding="utf-8", newline="\n")
        _make_executable(target)

    return status


def cmd_install_hook(argv: list[str]) -> int:
    """CLI handler for `strata install-hook [--uninstall]`."""
    parser = argparse.ArgumentParser(prog="strata install-hook")
    parser.add_argument(
        "--uninstall",
        action="store_true",
        help="Remove Strata hooks and restore any `.strata-bak` backups",
    )
    args = parser.parse_args(argv)

    repo_root = get_repo_root()
    results = install_hooks(repo_root, uninstall=args.uninstall)
    for name, action in results.items():
        print(f"strata: {name} -> {action}")
    return 0
