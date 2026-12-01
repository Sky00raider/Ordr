"""Mixed-commit split advisor and `strata split --stage <prefix>` handler."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path

from strata.classify import compute_split_groups
from strata.config import load_config
from strata.git import (
    get_repo_root,
    get_staged_files,
    get_staged_numstat,
    get_staged_status,
    get_unstaged_files,
    unstage_files,
)
from strata.types import WHACKIEST_PREFIXES, ClassificationResult, SplitGroup, StrataConfig


class SplitError(RuntimeError):
    """Raised when `strata split --stage` cannot safely unstage non-selected files."""


def format_split_comments(result: ClassificationResult) -> str:
    """Render executable `# strata:` split instructions for COMMIT_EDITMSG."""
    breakdown = ", ".join(f"{g.prefix} {round(g.percentage)}%" for g in result.groups)
    header = (
        f"# strata: primary={result.primary} ({result.source}, {result.confidence:.2f})"
        f" | mixed: {breakdown}"
    )
    lines = [
        header,
        "# strata: to split cleanly, abort (delete line above) and run:",
    ]
    for group in result.groups:
        lines.append(f"#   strata split --stage {shlex.quote(group.prefix)} && git commit")

    lines.append("# Or using plain git:")
    staged_all = [f for g in result.groups for f in g.files]
    for idx, group in enumerate(result.groups):
        if idx == 0:
            others = [shlex.quote(f) for f in staged_all if f not in group.files]
            if others:
                lines.append(f"#   git reset HEAD -- {' '.join(others)} && git commit")
        else:
            add_targets = " ".join(shlex.quote(f) for f in group.files)
            lines.append(f"#   git add -- {add_targets} && git commit")
    return "\n".join(lines)


def get_staged_split_groups(
    repo_root: Path,
    *,
    config: StrataConfig | None = None,
) -> tuple[list[SplitGroup], bool]:
    """Compute prefix split groups for currently staged files."""
    cfg = config if config is not None else load_config(repo_root)
    staged_files = get_staged_files(repo_root)
    if not staged_files:
        return [], False
    numstat = get_staged_numstat(repo_root)
    statuses = get_staged_status(repo_root)
    groups, is_mixed, _ = compute_split_groups(repo_root, staged_files, numstat, statuses, cfg)
    return groups, is_mixed


def stage_prefix_group(
    repo_root: Path,
    prefix: str,
    *,
    force: bool = False,
    config: StrataConfig | None = None,
) -> tuple[list[str], list[str]]:
    """Keep only `prefix` files staged by unstaging all other staged files."""
    if prefix not in WHACKIEST_PREFIXES:
        raise SplitError(
            f"Unknown prefix '{prefix}'. Expected one of: {', '.join(WHACKIEST_PREFIXES)}"
        )

    staged_files = get_staged_files(repo_root)
    if not staged_files:
        raise SplitError("No staged changes found.")

    groups, _ = get_staged_split_groups(repo_root, config=config)
    target = next((g for g in groups if g.prefix == prefix), None)
    if target is None:
        avail = ", ".join(g.prefix for g in groups) or "none"
        raise SplitError(f"No staged files belong to '{prefix}'. Available: {avail}")

    if not force:
        unstaged = set(get_unstaged_files(repo_root))
        partial = sorted(f for f in staged_files if f in unstaged)
        if partial:
            raise SplitError(
                "Partial-hunk unstaged edits detected on staged file(s): "
                f"{', '.join(partial)}. Commit/stash them or re-run with --force."
            )

    keep_set = set(target.files)
    to_unstage = [f for f in staged_files if f not in keep_set]
    unstage_files(repo_root, to_unstage)
    return sorted(target.files), sorted(to_unstage)


def cmd_split(argv: list[str]) -> int:
    """CLI handler for `strata split [--stage <prefix>] [--dry-run] [--force] [--json]`."""
    parser = argparse.ArgumentParser(prog="strata split")
    parser.add_argument("--stage", default="", help="Keep only this prefix group staged")
    parser.add_argument("--dry-run", action="store_true", help="Print split breakdown only")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Allow unstaging even if staged files have unstaged partial edits",
    )
    parser.add_argument("--json", action="store_true", help="Output split groups as JSON")
    args = parser.parse_args(argv)

    repo_root = get_repo_root()
    groups, is_mixed = get_staged_split_groups(repo_root)
    if not groups:
        print("strata: no staged changes to split.", file=sys.stderr)
        return 1

    if args.stage and not args.dry_run:
        try:
            kept, unstaged = stage_prefix_group(repo_root, args.stage, force=args.force)
        except SplitError as exc:
            print(f"strata split: {exc}", file=sys.stderr)
            return 1
        print(f"Kept staged ({args.stage}): {', '.join(kept)}")
        if unstaged:
            print(f"Unstaged ({len(unstaged)}): {', '.join(unstaged)}")
        print("Review and run `git commit` when ready.")
        return 0

    if args.json:
        print(
            json.dumps(
                {"is_mixed": is_mixed, "groups": [g.to_dict() for g in groups]},
                indent=2,
            )
        )
        return 0

    print(f"Staged change groups (mixed={is_mixed}):")
    for group in groups:
        print(f"  - {group.prefix}: {group.percentage:.1f}% ({', '.join(group.files)})")
    if len(groups) > 1:
        print("\nRun:")
        for group in groups:
            print(f"  strata split --stage {shlex.quote(group.prefix)} && git commit")
    return 0
