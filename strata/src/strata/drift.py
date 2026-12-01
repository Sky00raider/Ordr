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


def _removed_in(repo: Path, sha: str, token: str) -> bool:
    """True if commit `sha` took away more lines with `token` than it added (docs excluded)."""
    proc = run_git(
        repo, "show", sha, "--format=", "--unified=0", "--", ".", ":!*.md", timeout=15.0
    )
    minus = plus = 0
    for line in proc.stdout.splitlines():
        if token not in line:
            continue
        if line.startswith("-") and not line.startswith("---"):
            minus += 1
        elif line.startswith("+") and not line.startswith("+++"):
            plus += 1
    return minus > plus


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
        # `git log -S` lists every commit where the token's count changed, including the one
        # that ADDED it. Blame only a commit whose own diff removed more than it added.
        try:
            proc = run_git(
                repo,
                "log",
                "-10",
                f"-S{token}",
                "--format=%h|%an|%ad|%s",
                "--date=short",
                "--",
                ".",
                ":!*.md",
                timeout=15.0,
            )
            for line in proc.stdout.splitlines():
                found = _parse_log_line(line, token)
                if found is not None and _removed_in(repo, found.sha, token):
                    found.note = "removed"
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
