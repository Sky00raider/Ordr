"""Tests for wHACKiest commit history parsing (Innovation #1)."""

from __future__ import annotations

from strata.commits import parse_commit_prefix, parse_commits


def test_parse_commit_prefix_handles_all_cases():
    assert parse_commit_prefix("whack: add UPI webhook") == ("whack", "add UPI webhook")
    assert parse_commit_prefix("BRAINWAVE: tune matching") == ("brainwave", "tune matching")
    assert parse_commit_prefix("initial commit") == (None, "initial commit")


def test_parse_commits_empty_repo_returns_empty(make_git_repo):
    repo = make_git_repo("empty")
    profile, records = parse_commits(repo)
    assert profile == {}
    assert records == []


def test_parse_commits_extracts_profile_and_files(make_git_repo, commit_file):
    repo = make_git_repo("commits")
    s1 = commit_file(repo, "src/app.py", "print('hi')\n", "whack: add app entrypoint")
    commit_file(repo, "src/app.py", "print('fixed')\n", "unbreak: fix greeting")
    commit_file(repo, "README.md", "# Demo\n", "plain unprefixed commit")

    profile, records = parse_commits(repo, limit=10)
    assert profile == {"whack": 1, "unbreak": 1}
    assert len(records) == 3
    assert records[-1].sha == s1
    assert records[-1].prefix == "whack"
    assert records[-1].files == ["src/app.py"]
    assert records[0].prefix is None
