"""Tests for README archetypes, CRLF markers, 1-shot LLM repair, and Claim -> Proof PR body."""

from __future__ import annotations

import json

import httpx

from strata.llm import GeminiClient
from strata.readme.archetype import detect_archetypes
from strata.readme.cli_cmd import cmd_readme
from strata.readme.markers import apply_sections, parse_markers
from strata.readme.render import generate_readme


def _mock_gemini(responses: list[str]) -> GeminiClient:
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        text = queue.pop(0) if queue else "## Overview\n\nFallback."
        body = {"candidates": [{"content": {"parts": [{"text": text}]}}]}
        return httpx.Response(200, json=body)

    return GeminiClient(
        api_key="test-key",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_markers_preserve_crlf_and_respect_deleted_sections():
    original = (
        "# App\r\n\r\nHuman intro.\r\n\r\n"
        "<!-- strata:section:overview:start -->\r\n"
        "Old overview\r\n"
        "<!-- strata:section:overview:end -->\r\n\r\n"
        "Human footer.\r\n"
    )
    updated, updated_ids, skipped_ids = apply_sections(
        original,
        {"overview": "New overview", "quickstart": "Run pytest"},
        ["overview", "quickstart"],
        init=False,
    )
    assert "\r\n" in updated
    assert "Human intro.\r\n" in updated
    assert "Human footer.\r\n" in updated
    assert "New overview" in updated
    assert updated_ids == ["overview"]
    assert skipped_ids == ["quickstart"]
    assert len(parse_markers(updated)) == 1

    with_init, u2, s2 = apply_sections(
        original,
        {"overview": "New overview", "quickstart": "Run pytest"},
        ["overview", "quickstart"],
        init=True,
    )
    assert u2 == ["overview", "quickstart"]
    assert s2 == []
    assert "quickstart" in parse_markers(with_init)


def test_generate_readme_one_shot_repair_and_line_drop(make_git_repo, commit_file):
    repo = make_git_repo("ml-app")
    commit_file(
        repo, "PROBLEM.md", "Predict customer churn with scikit-learn.", "scribble: problem"
    )
    commit_file(
        repo,
        "pyproject.toml",
        '[project]\nname="churn"\ndependencies=["scikit-learn"]\n',
        "blueprint: deps",
    )
    commit_file(repo, "src/train.py", "print('train')\n", "brainwave: add churn model")
    commit_file(repo, "README.md", "# Churn\n\nHand-written note.\n", "scribble: init readme")

    # First section hallucinates `src/fake.py`; repair keeps `src/train.py`; remaining sections use
    # an unverified token `GHOST_VAR` which gets stripped deterministically after repair.
    client = _mock_gemini(
        [
            "## Overview\n\nTrains `src/fake.py`.",
            "## Overview\n\nTrains `src/train.py`.",
            "## Quickstart\n\nRun `src/train.py`.\nNeeds `GHOST_VAR`.",
            "## Quickstart\n\nRun `src/train.py`.\nStill `GHOST_VAR`.",
        ]
    )
    result = generate_readme(repo, llm_client=client)
    assert result.archetype == "ai-ml"
    assert "Hand-written note." in result.readme_text
    assert "`src/train.py`" in result.readme_text
    assert "GHOST_VAR" not in result.readme_text
    assert any("GHOST_VAR" in line for line in result.dropped_lines)
    assert "### Claim -> Proof" in result.pr_body
    assert "brainwave: add churn model" in result.pr_body


def test_mixed_archetype_detection(make_git_repo, commit_file):
    repo = make_git_repo("mixed")
    problem = "UPI payment checkout with ML fraud model training."
    commit_file(repo, "PROBLEM.md", problem, "scribble: problem")
    commit_file(repo, "requirements.txt", "torch\nstripe\n", "blueprint: deps")
    commit_file(repo, "src/fraud_model.py", "print('ml')\n", "brainwave: train fraud model")
    commit_file(repo, "src/upi_checkout.py", "print('upi')\n", "whack: add upi payment")
    from strata.facts import extract_facts

    facts = extract_facts(repo)
    label, concrete = detect_archetypes(facts, problem)
    assert label == "mixed"
    assert len(concrete) == 2


def test_cmd_readme_writes_files_and_github_output(
    make_git_repo, commit_file, tmp_path, monkeypatch
):
    repo = make_git_repo("action")
    commit_file(repo, "PROBLEM.md", "Build a CLI helper.", "scribble: problem")
    commit_file(repo, ".env.example", "DEMO_TOKEN=\n", "blueprint: env")
    commit_file(repo, "src/cli.py", "print('cli')\n", "whack: add cli command")
    commit_file(repo, "README.md", "# Helper\n", "scribble: init")

    gh_out = tmp_path / "github_output.txt"
    pr_body = tmp_path / "pr_body.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(gh_out))
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    rc = cmd_readme([str(repo), "--write", "--pr-body", str(pr_body), "--github-output"])
    assert rc == 0
    written = (repo / "README.md").read_text(encoding="utf-8")
    assert "<!-- strata:section:overview:start -->" in written
    assert "DEMO_TOKEN" in written
    assert "whack: add cli command" in pr_body.read_text(encoding="utf-8")
    out_text = gh_out.read_text(encoding="utf-8")
    assert "changed=true" in out_text
    assert json.dumps("changed")
