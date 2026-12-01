"""Tests for claim extraction, verification, and git drift blame."""

from __future__ import annotations

import subprocess

from strata.claims import extract_claims
from strata.drift import find_drift
from strata.facts import extract_facts
from strata.verify import verify_markdown


def test_extract_and_verify_claims(make_git_repo, commit_file):
    repo = make_git_repo("verify")
    commit_file(
        repo,
        "pyproject.toml",
        '[project]\nname="x"\n[project.scripts]\nrun-x="x:m"\n',
        "blueprint: cfg",
    )
    commit_file(repo, ".env.example", "LIVE_TOKEN=\n", "blueprint: env")
    commit_file(repo, "src/app.py", "port = 8001\n", "whack: server")

    md = (
        "# Demo\n"
        "See `src/app.py`, `src/gone.py`, `LIVE_TOKEN`, `OLD_TOKEN`, `YOUR_API_KEY`.\n"
        "Runs on `localhost:8001` and `localhost:9999`.\n"
        "```bash\n"
        "run-x --fast\n"
        "missing-cmd\n"
        "git status\n"
        "```\n"
    )
    claims = extract_claims(md, known_scripts={"run-x"})
    kinds = {(c.raw_token, c.kind) for c in claims}
    assert ("src/app.py", "path") in kinds
    assert ("LIVE_TOKEN", "env_var") in kinds
    assert ("8001", "port") in kinds
    assert ("run-x", "script") in kinds
    assert ("run-x --fast", "flag") in kinds
    assert ("YOUR_API_KEY", "env_var") not in kinds

    facts = extract_facts(repo)
    supported, missing, unknown, ratio = verify_markdown(md, facts)
    assert {v.claim.raw_token for v in supported} == {"src/app.py", "LIVE_TOKEN", "8001", "run-x"}
    assert {v.claim.raw_token for v in missing} == {
        "src/gone.py",
        "OLD_TOKEN",
        "9999",
        "missing-cmd",
    }
    assert any(v.claim.raw_token == "git" for v in unknown)
    assert ratio == 0.5


def test_find_drift_identifies_deleted_path_and_removed_env(make_git_repo, commit_file):
    repo = make_git_repo("drift")
    commit_file(repo, "src/old.py", "OLD_PORT = 7777\n", "whack: add old module")
    commit_file(repo, ".env.example", "OLD_ENV=1\n", "blueprint: add env")
    subprocess.run(["git", "-C", str(repo), "rm", "src/old.py"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-m", "blueprint: remove old module"],
        check=True,
        capture_output=True,
    )
    del_sha = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--short", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    env_sha = commit_file(repo, ".env.example", "NEW_ENV=1\n", "blueprint: rename env var")
    commit_file(repo, "README.md", "Uses `src/old.py` and `OLD_ENV`.\n", "scribble: stale docs")

    facts = extract_facts(repo)
    readme = (repo / "README.md").read_text(encoding="utf-8")
    _sup, missing, _unk, _ratio = verify_markdown(readme, facts)
    by_tok = {vc.claim.raw_token: find_drift(repo, vc.claim) for vc in missing}

    assert by_tok["src/old.py"].sha == del_sha
    assert by_tok["src/old.py"].note == "deleted"
    assert by_tok["OLD_ENV"].sha == env_sha
