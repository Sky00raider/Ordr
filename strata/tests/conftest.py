"""Shared pytest fixtures for temporary git repositories."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from strata.llm import GeminiClient


def _git(repo: Path, *args: str) -> str:
    env = os.environ.copy()
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Strata Tester",
            "GIT_AUTHOR_EMAIL": "tester@strata.invalid",
            "GIT_COMMITTER_NAME": "Strata Tester",
            "GIT_COMMITTER_EMAIL": "tester@strata.invalid",
        }
    )
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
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
        _git(repo, "commit", "--no-verify", "-m", message)
        return _git(repo, "rev-parse", "--short", "HEAD")

    return _commit


@pytest.fixture
def strata_git_repo(make_git_repo: Callable[[str], Path]) -> Path:
    """Create a fresh temporary Git repository for Strata hook/split tests."""
    return make_git_repo("repo")


@pytest.fixture
def stage_files() -> Callable[[Path, dict[str, str]], None]:
    """Write files in `repo` and stage them via `git add`."""

    def _stage(repo: Path, files: dict[str, str]) -> None:
        for rel, content in files.items():
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            _git(repo, "add", rel)

    return _stage


@pytest.fixture
def commit_files(
    stage_files: Callable[[Path, dict[str, str]], None],
) -> Callable[[Path, dict[str, str], str], None]:
    """Write, stage, and commit files in `repo` without triggering external hooks."""

    def _commit(repo: Path, files: dict[str, str], message: str) -> None:
        stage_files(repo, files)
        _git(repo, "commit", "--no-verify", "-m", message)

    return _commit


@pytest.fixture
def make_gemini_client() -> Callable[[dict[str, object], int], GeminiClient]:
    """Build an offline GeminiClient backed by httpx.MockTransport."""

    def _make(response_json: dict[str, object], status_code: int = 200) -> GeminiClient:
        def handler(request: httpx.Request) -> httpx.Response:
            del request
            return httpx.Response(status_code, json=response_json)

        return GeminiClient(
            api_key="test-key",
            model="gemini-3.8-flash",
            timeout=2.0,
            transport=httpx.MockTransport(handler),
        )

    return _make
