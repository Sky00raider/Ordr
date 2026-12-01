"""Shared pytest fixtures for temporary git repositories."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return proc.stdout.strip()


@pytest.fixture
def make_git_repo(tmp_path: Path) -> Callable[[str], Path]:
    """Create an initialized git repository with a deterministic test author."""

    def _factory(name: str = "repo") -> Path:
        repo = tmp_path / name
        repo.mkdir(parents=True, exist_ok=True)
        _git(repo, "init", "-b", "main")
        _git(repo, "config", "user.name", "Strata Tester")
        _git(repo, "config", "user.email", "tester@strata.invalid")
        return repo

    return _factory


@pytest.fixture
def commit_file() -> Callable[..., str]:
    """Write a file in `repo`, stage it, commit it, and return the short SHA."""

    def _commit(repo: Path, rel_path: str, content: str, message: str) -> str:
        target = repo / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        _git(repo, "add", rel_path)
        _git(repo, "commit", "-m", message)
        return _git(repo, "rev-parse", "--short", "HEAD")

    return _commit
