"""Safe git subprocess helpers, bare URL cloning, and working-tree / HEAD file access."""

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
    posix_path = rel_path.replace("\\", "/")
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
        full = repo / posix_path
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
