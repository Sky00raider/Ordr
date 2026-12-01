"""CLI entry point for `strata readme`."""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from strata.git import resolve_repo_root
from strata.readme.render import generate_readme


def _write_github_output(changed: bool, archetype: str, path: str = "README.md") -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with Path(out_path).open("a", encoding="utf-8") as handle:
        handle.write(f"changed={'true' if changed else 'false'}\n")
        handle.write(f"archetype={archetype}\n")
        handle.write(f"path={path}\n")


def cmd_readme(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="strata readme",
        description="Generate and fact-check personalized README sections.",
    )
    parser.add_argument("path", nargs="?", default=".", help="Path inside git repository")
    parser.add_argument(
        "--write", action="store_true", help="Write the updated README (see --output) to disk"
    )
    parser.add_argument(
        "--output",
        help="README file to generate, relative to the repo root "
        "(default: [readme] path in .strata.toml, else README.md)",
    )
    parser.add_argument("--pr-body", type=Path, help="Write Claim -> Proof PR body markdown")
    parser.add_argument(
        "--github-output",
        action="store_true",
        help="Write `changed` and `archetype` to $GITHUB_OUTPUT",
    )
    parser.add_argument(
        "--init",
        action="store_true",
        help="Re-insert missing archetype markers into an already-marked README",
    )
    args = parser.parse_args(list(argv or []))

    root = resolve_repo_root(Path(args.path))
    result = generate_readme(root, init=args.init, target=args.output)

    if args.write and result.changed:
        dest = (root / result.path).resolve()
        if not dest.is_relative_to(root.resolve()):
            print(
                f"strata readme: refusing to write outside the repo: {result.path}", file=sys.stderr
            )
            return 2
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_keeping_eol(dest, result.readme_text)
    elif not args.write:
        print(result.readme_text)

    if args.pr_body:
        args.pr_body.parent.mkdir(parents=True, exist_ok=True)
        args.pr_body.write_text(_lf(result.pr_body), encoding="utf-8", newline="\n")

    if args.github_output:
        _write_github_output(result.changed, result.archetype, result.path)
    return 0


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def write_keeping_eol(path: Path, text: str) -> None:
    """Write `text` with the line endings the file already had (LF if new).

    On Windows, git checks README.md out with CRLF. The text built from it keeps the `\\r`, and
    a plain write_text adds another, giving `\\r\\r\\n` on every line (found in the demo)."""
    eol = "\n"
    if path.is_file() and b"\r\n" in path.read_bytes():
        eol = "\r\n"
    path.write_text(_lf(text), encoding="utf-8", newline=eol)


if __name__ == "__main__":
    raise SystemExit(cmd_readme(sys.argv[1:]))
