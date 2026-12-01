"""Tests for Trust Score, Commit Honesty, cache round-trip, and URL auditing."""

from __future__ import annotations

import json

from strata import audit as audit_mod
from strata.audit import audit_repo, cmd_audit


def test_audit_local_repo_facts_only_and_cache(make_git_repo, commit_file, tmp_path, capsys):
    repo = make_git_repo("local")
    commit_file(repo, ".env.example", "BOT_KEY=\nUNDOC_VAR=\n", "add env")
    commit_file(repo, "src/bot.py", "print('bot')\n", "add bot")
    commit_file(
        repo,
        "README.md",
        "# Bot\n\nUses `src/bot.py`, `BOT_KEY`, and `GHOST_KEY`.\n",
        "add readme",
    )

    report = audit_repo(str(repo))
    assert report.facts_only is True
    assert report.honesty is None
    assert report.trust_score == 67  # 2 supported / (2 + 1 missing)
    assert "env:UNDOC_VAR" in report.undocumented_facts
    assert "img.shields.io/badge" in report.badge_markdown

    cache_file = tmp_path / "audit-cache.json"
    assert cmd_audit([str(repo), "--save-cache", str(cache_file), "--json"]) == 0
    saved = json.loads(capsys.readouterr().out)
    assert saved["trust_score"] == 67

    assert cmd_audit(["--from-cache", str(cache_file)]) == 0
    rendered = capsys.readouterr().out
    assert "Trust Score: 67/100 (facts only)" in rendered
    assert "GHOST_KEY" in rendered


def test_audit_computes_commit_honesty_when_rules_decide(make_git_repo, commit_file, monkeypatch):
    repo = make_git_repo("honesty")
    commit_file(repo, "docs/guide.md", "# Guide\n", "scribble: add guide")
    commit_file(repo, "tests/test_a.py", "def test_a(): pass\n", "whack: wrong prefix for test")
    commit_file(repo, "README.md", "# App\n\nSee `docs/guide.md`.\n", "scribble: docs")

    def fake_rules(files: list[str], config) -> str | None:
        if all(f.startswith("docs/") or f.endswith(".md") for f in files):
            return "scribble"
        if all(f.startswith("tests/") for f in files):
            return "checkpoint"
        return None

    monkeypatch.setattr(audit_mod, "classify_files_by_rules", fake_rules)
    monkeypatch.setattr(audit_mod, "MIN_DECIDED", 3)
    report = audit_repo(str(repo))
    assert report.facts_only is False
    assert report.decided_commits == 3
    assert round(report.honesty or 0, 2) == 0.67
    assert report.trust_score == round(70 * 1.0 + 30 * (2 / 3))
    assert len(report.honesty_mismatches) == 1
    assert report.honesty_mismatches[0]["expected"] == "checkpoint"

    # Below the minimum (default 5), honesty is reported but does not move the score.
    monkeypatch.setattr(audit_mod, "MIN_DECIDED", 5)
    report = audit_repo(str(repo))
    assert report.facts_only is True
    assert report.trust_score == 100
    assert report.honesty is not None and report.decided_commits == 3


def test_audit_remote_file_url_bare_clone_and_cleanup(make_git_repo, commit_file):
    repo = make_git_repo("remote")
    commit_file(repo, "src/upi_payment.py", "PORT = 8002\n", "whack: add upi server")
    commit_file(
        repo, "README.md", "# Pay\n\n`src/upi_payment.py` on `localhost:8002`.\n", "scribble: docs"
    )

    report = audit_repo(repo.resolve().as_uri())
    assert report.trust_score == 100
    assert report.archetype == "fintech"
