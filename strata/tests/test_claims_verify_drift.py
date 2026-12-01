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


def test_python_m_resolves_repo_modules_and_skips_stdlib(make_git_repo, commit_file):
    # Found on Ordr: `python -m ordr.demo` (src/ordr/demo.py) and `python -m venv` were both
    # reported Missing, which gave Ordr a 0/100 Trust Score.
    repo = make_git_repo("pym")
    commit_file(repo, "src/app/__init__.py", "", "whack: pkg")
    commit_file(repo, "src/app/demo.py", "print(1)\n", "whack: demo")
    commit_file(repo, "src/app/__main__.py", "print(2)\n", "whack: main")
    md = (
        "```bash\n"
        "python -m venv .venv\n"
        "python -m app.demo\n"
        "python -m app\n"
        "python -m app.gone\n"
        "```\n"
    )
    supported, missing, unknown, _ = verify_markdown(md, extract_facts(repo))
    sup = {v.claim.raw_token.split()[2] for v in supported}
    mis = {v.claim.raw_token.split()[2] for v in missing}
    unk = {v.claim.raw_token for v in unknown}
    assert {"app.demo", "app"} <= sup
    assert mis == {"app.gone"}
    assert any(t.startswith("python -m venv") for t in unk)


def test_drift_blames_the_removal_not_the_addition(make_git_repo, commit_file):
    # Found on Ordr: blame pointed at the commit that ADDED the token.
    repo = make_git_repo("addrm")
    commit_file(repo, ".env.example", "KEEP=1\n", "blueprint: env")
    commit_file(repo, ".env.example", "KEEP=1\nTEMP_KEY=1\n", "whack: add temp key")
    rm_sha = commit_file(repo, ".env.example", "KEEP=1\n", "blueprint: drop temp key")
    commit_file(repo, ".env.example", "KEEP=2\n", "tune: unrelated later change")
    commit_file(repo, "README.md", "Set `TEMP_KEY`.\n", "scribble: stale docs")
    _s, missing, _u, _r = verify_markdown(
        (repo / "README.md").read_text(encoding="utf-8"), extract_facts(repo)
    )
    drift = find_drift(repo, next(v.claim for v in missing if v.claim.raw_token == "TEMP_KEY"))
    assert drift.sha == rm_sha
    assert drift.note == "removed"


def test_drift_never_blames_an_addition_when_no_removal_exists(make_git_repo, commit_file):
    repo = make_git_repo("addonly")
    commit_file(repo, "src/x.py", "FOO_ONLY_ADDED = 1\n", "whack: add")
    commit_file(repo, "README.md", "Set `BAR_NEVER_EXISTED`.\n", "scribble: docs")
    _s, missing, _u, _r = verify_markdown(
        (repo / "README.md").read_text(encoding="utf-8"), extract_facts(repo)
    )
    drift = find_drift(repo, missing[0].claim)
    assert drift.sha in (None, "")
