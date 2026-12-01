"""Tests for RepoFacts extraction across working trees and bare repos."""

from __future__ import annotations

import json
import subprocess

from strata.facts import cmd_facts, extract_facts
from strata.git import bare_clone_url, safe_rmtree


def test_extract_facts_collects_python_and_node_signals(make_git_repo, commit_file):
    repo = make_git_repo("fintech")
    commit_file(
        repo,
        "pyproject.toml",
        '[project]\nname="demo"\ndependencies=["fastapi>=0.115", "pytest"]\n'
        '[project.scripts]\ndemo-cli = "demo:main"\n',
        "blueprint: add pyproject",
    )
    commit_file(
        repo,
        ".env.example",
        "UPI_KEY=\nCHANNEL=meta\n",
        "blueprint: add env example",
    )
    commit_file(
        repo,
        "src/server.py",
        'import os\nPORT = 8004\nKEY = os.getenv("EXTRA_SECRET")\n'
        'if __name__ == "__main__":\n    print("port=8004")\n',
        "whack: add payment server on port 8004",
    )
    commit_file(
        repo,
        "Makefile",
        "test:\n\tpytest\n",
        "blueprint: add Makefile",
    )

    facts = extract_facts(repo)
    assert facts.languages["python"] == 1
    assert "fastapi" in facts.dependencies["python"]
    assert facts.cli_scripts == ["demo-cli"]
    assert facts.make_targets == ["test"]
    assert set(facts.env_vars) == {"UPI_KEY", "CHANNEL", "EXTRA_SECRET"}
    assert 8004 in facts.ports
    assert "src/server.py" in facts.entrypoints
    assert "pytest" in facts.test_commands
    assert facts.signals["payments"] > 0
    assert facts.commit_profile["whack"] == 1
    assert facts.sources["CHANNEL"] == ".env.example:2"


def test_extract_facts_works_on_bare_clone(make_git_repo, commit_file, tmp_path):
    repo = make_git_repo("origin")
    commit_file(repo, ".env.example", "API_TOKEN=\n", "blueprint: env")
    commit_file(repo, "src/main.py", "print('ok')\n", "whack: init")

    bare_dir = tmp_path / "bare.git"
    bare_clone_url(str(repo), bare_dir)
    try:
        facts = extract_facts(bare_dir)
        assert "src/main.py" in facts.files
        assert "API_TOKEN" in facts.env_vars
    finally:
        safe_rmtree(bare_dir)


def test_cmd_facts_outputs_valid_json(make_git_repo, commit_file, capsys):
    repo = make_git_repo("cli")
    commit_file(repo, "app.py", "print(1)\n", "whack: init")
    rc = cmd_facts([str(repo), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["files"] == ["app.py"]
    subprocess.run(["git", "-C", str(repo), "status"], check=True)
