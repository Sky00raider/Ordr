"""Git history drift blame for Missing README claims."""

from __future__ import annotations

from pathlib import Path

from strata.git import GitError, is_shallow_repo, run_git
from strata.types import Claim, DriftResult


def _parse_log_line(output: str, token: str) -> DriftResult | None:
    for line in output.splitlines():
        if "|" not in line:
            continue
        parts = line.split("|", 3)
        if len(parts) == 4:
            return DriftResult(
                token=token,
                sha=parts[0].strip(),
                author=parts[1].strip(),
                date=parts[2].strip(),
                subject=parts[3].strip(),
            )
    return None


def find_drift(repo: Path, claim: Claim) -> DriftResult:
    """Find the commit that deleted, renamed, or changed a Missing claim token."""
    token = claim.raw_token
    if claim.kind == "path":
        for diff_filter in ("D", "R"):
            try:
                proc = run_git(
                    repo,
                    "log",
                    "-1",
                    f"--diff-filter={diff_filter}",
                    "--format=%h|%an|%ad|%s",
                    "--date=short",
                    "--",
                    token,
                    timeout=15.0,
                )
                found = _parse_log_line(proc.stdout, token)
                if found is not None:
                    found.note = "deleted" if diff_filter == "D" else "renamed"
                    return found
            except GitError:
                pass
    else:
        try:
            proc = run_git(
                repo,
                "log",
                "-1",
                f"-S{token}",
                "--format=%h|%an|%ad|%s",
                "--date=short",
                "--",
                ".",
                ":!README.md",
                timeout=15.0,
            )
            found = _parse_log_line(proc.stdout, token)
            if found is not None:
                found.note = "changed in history"
                return found
        except GitError:
            pass

    if is_shallow_repo(repo):
        return DriftResult(
            token=token,
            note="removed or changed before the last 50 commits",
        )
    return DriftResult(
        token=token,
        note="not found in git history (never existed or value edited)",
    )
