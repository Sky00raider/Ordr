"""Tests for hook installation, pre-commit config, and demo repo history builder."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from examples.make_history import build_aiml_demo, build_fintech_demo
from strata.install import install_hooks


def test_install_and_uninstall_hooks_with_backup_and_posix_python(
    strata_git_repo: Path,
) -> None:
    hooks_dir = strata_git_repo / ".git" / "hooks"
    hooks_dir.mkdir(parents=True, exist_ok=True)
    existing = hooks_dir / "commit-msg"
    existing.write_text("#!/bin/sh\necho custom-hook\n", encoding="utf-8")

    fake_win_python = r"C:\Users\dev\repo\.venv\Scripts\python.exe"
    status = install_hooks(strata_git_repo, python_exe=fake_win_python)
    assert status["prepare-commit-msg"] == "installed"
    assert status["commit-msg"] == "installed-with-backup"

    prep_text = (hooks_dir / "prepare-commit-msg").read_text(encoding="utf-8")
    expected_cmd = (
        '"C:/Users/dev/repo/.venv/Scripts/python.exe" -m strata.cli hook prepare-commit-msg "$@"'
    )
    assert expected_cmd in prep_text
    assert "\\Users" not in prep_text
    assert (hooks_dir / "commit-msg.strata-bak").is_file()

    # Re-installing should update without overwriting original backup
    status_again = install_hooks(strata_git_repo, python_exe=fake_win_python)
    assert status_again["commit-msg"] == "updated"
    assert "custom-hook" in (hooks_dir / "commit-msg.strata-bak").read_text(encoding="utf-8")

    # Uninstalling removes strata hooks and restores custom backup
    removed = install_hooks(strata_git_repo, uninstall=True)
    assert removed["prepare-commit-msg"] == "removed"
    assert removed["commit-msg"] == "restored-backup"
    assert not (hooks_dir / "prepare-commit-msg").exists()
    assert "custom-hook" in existing.read_text(encoding="utf-8")


def test_end_to_end_installed_git_hooks_block_secrets_and_prefill(
    strata_git_repo: Path,
    stage_files,
) -> None:
    install_hooks(strata_git_repo, python_exe=sys.executable)
    stage_files(strata_git_repo, {"README.md": "# Demo\n"})

    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    env = os.environ.copy()
    env["PYTHONPATH"] = src_dir
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.pop("GEMINI_API_KEY", None)
    # GitHub Actions sets CI=true, which Strata treats as "nobody at the editor" and so writes
    # the suggestion commented out. This test drives a real editor, so it is interactive.
    env.pop("CI", None)
    env.pop("STRATA_NON_INTERACTIVE", None)

    # Confirm non-interactive GIT_EDITOR=true aborts rather than silently committing AI draft
    res_abort = subprocess.run(
        ["git", "-C", str(strata_git_repo), "commit"],
        env={**env, "GIT_EDITOR": "true"},
        capture_output=True,
        text=True,
    )
    assert res_abort.returncode != 0

    # Stage a secret and commit with -m -> commit-msg hook blocks it
    leaked = "sk-" + "RealLookingSecretKeyForEndToEndTest1234"
    stage_files(strata_git_repo, {"src/secret.py": f'K = "{leaked}"\n'})
    res_secret = subprocess.run(
        ["git", "-C", str(strata_git_repo), "commit", "-m", "whack: add key"],
        env=env,
        capture_output=True,
        text=True,
    )
    assert res_secret.returncode == 1
    assert "COMMIT BLOCKED" in res_secret.stderr
    assert leaked not in res_secret.stderr

    # Replace secret with clean code and run interactive commit via dummy editor
    stage_files(strata_git_repo, {"src/secret.py": "K = 'safe'\n"})
    editor_py = strata_git_repo.parent / "verify_editor.py"
    editor_py.write_text(
        "import sys\n"
        "from pathlib import Path\n"
        "p = Path(sys.argv[1])\n"
        "txt = p.read_text(encoding='utf-8')\n"
        "assert 'whack:' in txt or 'scribble:' in txt, txt\n",
        encoding="utf-8",
    )
    editor_cmd = f'"{Path(sys.executable).as_posix()}" "{editor_py.as_posix()}"'
    res_ok = subprocess.run(
        ["git", "-C", str(strata_git_repo), "commit"],
        env={**env, "GIT_EDITOR": editor_cmd},
        capture_output=True,
        text=True,
    )
    assert res_ok.returncode == 0, res_ok.stderr


def test_pre_commit_hooks_yaml_stages() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    yaml_text = (repo_root / ".pre-commit-hooks.yaml").read_text(encoding="utf-8")
    assert "stages: [prepare-commit-msg]" in yaml_text
    assert "stages: [commit-msg]" in yaml_text
    assert "always_run: true" in yaml_text


def test_make_history_builds_fintech_and_aiml_demos(tmp_path: Path) -> None:
    fintech = build_fintech_demo(tmp_path)
    aiml = build_aiml_demo(tmp_path)

    assert (fintech / "PROBLEM.md").is_file()
    assert (aiml / "PROBLEM.md").is_file()
    assert "PAYGATE_HMAC_KEY" in (fintech / ".env.example").read_text(encoding="utf-8")
    assert "UPI_MERCHANT_SECRET" in (fintech / "README.md").read_text(encoding="utf-8")
    assert "CHURN_MODEL_URI" in (aiml / ".env.example").read_text(encoding="utf-8")
    assert "MODEL_PATH" in (aiml / "README.md").read_text(encoding="utf-8")

    log_proc = subprocess.run(
        ["git", "-C", str(fintech), "log", "--oneline"],
        check=True,
        capture_output=True,
        text=True,
    )
    lines = [ln for ln in log_proc.stdout.splitlines() if ln.strip()]
    assert len(lines) == 4
    assert any("unbreak:" in ln for ln in lines)
