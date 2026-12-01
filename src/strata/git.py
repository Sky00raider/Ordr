"""Safe Git subprocess wrappers and staged index readers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path


class GitError(RuntimeError):
    """Raised when a required git invocation fails."""


def normalize_git_path(path: str) -> str:
    """Normalize any OS path separator to POSIX forward slashes."""
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def run_git(
    repo_root: Path,
    args: list[str],
    *,
    timeout: float = 15.0,
    check: bool = False,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a git command safely without interactive terminal prompts."""
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    if env_extra:
        env.update(env_extra)

    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=env,
        check=False,
    )
    if check and proc.returncode != 0:
        raise GitError(proc.stderr.strip() or f"git {' '.join(args)} failed ({proc.returncode})")
    return proc


def get_repo_root(start: Path | None = None) -> Path:
    """Resolve the top-level Git repository directory."""
    cwd = start if start is not None else Path.cwd()
    proc = run_git(cwd, ["rev-parse", "--show-toplevel"])
    if proc.returncode != 0 or not proc.stdout.strip():
        raise GitError(proc.stderr.strip() or "Not inside a Git repository")
    return Path(proc.stdout.strip())


def has_head(repo_root: Path) -> bool:
    """Return True if the repository has at least one commit on HEAD."""
    proc = run_git(repo_root, ["rev-parse", "--verify", "HEAD"])
    return proc.returncode == 0


def get_staged_files(repo_root: Path) -> list[str]:
    """Return staged file paths from the Git index (POSIX normalized)."""
    proc = run_git(repo_root, ["diff", "--cached", "--name-only", "-z"])
    if proc.returncode != 0:
        return []
    entries = [normalize_git_path(item) for item in proc.stdout.split("\0") if item]
    return entries


def get_staged_status(repo_root: Path) -> dict[str, str]:
    """Return mapping of staged file path to git status code (A, M, D, R...)."""
    proc = run_git(repo_root, ["diff", "--cached", "--name-status", "-z"])
    if proc.returncode != 0 or not proc.stdout:
        return {}
    tokens = [t for t in proc.stdout.split("\0") if t != ""]
    result: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        status = tokens[i]
        i += 1
        if status.startswith(("R", "C")) and i + 1 < len(tokens):
            # Rename/copy emits old_path then new_path
            i += 1
            new_path = normalize_git_path(tokens[i])
            result[new_path] = status
            i += 1
        elif i < len(tokens):
            path = normalize_git_path(tokens[i])
            result[path] = status
            i += 1
    return result


def get_staged_numstat(repo_root: Path) -> dict[str, tuple[int, int]]:
    """Return mapping of staged file path to (added_lines, deleted_lines)."""
    proc = run_git(repo_root, ["diff", "--cached", "--numstat", "-z"])
    if proc.returncode != 0 or not proc.stdout:
        return {}
    stats: dict[str, tuple[int, int]] = {}
    tokens = proc.stdout.split("\0")
    i = 0
    while i < len(tokens):
        entry = tokens[i]
        if not entry:
            i += 1
            continue
        parts = entry.split("\t", 2)
        if len(parts) == 3:
            add_s, del_s, path_s = parts
            added = int(add_s) if add_s.isdigit() else 0
            deleted = int(del_s) if del_s.isdigit() else 0
            if path_s == "" and i + 2 < len(tokens):
                # `-z` rename entry: "\t\t" followed by old path and new path
                path_s = tokens[i + 2]
                i += 2
            stats[normalize_git_path(path_s)] = (added, deleted)
        i += 1
    return stats


def get_staged_diff(
    repo_root: Path,
    files: list[str] | None = None,
    *,
    unified: int = 2,
) -> str:
    """Return unified staged diff for optional file subset."""
    args = ["diff", "--cached", f"--unified={unified}", "--no-color"]
    if files:
        args.append("--")
        args.extend(files)
    proc = run_git(repo_root, args)
    if proc.returncode != 0:
        return ""
    return proc.stdout


def get_unstaged_files(repo_root: Path) -> list[str]:
    """Return modified working-tree files not yet staged."""
    proc = run_git(repo_root, ["diff", "--name-only", "-z"])
    if proc.returncode != 0:
        return []
    return [normalize_git_path(item) for item in proc.stdout.split("\0") if item]


def read_staged_blob(repo_root: Path, path: str) -> str | None:
    """Read file contents directly from the staged index (`:0:<path>`)."""
    norm = normalize_git_path(path)
    proc = run_git(repo_root, ["show", f":0:{norm}"])
    if proc.returncode != 0:
        return None
    return proc.stdout


def read_head_blob(repo_root: Path, path: str) -> str | None:
    """Read file contents directly from HEAD (`HEAD:<path>`)."""
    if not has_head(repo_root):
        return None
    norm = normalize_git_path(path)
    proc = run_git(repo_root, ["show", f"HEAD:{norm}"])
    if proc.returncode != 0:
        return None
    return proc.stdout


def read_repo_file(repo_root: Path, path: str, *, bare: bool = False) -> str | None:
    """Read a repository file safely from HEAD (bare) or working tree."""
    norm = normalize_git_path(path)
    if bare:
        return read_head_blob(repo_root, norm)
    target = (repo_root / norm).resolve()
    try:
        target.relative_to(repo_root.resolve())
    except ValueError:
        return None
    if not target.is_file():
        return None
    try:
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def get_git_var(repo_root: Path, var_name: str) -> str | None:
    """Query `git var <var_name>` safely."""
    proc = run_git(repo_root, ["var", var_name])
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def unstage_files(repo_root: Path, files: list[str]) -> None:
    """Unstage specific files safely without modifying working tree contents."""
    if not files:
        return
    norm_files = [normalize_git_path(f) for f in files]
    if has_head(repo_root):
        run_git(repo_root, ["reset", "HEAD", "-q", "--", *norm_files], check=True)
    else:
        run_git(repo_root, ["rm", "--cached", "-q", "--", *norm_files], check=True)
