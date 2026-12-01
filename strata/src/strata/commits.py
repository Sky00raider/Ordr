"""Parse wHACKiest-prefixed commit history from git log (Innovation #1)."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from strata.git import GitError, has_head, run_git
from strata.types import WHACK_PREFIXES, CommitRecord

_PREFIX_RE = re.compile(
    rf"^({'|'.join(WHACK_PREFIXES)})\s*:\s*(.+)$",
    re.IGNORECASE,
)


def parse_commit_prefix(subject: str) -> tuple[str | None, str]:
    """Return `(normalized_prefix, clean_subject)` for a commit subject."""
    match = _PREFIX_RE.match(subject.strip())
    if not match:
        return None, subject.strip()
    return match.group(1).lower(), match.group(2).strip()


def parse_commits(
    repo: Path,
    *,
    limit: int = 30,
) -> tuple[dict[str, int], list[CommitRecord]]:
    """Read up to `limit` recent commits from `repo` and parse wHACKiest prefixes."""
    if limit <= 0 or not has_head(repo):
        return {}, []
    try:
        proc = run_git(
            repo,
            "log",
            f"-n{limit}",
            "--name-only",
            "--format=COMMIT|%h|%ad|%s",
            "--date=short",
            timeout=20.0,
        )
    except GitError:
        return {}, []

    records: list[CommitRecord] = []
    current: CommitRecord | None = None
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("COMMIT|"):
            if current is not None:
                records.append(current)
            parts = line.split("|", 3)
            sha = parts[1] if len(parts) > 1 else ""
            date = parts[2] if len(parts) > 2 else ""
            raw_subject = parts[3] if len(parts) > 3 else ""
            prefix, subject = parse_commit_prefix(raw_subject)
            current = CommitRecord(
                sha=sha,
                prefix=prefix,
                subject=subject,
                date=date,
                files=[],
            )
        elif current is not None:
            current.files.append(line.replace("\\", "/"))
    if current is not None:
        records.append(current)

    profile: Counter[str] = Counter()
    for rec in records:
        if rec.prefix:
            profile[rec.prefix] += 1
    return dict(profile), records
