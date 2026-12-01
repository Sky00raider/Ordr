"""Tests for mixed-commit split comments and `strata split --stage`."""

from __future__ import annotations

from pathlib import Path

import pytest

from strata.git import get_staged_files
from strata.split import SplitError, cmd_split, format_split_comments, stage_prefix_group
from strata.types import ClassificationResult, SplitGroup


def test_format_split_comments_quotes_paths_with_spaces() -> None:
    result = ClassificationResult(
        primary="unbreak",
        description="fix null guard",
        source="llm",
        confidence=0.88,
        is_mixed=True,
        groups=[
            SplitGroup(prefix="unbreak", files=["src/my gate.py"], percentage=58.0),
            SplitGroup(prefix="checkpoint", files=["tests/test gate.py"], percentage=42.0),
        ],
    )
    block = format_split_comments(result)
    assert "strata split --stage unbreak && git commit" in block
    assert "strata split --stage checkpoint && git commit" in block
    assert "'tests/test gate.py'" in block


def test_stage_prefix_group_splits_cleanly_and_handles_no_head(
    strata_git_repo: Path,
    stage_files,
) -> None:
    # Initial commit (no HEAD yet): test unstaging works via `git rm --cached`
    stage_files(
        strata_git_repo,
        {
            "src/app.py": "def run():\n    return 1\n",
            "README.md": "# App\n\nDocs line 1\nDocs line 2\n",
        },
    )
    kept, unstaged = stage_prefix_group(strata_git_repo, "scribble")
    assert kept == ["README.md"]
    assert unstaged == ["src/app.py"]
    assert get_staged_files(strata_git_repo) == ["README.md"]


def test_stage_prefix_group_blocks_partial_hunk_edits_unless_forced(
    strata_git_repo: Path,
    commit_files,
    stage_files,
) -> None:
    commit_files(
        strata_git_repo,
        {"src/gate.py": "def ok():\n    return True\n", "README.md": "# R\n"},
        "whack: init",
    )
    stage_files(
        strata_git_repo,
        {
            "src/gate.py": "def ok():\n    if True:\n        return True\n    return False\n",
            "README.md": "# R\n\nUpdated docs.\n",
        },
    )
    # Create an unstaged edit on a staged file
    (strata_git_repo / "src/gate.py").write_text(
        "def ok():\n    return 'dirty'\n", encoding="utf-8"
    )

    with pytest.raises(SplitError, match="Partial-hunk"):
        stage_prefix_group(strata_git_repo, "scribble")

    kept, unstaged = stage_prefix_group(strata_git_repo, "scribble", force=True)
    assert kept == ["README.md"]
    assert unstaged == ["src/gate.py"]
    assert get_staged_files(strata_git_repo) == ["README.md"]


def test_stage_prefix_group_rejects_invalid_or_absent_prefix(
    strata_git_repo: Path,
    stage_files,
) -> None:
    stage_files(strata_git_repo, {"README.md": "# Only docs\n"})
    with pytest.raises(SplitError, match="Unknown prefix"):
        stage_prefix_group(strata_git_repo, "bogus")
    with pytest.raises(SplitError, match="Available: scribble"):
        stage_prefix_group(strata_git_repo, "checkpoint")


def test_cmd_split_dry_run_and_json(
    strata_git_repo: Path,
    stage_files,
    monkeypatch,
    capsys,
) -> None:
    monkeypatch.chdir(strata_git_repo)
    stage_files(
        strata_git_repo,
        {
            "src/feat.py": "def feat():\n    pass\n",
            "tests/test_feat.py": "def test_f():\n    pass\n",
        },
    )
    rc = cmd_split(["--json"])
    assert rc == 0
    out = capsys.readouterr().out
    assert '"is_mixed": true' in out
    assert get_staged_files(strata_git_repo) == ["src/feat.py", "tests/test_feat.py"]
