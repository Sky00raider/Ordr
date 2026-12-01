"""Safe git subprocess helpers, bare URL cloning, and staged/HEAD file access."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

MAX_READ_BYTES = 512 * 1024


class GitError(Exception):
    """A git command failed."""


def normalize_git_path(path: str) -> str:
    """Normalize any OS path separator to POSIX forward slashes."""
    norm = path.replace("\\", "/")
    while norm.startswith("./"):
        norm = norm[2:]
    return norm.lstrip("/")


def _base_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    if extra:
        env.update(extra)
    return env


def run_git(
    repo: Path | None,
    *args: str,
    check: bool = True,
    timeout: float = 30.0,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run git with UTF-8 output and no interactive prompts."""
    cmd = ["git"]
    if repo is not None:
        cmd.extend(["-C", str(repo)])
    cmd.extend(args)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=_base_env(env),
        check=False,
    )
    if check and proc.returncode != 0:
        raise GitError(
            proc.stderr.strip() or proc.stdout.strip() or f"git exited {proc.returncode}"
        )
    return proc


def resolve_repo_root(path: Path | None = None) -> Path:
    """Resolve the git top-level (or bare git dir) from `path`."""
    target = (path or Path.cwd()).resolve()
    if is_bare_repo(target):
        return target
    proc = run_git(target, "rev-parse", "--show-toplevel")
    return Path(proc.stdout.strip()).resolve()


def get_repo_root(start: Path | None = None) -> Path:
    """Alias for resolving the top-level Git repository directory."""
    return resolve_repo_root(start)


def is_bare_repo(repo: Path) -> bool:
    proc = run_git(repo, "rev-parse", "--is-bare-repository", check=False)
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


def is_shallow_repo(repo: Path) -> bool:
    proc = run_git(repo, "rev-parse", "--is-shallow-repository", check=False)
    return proc.returncode == 0 and proc.stdout.strip().lower() == "true"


def has_head(repo: Path) -> bool:
    proc = run_git(repo, "rev-parse", "--verify", "HEAD", check=False)
    return proc.returncode == 0


def list_repo_files(repo: Path, *, bare: bool = False) -> list[str]:
    """List tracked files in `repo` as POSIX relative paths."""
    if bare:
        if not has_head(repo):
            return []
        proc = run_git(repo, "ls-tree", "-r", "--name-only", "HEAD")
    else:
        proc = run_git(repo, "ls-files")
    return [line.replace("\\", "/") for line in proc.stdout.splitlines() if line.strip()]


def read_repo_file(repo: Path, rel_path: str, *, bare: bool = False) -> str | None:
    """Read a text file from HEAD (bare mode) or disk (working tree). Never executes repo code."""
    posix_path = normalize_git_path(rel_path)
    if bare:
        if not has_head(repo):
            return None
        proc = subprocess.run(
            ["git", "-C", str(repo), "show", f"HEAD:{posix_path}"],
            capture_output=True,
            timeout=15.0,
            env=_base_env(),
            check=False,
        )
        if proc.returncode != 0:
            return None
        raw = proc.stdout[:MAX_READ_BYTES]
    else:
        full = (repo / posix_path).resolve()
        try:
            full.relative_to(repo.resolve())
        except ValueError:
            return None
        if not full.is_file():
            return None
        with full.open("rb") as handle:
            raw = handle.read(MAX_READ_BYTES)
    if b"\x00" in raw:
        return None
    return raw.decode("utf-8", errors="replace")


def bare_clone_url(url: str, dest: Path, *, depth: int = 50, timeout: float = 60.0) -> Path:
    """Clone a remote URL into `dest` safely: bare, shallow, size-capped, hooks disabled."""
    proc = run_git(
        None,
        "clone",
        "--bare",
        f"--depth={depth}",
        "--filter=blob:limit=512k",
        "-c",
        "core.hooksPath=/dev/null",
        url,
        str(dest),
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise GitError(proc.stderr.strip() or f"clone failed ({proc.returncode})")
    return dest


def _handle_readonly(func: Any, path: str, exc_info: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def safe_rmtree(path: Path) -> None:
    """Windows-safe recursive delete for bare git packfiles."""
    if path.exists():
        shutil.rmtree(path, onerror=_handle_readonly)


def get_staged_files(repo_root: Path) -> list[str]:
    """Return staged file paths from the Git index (POSIX normalized)."""
    proc = run_git(repo_root, "diff", "--cached", "--name-only", "-z", check=False)
    if proc.returncode != 0:
        return []
    return [normalize_git_path(item) for item in proc.stdout.split("\0") if item]


def get_staged_status(repo_root: Path) -> dict[str, str]:
    """Return mapping of staged file path to git status code (A, M, D, R...)."""
    proc = run_git(repo_root, "diff", "--cached", "--name-status", "-z", check=False)
    if proc.returncode != 0 or not proc.stdout:
        return {}
    tokens = [t for t in proc.stdout.split("\0") if t != ""]
    result: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        status = tokens[i]
        i += 1
        if status.startswith(("R", "C")) and i + 1 < len(tokens):
            i += 1
            result[normalize_git_path(tokens[i])] = status
            i += 1
        elif i < len(tokens):
            result[normalize_git_path(tokens[i])] = status
            i += 1
    return result


def get_staged_numstat(repo_root: Path) -> dict[str, tuple[int, int]]:
    """Return mapping of staged file path to (added_lines, deleted_lines)."""
    proc = run_git(repo_root, "diff", "--cached", "--numstat", "-z", check=False)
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
    proc = run_git(repo_root, *args, check=False)
    return proc.stdout if proc.returncode == 0 else ""


def get_unstaged_files(repo_root: Path) -> list[str]:
    """Return modified working-tree files not yet staged."""
    proc = run_git(repo_root, "diff", "--name-only", "-z", check=False)
    if proc.returncode != 0:
        return []
    return [normalize_git_path(item) for item in proc.stdout.split("\0") if item]


def read_staged_blob(repo_root: Path, path: str) -> str | None:
    """Read file contents directly from the staged index (`:0:<path>`)."""
    norm = normalize_git_path(path)
    proc = run_git(repo_root, "show", f":0:{norm}", check=False)
    return proc.stdout if proc.returncode == 0 else None


def read_head_blob(repo_root: Path, path: str) -> str | None:
    """Read file contents directly from HEAD (`HEAD:<path>`)."""
    if not has_head(repo_root):
        return None
    norm = normalize_git_path(path)
    proc = run_git(repo_root, "show", f"HEAD:{norm}", check=False)
    return proc.stdout if proc.returncode == 0 else None


def get_git_var(repo_root: Path, var_name: str) -> str | None:
    """Query `git var <var_name>` safely."""
    proc = run_git(repo_root, "var", var_name, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else None


def unstage_files(repo_root: Path, files: list[str]) -> None:
    """Unstage specific files safely without modifying working tree contents."""
    if not files:
        return
    norm_files = [normalize_git_path(f) for f in files]
    if has_head(repo_root):
        run_git(repo_root, "reset", "HEAD", "-q", "--", *norm_files, check=True)
    else:
        run_git(repo_root, "rm", "--cached", "-q", "--", *norm_files, check=True)
