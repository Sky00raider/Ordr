"""Shared pytest fixtures for isolated Strata temporary Git repositories."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from strata.llm import GeminiClient


def _run_git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Test User",
            "GIT_AUTHOR_EMAIL": "test@strata.local",
            "GIT_COMMITTER_NAME": "Test User",
            "GIT_COMMITTER_EMAIL": "test@strata.local",
        }
    )
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )


@pytest.fixture
def strata_git_repo(tmp_path: Path) -> Path:
    """Create a fresh temporary Git repository with local user config."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _run_git(repo, "init")
    _run_git(repo, "config", "user.name", "Test User")
    _run_git(repo, "config", "user.email", "test@strata.local")
    return repo


@pytest.fixture
def stage_files() -> Callable[[Path, dict[str, str]], None]:
    """Write files in `repo` and stage them via `git add`."""

    def _stage(repo: Path, files: dict[str, str]) -> None:
        for rel, content in files.items():
            target = repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
            _run_git(repo, "add", rel)

    return _stage


@pytest.fixture
def commit_files(
    stage_files: Callable[[Path, dict[str, str]], None],
) -> Callable[[Path, dict[str, str], str], None]:
    """Write, stage, and commit files in `repo` without triggering external hooks."""

    def _commit(repo: Path, files: dict[str, str], message: str) -> None:
        stage_files(repo, files)
        _run_git(repo, "commit", "--no-verify", "-m", message)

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
