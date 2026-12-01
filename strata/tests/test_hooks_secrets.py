"""Tests for secret detection, phone warnings, `prepare-commit-msg`, and `commit-msg`."""

from __future__ import annotations

from pathlib import Path

from strata.hooks import commit_msg, prepare_commit_msg
from strata.secrets import redact_secrets, scan_phone_warnings, scan_staged_secrets


def test_secret_detection_blocks_keys_and_env_but_allows_examples(
    strata_git_repo: Path,
    commit_files,
    stage_files,
) -> None:
    commit_files(strata_git_repo, {"README.md": "# Init\n"}, "scribble: init")

    fake_sk = "sk-" + "1234567890abcdefghij123456"
    fake_ghp = "ghp_" + "A1B2C3D4E5F6G7H8I9J0K1L2M3N4O5P6Q7R8"
    stage_files(
        strata_git_repo,
        {
            ".env.example": "GEMINI_API_KEY=your_key_here\n",
            ".env": "SECRET=prod\n",
            "src/cfg.py": f'KEY = "{fake_sk}"\nGH = "{fake_ghp}"\n',
        },
    )
    findings = scan_staged_secrets(strata_git_repo)
    kinds = {f.kind for f in findings}
    files = {f.file_path for f in findings}
    assert ".env" in files
    assert ".env.example" not in files
    assert "openai_or_anthropic_key" in kinds
    assert "github_token" in kinds
    for f in findings:
        assert fake_sk not in f.masked_preview
        assert fake_ghp not in f.masked_preview


def test_deleting_secret_in_diff_is_not_blocked(
    strata_git_repo: Path,
    commit_files,
    stage_files,
) -> None:
    leaked = "AKIA" + "IOSFODNN7EXAMPLE"
    commit_files(strata_git_repo, {"src/old.py": f'AWS = "{leaked}"\n'}, "whack: old")
    stage_files(strata_git_repo, {"src/old.py": 'AWS = ""\n'})
    findings = scan_staged_secrets(strata_git_repo)
    assert findings == []

    masked, list_findings = redact_secrets(f'token="{leaked}"')
    assert leaked not in masked
    assert "****" in masked
    assert len(list_findings) == 1


def test_phone_warning_ignores_tests_and_warns_on_source(
    strata_git_repo: Path,
    stage_files,
) -> None:
    stage_files(
        strata_git_repo,
        {
            "tests/test_phone.py": 'PHONE = "+91 9876543210"\n',
            "src/notify.py": 'OWNER = "+91 9876543210"\n',
        },
    )
    warnings = scan_phone_warnings(strata_git_repo)
    assert len(warnings) == 1
    assert "src/notify.py" in warnings[0]
    assert "9876543210" not in warnings[0]


def test_prepare_commit_msg_lifecycle_and_non_interactive_guard(
    strata_git_repo: Path,
    stage_files,
    monkeypatch,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    stage_files(strata_git_repo, {"README.md": "# Hello\n"})
    msg_file = strata_git_repo / ".git" / "COMMIT_EDITMSG"

    # Skip when source is message / merge / squash / commit
    for source in ("message", "merge", "squash", "commit"):
        msg_file.write_text("existing text\n", encoding="utf-8")
        assert prepare_commit_msg(msg_file, source=source, repo_root=strata_git_repo) == 0
        assert msg_file.read_text(encoding="utf-8") == "existing text\n"

    # Non-interactive guard: never leave uncommented AI lines
    msg_file.write_text("# Please enter the commit message\n", encoding="utf-8")
    assert (
        prepare_commit_msg(msg_file, source="", repo_root=strata_git_repo, non_interactive=True)
        == 0
    )
    non_comment = [
        ln
        for ln in msg_file.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.lstrip().startswith("#")
    ]
    assert non_comment == []

    # Interactive flow: pre-fills suggestion + metadata
    msg_file.write_text("# Please enter the commit message\n", encoding="utf-8")
    assert (
        prepare_commit_msg(msg_file, source="", repo_root=strata_git_repo, non_interactive=False)
        == 0
    )
    content = msg_file.read_text(encoding="utf-8")
    assert content.startswith("scribble: ")
    assert "# strata: primary=scribble" in content


def test_commit_msg_blocks_secrets_and_warns_on_format_or_intent_mismatch(
    strata_git_repo: Path,
    stage_files,
    capsys,
) -> None:
    msg_file = strata_git_repo / ".git" / "COMMIT_EDITMSG"
    stage_files(strata_git_repo, {"tests/test_only.py": "def test_a():\n    assert True\n"})

    # Intent mismatch (typed scribble for test-only files) -> warn (0), strict -> block (1)
    msg_file.write_text("scribble: add tests\n", encoding="utf-8")
    assert commit_msg(msg_file, repo_root=strata_git_repo, strict=False) == 0
    err = capsys.readouterr().err
    assert "intent mismatch" in err
    assert commit_msg(msg_file, repo_root=strata_git_repo, strict=True) == 1
    capsys.readouterr()

    # Bad format -> warn (0), strict -> block (1)
    msg_file.write_text("updated some tests\n", encoding="utf-8")
    assert commit_msg(msg_file, repo_root=strata_git_repo, strict=False) == 0
    assert "should follow" in capsys.readouterr().err
    assert commit_msg(msg_file, repo_root=strata_git_repo, strict=True) == 1
    capsys.readouterr()

    # Staged secret -> hard block even when strict=False, secret masked
    secret_val = "ghp_" + "Z9Y8X7W6V5U4T3S2R1Q0P9O8N7M6L5K4J3I2"
    stage_files(strata_git_repo, {"src/leak.py": f'TOKEN = "{secret_val}"\n'})
    msg_file.write_text("whack: add integration\n", encoding="utf-8")
    assert commit_msg(msg_file, repo_root=strata_git_repo, strict=False) == 1
    err = capsys.readouterr().err
    assert "COMMIT BLOCKED" in err
    assert secret_val not in err
    assert "ghp_****" in err


def test_commit_msg_never_blocks_on_its_own_crash_but_still_blocks_secrets(
    strata_git_repo: Path,
    stage_files,
    capsys,
    monkeypatch,
) -> None:
    import strata.hooks as hooks

    def boom(_root):
        raise RuntimeError("config exploded")

    msg_file = strata_git_repo / ".git" / "COMMIT_EDITMSG"
    # A crash inside Strata must not block an ordinary commit...
    monkeypatch.setattr(hooks, "load_config", boom)
    stage_files(strata_git_repo, {"src/app.py": "x = 1\n"})
    msg_file.write_text("whack: add app\n", encoding="utf-8")
    assert commit_msg(msg_file, repo_root=strata_git_repo) == 0
    assert "check skipped" in capsys.readouterr().err

    # ...and must not let a secret through either: secrets are scanned before the config.
    secret_val = "ghp_" + "Q1W2E3R4T5Y6U7I8O9P0A1S2D3F4G5H6J7K8"
    stage_files(strata_git_repo, {"src/leak.py": f'TOKEN = "{secret_val}"\n'})
    assert commit_msg(msg_file, repo_root=strata_git_repo) == 1
    assert "COMMIT BLOCKED" in capsys.readouterr().err
