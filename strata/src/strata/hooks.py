"""Git hook handlers (`prepare-commit-msg` and `commit-msg`) with silent-commit & secret safety."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

from strata.classify import classify_staged
from strata.config import load_config
from strata.git import get_git_var, get_repo_root, get_staged_files, normalize_git_path
from strata.rules import classify_files_by_rules, match_glob
from strata.secrets import scan_phone_warnings, scan_staged_secrets
from strata.split import format_split_comments
from strata.types import WHACKIEST_PREFIXES

_FORMAT_RE = re.compile(rf"^({'|'.join(WHACKIEST_PREFIXES)}): .+")


def _is_non_interactive(repo_root: Path) -> bool:
    if os.environ.get("STRATA_NON_INTERACTIVE") == "1":
        return True
    if os.environ.get("CI", "").lower() == "true":
        return True
    editor = (get_git_var(repo_root, "GIT_EDITOR") or "").strip()
    if editor in {"true", ":", "/bin/true", "/usr/bin/true"}:
        return True
    return False


def prepare_commit_msg(
    msg_file: Path,
    source: str = "",
    sha: str = "",
    *,
    repo_root: Path | None = None,
    non_interactive: bool | None = None,
) -> int:
    """Populate COMMIT_EDITMSG safely before the interactive editor opens."""
    del sha  # reserved for Git hook positional signature
    if source in {"message", "merge", "squash", "commit"}:
        return 0

    try:
        root = repo_root if repo_root is not None else get_repo_root()
        staged_files = get_staged_files(root)
        if not staged_files:
            return 0

        existing = (
            msg_file.read_text(encoding="utf-8", errors="replace") if msg_file.is_file() else ""
        )
        # Respect any pre-existing uncommented text
        has_msg = any(
            line.strip() and not line.lstrip().startswith("#") for line in existing.splitlines()
        )
        if has_msg:
            return 0

        result = classify_staged(root)
        silent_risk = non_interactive if non_interactive is not None else _is_non_interactive(root)

        meta_lines = [
            f"# strata: primary={result.primary} ({result.source}, {result.confidence:.2f})",
        ]
        if result.confidence < 0.45:
            meta_lines.append("# strata: [LOW CONFIDENCE] please verify prefix before saving")
        if result.reasons:
            meta_lines.append(f"# strata: evidence: {'; '.join(result.reasons[:2])}")
        if result.redacted_secrets:
            meta_lines.append(
                "# strata: warning: secret-like values redacted before LLM call "
                f"({', '.join(result.redacted_secrets)})"
            )

        if result.is_mixed:
            comment_block = format_split_comments(result)
        else:
            comment_block = "\n".join(meta_lines)

        if silent_risk:
            suggestion = (
                f"# strata suggested (non-interactive mode; uncomment to approve):\n"
                f"# {result.commit_line}\n"
                f"{comment_block}\n"
            )
            msg_file.write_text(suggestion + existing, encoding="utf-8")
            return 0

        header = f"{result.commit_line}\n\n{comment_block}\n"
        if existing and not existing.startswith("\n"):
            header += "\n"
        msg_file.write_text(header + existing, encoding="utf-8")
        return 0
    except Exception as exc:
        print(f"strata prepare-commit-msg warning: {exc}", file=sys.stderr)
        return 0


def _extract_subject(raw_msg: str) -> str:
    for line in raw_msg.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return stripped
    return ""


def commit_msg(
    msg_file: Path,
    *,
    repo_root: Path | None = None,
    strict: bool | None = None,
) -> int:
    """Validate secrets (hard block), prefix format, intent match, and repo warnings.

    Only a found secret (or strict-mode warning) blocks. A crash inside Strata never blocks
    a commit: it prints one warning and lets the commit through."""
    try:
        return _commit_msg(msg_file, repo_root=repo_root, strict=strict)
    except Exception as exc:
        print(f"strata commit-msg warning: check skipped ({exc})", file=sys.stderr)
        return 0


def _commit_msg(
    msg_file: Path,
    *,
    repo_root: Path | None,
    strict: bool | None,
) -> int:
    root = repo_root if repo_root is not None else get_repo_root()
    staged_files = get_staged_files(root)

    # 1. High-confidence secrets & .env files ALWAYS hard-block. Scanned before the config is
    # read, so a broken .strata.toml can never let a secret through.
    secret_findings = scan_staged_secrets(root, staged_files)
    if secret_findings:
        print("strata: COMMIT BLOCKED — sensitive secret or file staged:", file=sys.stderr)
        for finding in secret_findings:
            loc = f"{finding.file_path}:{finding.line_no}" if finding.line_no else finding.file_path
            print(f"  - [{finding.kind}] {loc} -> {finding.masked_preview}", file=sys.stderr)
        return 1

    cfg = load_config(root)
    is_strict = strict if strict is not None else cfg.hooks.strict

    raw_msg = msg_file.read_text(encoding="utf-8", errors="replace") if msg_file.is_file() else ""
    subject = _extract_subject(raw_msg)
    if not subject:
        return 0

    warnings: list[str] = []

    # 2. wHACKiest format check
    typed_prefix: str | None = None
    if not _FORMAT_RE.match(subject):
        warnings.append(
            "commit message should follow '<prefix>: <description>' "
            f"({', '.join(WHACKIEST_PREFIXES)})"
        )
    else:
        typed_prefix = subject.split(":", 1)[0]

    # 3. Intent mismatch check against deterministic rules
    locked_prefix = classify_files_by_rules(staged_files, cfg)
    if typed_prefix and locked_prefix and typed_prefix != locked_prefix:
        warnings.append(
            f"intent mismatch: typed '{typed_prefix}:', but staged files deterministically "
            f"match '{locked_prefix}:'"
        )

    if warnings:
        for warn in warnings:
            print(f"strata warning: {warn}", file=sys.stderr)
        if is_strict:
            return 1

    # 4. Protected paths & phone-like numbers (always warn only)
    if cfg.hooks.protected:
        for path in staged_files:
            norm = normalize_git_path(path)
            is_protected = any(
                match_glob(norm, pat) or norm == normalize_git_path(pat)
                for pat in cfg.hooks.protected
            )
            if is_protected:
                print(f"strata warning: protected path modified: {norm}", file=sys.stderr)

    for phone_warn in scan_phone_warnings(root, staged_files):
        print(f"strata warning: {phone_warn}", file=sys.stderr)

    return 0


def cmd_hook(argv: list[str]) -> int:
    """CLI handler for `strata hook <prepare-commit-msg|commit-msg> ...`."""
    if not argv:
        print("usage: strata hook <prepare-commit-msg|commit-msg> <args>", file=sys.stderr)
        return 2

    hook_name, rest = argv[0], argv[1:]
    if hook_name == "prepare-commit-msg":
        if not rest:
            print("strata hook prepare-commit-msg: missing msg_file", file=sys.stderr)
            return 0
        msg_file = Path(rest[0])
        source = rest[1] if len(rest) > 1 else ""
        sha = rest[2] if len(rest) > 2 else ""
        return prepare_commit_msg(msg_file, source=source, sha=sha)

    if hook_name == "commit-msg":
        if not rest:
            print("strata hook commit-msg: missing msg_file", file=sys.stderr)
            return 2
        return commit_msg(Path(rest[0]))

    print(f"strata hook: unknown hook '{hook_name}'", file=sys.stderr)
    return 2
