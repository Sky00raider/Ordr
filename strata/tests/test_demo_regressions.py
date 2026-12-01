"""Regressions found while rehearsing the judge demo on Windows (1 Dec)."""

from __future__ import annotations

from pathlib import Path

from strata.readme.archetype import detect_archetype
from strata.readme.cli_cmd import write_keeping_eol
from strata.types import RepoFacts


def test_archetype_matches_whole_words_only() -> None:
    # "ui" inside "build" used to add web-app points to almost every problem statement.
    facts = RepoFacts()
    facts.signals = {"ml": 0, "payments": 0, "web": 2, "cli": 2}
    problem = (
        "Build a safe UPI payout approval gate where an operator proposes a payout "
        "and a verifier signs off before settlement."
    )
    assert detect_archetype(facts, problem) == "fintech"


def test_archetype_ml_word_not_inside_html() -> None:
    facts = RepoFacts()
    facts.signals = {"ml": 0, "payments": 0, "web": 0, "cli": 0}
    assert detect_archetype(facts, "Render the html dashboard for users") == "web-app"


def test_readme_write_keeps_single_crlf(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_bytes(b"# Old\r\n\r\ntext\r\n")
    # Text built from a CRLF file still carries the \r.
    write_keeping_eol(readme, "# New\r\n\r\nmore\r\n")
    data = readme.read_bytes()
    assert b"\r\r\n" not in data
    assert data == b"# New\r\n\r\nmore\r\n"


def test_readme_write_new_file_is_lf(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    write_keeping_eol(readme, "# New\r\nline\n")
    assert readme.read_bytes() == b"# New\nline\n"
