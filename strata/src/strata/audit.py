"""Audit a local repo or remote URL for README fact-match, commit honesty, and Trust Score."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import quote

from strata.claims import extract_claims
from strata.config import load_config
from strata.drift import find_drift
from strata.facts import extract_facts
from strata.git import bare_clone_url, is_bare_repo, read_repo_file, resolve_repo_root, safe_rmtree
from strata.readme.archetype import detect_archetype
from strata.rules import classify_files_by_rules
from strata.types import AuditReport, RepoFacts, StrataConfig
from strata.verify import verify_markdown


def _is_remote_url(target: str) -> bool:
    return target.startswith(("https://", "http://", "file://", "git@", "ssh://"))


def _badge_for(score: int) -> str:
    color = "brightgreen" if score >= 85 else "yellow" if score >= 60 else "red"
    label = quote(f"Strata Trust-{score}%-{color}")
    return f"![Strata Trust](https://img.shields.io/badge/{label})"


def _undocumented_facts(readme_text: str, facts: RepoFacts) -> list[str]:
    documented = {c.raw_token for c in extract_claims(readme_text)}
    missing_docs: list[str] = []
    for var in facts.env_vars:
        if var not in documented:
            missing_docs.append(f"env:{var}")
    for script in facts.cli_scripts:
        if script not in documented:
            missing_docs.append(f"script:{script}")
    for port in facts.ports:
        if str(port) not in documented:
            missing_docs.append(f"port:{port}")
    return missing_docs[:15]


MIN_DECIDED = 5  # commits the rules can judge before honesty counts towards the score


def _commit_honesty(
    facts: RepoFacts, config: StrataConfig
) -> tuple[float | None, int, list[dict[str, str]]]:
    decided = 0
    matches = 0
    mismatches: list[dict[str, str]] = []
    for commit in facts.recent_commits:
        if not commit.prefix or not commit.files:
            continue
        locked = classify_files_by_rules(commit.files, config)
        if locked is None:
            continue
        decided += 1
        if locked == commit.prefix:
            matches += 1
        elif len(mismatches) < 3:
            mismatches.append(
                {
                    "sha": commit.sha,
                    "typed": commit.prefix,
                    "expected": locked,
                    "subject": commit.subject,
                }
            )
    if decided == 0:
        return None, 0, []
    return matches / decided, decided, mismatches


def audit_repo(target: str = ".") -> AuditReport:
    """Run full fact + drift + commit-honesty audit on a local path or remote git URL."""
    if _is_remote_url(target):
        tmp_dir = Path(tempfile.mkdtemp(prefix="strata-audit-"))
        try:
            bare_dir = bare_clone_url(target, tmp_dir / "repo.git")
            return _audit_resolved(bare_dir, label=target)
        finally:
            safe_rmtree(tmp_dir)
    root = resolve_repo_root(Path(target))
    return _audit_resolved(root, label=str(root))


def _audit_resolved(root: Path, *, label: str) -> AuditReport:
    bare = is_bare_repo(root)
    config = load_config(root) if not bare else load_config(None)
    facts = extract_facts(root, commit_window=config.readme.commit_window)
    readme_text = read_repo_file(root, "README.md", bare=bare) or ""
    problem_text = read_repo_file(root, config.project.problem, bare=bare) or ""

    supported, missing, unknown, fact_match = verify_markdown(readme_text, facts)
    for vc in missing:
        vc.drift = find_drift(root, vc.claim)

    honesty, decided, mismatches = _commit_honesty(facts, config)
    # One or two commits are too few to judge a team's history: a single mismatch would move
    # the score by 30 points (found on Ordr). Below MIN_DECIDED, the score is facts only; the
    # honesty line is still printed.
    if honesty is not None and decided >= MIN_DECIDED:
        trust_score = round(70 * fact_match + 30 * honesty)
        facts_only = False
    else:
        trust_score = round(100 * fact_match)
        facts_only = True

    archetype = detect_archetype(facts, problem_text, config=config)
    top_langs = list(facts.languages.keys())[:3]
    undoc = _undocumented_facts(readme_text, facts)

    return AuditReport(
        target=label,
        trust_score=trust_score,
        facts_only=facts_only,
        fact_match=fact_match,
        honesty=honesty,
        decided_commits=decided,
        archetype=archetype,
        top_languages=top_langs,
        commit_profile=facts.commit_profile,
        supported=supported,
        missing=missing,
        unknown=unknown,
        undocumented_facts=undoc,
        honesty_mismatches=mismatches,
        badge_markdown=_badge_for(trust_score),
    )


def format_report(report: AuditReport) -> str:
    mode = "(facts only)" if report.facts_only else f"({report.decided_commits} decided commits)"
    lines = [
        f"Strata Audit: {report.target}",
        f"Trust Score: {report.trust_score}/100 {mode}",
        f"Badge: {report.badge_markdown}",
        (
            f"Repo DNA: archetype={report.archetype} | "
            f"languages={', '.join(report.top_languages) or 'none'} | "
            f"commits={report.commit_profile or {}}"
        ),
        f"Claims: {len(report.supported)} supported, {len(report.missing)} missing, "
        f"{len(report.unknown)} skipped",
    ]
    if report.missing:
        lines.append("\nStale / Missing README claims:")
        for vc in report.missing:
            drift = vc.drift
            if drift and drift.sha:
                why = f"commit {drift.sha} ({drift.date}): {drift.subject}"
            elif drift and drift.note:
                why = drift.note
            else:
                why = "not in RepoFacts"
            lines.append(
                f"  - line {vc.claim.line_no} [{vc.claim.kind}] `{vc.claim.raw_token}` -> {why}"
            )
    if report.undocumented_facts:
        lines.append("\nUndocumented RepoFacts:")
        for item in report.undocumented_facts:
            lines.append(f"  - {item}")
    if report.honesty is not None:
        lines.append(f"\nCommit Honesty: {round(report.honesty * 100)}% ({report.decided_commits})")
        for m in report.honesty_mismatches:
            lines.append(
                f"  - {m['sha']}: typed `{m['typed']}` vs rule `{m['expected']}` ({m['subject']})"
            )
    return "\n".join(lines)


def cmd_audit(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="strata audit", description="Audit repo README & history."
    )
    parser.add_argument("target", nargs="?", default=".", help="Local repo path or git URL")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON")
    parser.add_argument("--save-cache", type=Path, help="Save audit JSON to file for offline demo")
    parser.add_argument("--from-cache", type=Path, help="Render a previously saved audit JSON file")
    args = parser.parse_args(list(argv or []))

    if args.from_cache:
        report = AuditReport.from_dict(json.loads(args.from_cache.read_text(encoding="utf-8")))
    else:
        report = audit_repo(args.target)
        if args.save_cache:
            args.save_cache.write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")

    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(cmd_audit(sys.argv[1:]))
