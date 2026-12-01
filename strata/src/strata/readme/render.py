"""Generate, fact-verify, 1-shot repair, and build Claim -> Proof PR body."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from strata.config import load_config
from strata.drift import find_drift
from strata.facts import extract_facts
from strata.git import is_bare_repo, read_repo_file, resolve_repo_root
from strata.llm import GeminiClient
from strata.readme.archetype import detect_archetypes
from strata.readme.markers import apply_sections, parse_markers
from strata.readme.sections import SectionSpec, select_sections
from strata.types import CommitRecord, RepoFacts, StrataConfig, VerifiedClaim
from strata.verify import verify_markdown


@dataclass
class ReadmeResult:
    readme_text: str
    changed: bool
    archetype: str
    updated_sections: list[str] = field(default_factory=list)
    skipped_sections: list[str] = field(default_factory=list)
    dropped_lines: list[str] = field(default_factory=list)
    claims_warnings: list[str] = field(default_factory=list)
    supported: list[VerifiedClaim] = field(default_factory=list)
    pr_body: str = ""
    path: str = "README.md"  # repo-relative file `readme_text` belongs to


def _render_offline_section(
    spec: SectionSpec,
    facts: RepoFacts,
    problem_text: str,
    archetype: str,
) -> str:
    lines = [f"## {spec.title}", ""]
    sid = spec.section_id

    if sid == "overview":
        first_para = next(
            (
                ln.strip()
                for ln in problem_text.splitlines()
                if ln.strip() and not ln.startswith("#")
            ),
            "Fact-verified project documentation generated from repository metadata.",
        )
        lines.append(first_para)
        langs = ", ".join(facts.languages.keys()) or "source files"
        lines.append("")
        lines.append(f"- **Archetype:** {archetype} ({langs})")
    elif sid == "quickstart":
        if "pytest" in facts.test_commands:
            lines.append("```bash")
            lines.append("pip install -e .")
            if facts.cli_scripts:
                lines.append(f"{facts.cli_scripts[0]} --help")
            lines.append("pytest")
            lines.append("```")
        elif facts.npm_scripts:
            lines.append("```bash")
            lines.append("npm install")
            lines.append("npm test")
            lines.append("```")
        else:
            lines.append("Inspect `RepoFacts` via `strata facts` to see entrypoints.")
    elif sid == "configuration":
        lines.append("| Variable | Source |")
        lines.append("|---|---|")
        for var in facts.env_vars:
            src = facts.sources.get(var, "source")
            lines.append(f"| `{var}` | `{src}` |")
    elif sid == "commands":
        if facts.cli_scripts:
            for script in facts.cli_scripts:
                lines.append(
                    f"- `{script}` (CLI script from `{facts.sources.get(script, 'repo')}`)"
                )
        if facts.make_targets:
            for tgt in facts.make_targets:
                lines.append(f"- `make {tgt}`")
        if facts.npm_scripts:
            for s in facts.npm_scripts:
                lines.append(f"- `npm run {s}`")
    elif sid == "install":
        lines.append("```bash")
        if "pyproject.toml" in facts.files:
            lines.append("pip install -e .")
        elif "package.json" in facts.files:
            lines.append("npm install")
        lines.append("```")
    elif sid in ("architecture", "transaction-flow"):
        if facts.entrypoints:
            lines.append("Entrypoints detected:")
            for ep in facts.entrypoints:
                lines.append(f"- `{ep}`")
        if facts.ports:
            lines.append("")
            lines.append("Ports: " + ", ".join(f"`{p}`" for p in facts.ports))
    elif sid == "security":
        if facts.ports:
            lines.append(
                "Configured service ports: " + ", ".join(f"`{p}`" for p in facts.ports) + "."
            )
        if facts.env_vars:
            lines.append(
                "Environment settings verified: "
                + ", ".join(f"`{v}`" for v in facts.env_vars[:6])
                + "."
            )
    else:
        top_files = [f for f in facts.files if not f.startswith("tests/")][:5]
        for path in top_files:
            lines.append(f"- `{path}`")

    if spec.commits:
        lines.append("")
        lines.append("**Recent verified changes:**")
        for c in spec.commits[:5]:
            lines.append(f"- `{c.prefix}`: {c.subject} (`{c.sha}`, {c.date})")

    if len(lines) <= 2:
        lines.append("No extra repository items detected for this section yet.")
    return "\n".join(lines)


def _llm_section(
    client: GeminiClient,
    spec: SectionSpec,
    facts: RepoFacts,
    problem_text: str,
    prior_text: str,
    archetype: str,
) -> str | None:
    if not client.enabled:
        return None
    prompt = (
        f"Write ONLY the Markdown for section `## {spec.title}` (id: `{spec.section_id}`).\n"
        f"Project archetype: {archetype}.\n"
        "STRICT RULES:\n"
        "1. Every file path, env var, CLI command, and port you mention MUST come from RepoFacts.\n"
        "2. Never invent flags, endpoints, or dependencies.\n"
        "3. Cite relevant recent commits by short SHA when summarizing new capabilities.\n\n"
        f"PROBLEM.md:\n{problem_text[:6144]}\n\n"
        f"RepoFacts JSON:\n{json.dumps(facts.to_dict(), indent=2)[:8000]}\n\n"
        f"Routed recent commits:\n{json.dumps([c.to_dict() for c in spec.commits[:8]])}\n\n"
        f"Prior section text:\n{prior_text[:1500]}"
    )
    return client.generate_text(prompt)


def _repair_section(
    client: GeminiClient,
    text: str,
    missing_tokens: list[str],
    facts: RepoFacts,
) -> str | None:
    if not client.enabled:
        return None
    prompt = (
        "Rewrite this Markdown section removing or replacing ONLY the unverified tokens listed "
        "below so every remaining path, env var, command, and port matches RepoFacts.\n"
        f"Unverified tokens to remove/fix: {missing_tokens}\n"
        f"Valid files: {facts.files[:40]}\n"
        f"Valid env_vars: {facts.env_vars}\n"
        f"Valid cli_scripts: {facts.cli_scripts}\n"
        f"Valid ports: {facts.ports}\n\n"
        f"Section:\n{text}"
    )
    return client.generate_text(prompt)


def _strip_missing_lines(text: str, missing: list[VerifiedClaim]) -> tuple[str, list[str]]:
    """Drop offending lines by 1-based line number (never splitting on `.` inside paths/fences)."""
    bad_lines = {vc.claim.line_no for vc in missing}
    dropped: list[str] = []
    kept: list[str] = []
    for idx, line in enumerate(text.splitlines(), 1):
        if idx in bad_lines:
            dropped.append(line.strip())
        else:
            kept.append(line)
    return "\n".join(kept).strip(), dropped


def _check_claim_warnings(text: str, config: StrataConfig) -> list[str]:
    lower = text.lower()
    warnings: list[str] = []
    for phrase in config.readme.claims_warn:
        if phrase.lower() in lower:
            warnings.append(phrase)
    return warnings


def build_pr_body(
    *,
    archetype: str,
    updated_sections: list[str],
    skipped_sections: list[str],
    supported: list[VerifiedClaim],
    recent_commits: list[CommitRecord],
    dropped_lines: list[str],
    claims_warnings: list[str],
    drift_items: list[VerifiedClaim],
) -> str:
    """Build a structured Claim -> Proof PR body citing facts, commit SHAs, and drift."""
    lines = [
        "## Strata Personalized README Update",
        "",
        f"- **Detected archetype:** `{archetype}`",
        f"- **Updated sections:** {', '.join(f'`{s}`' for s in updated_sections) or 'none'}",
    ]
    if skipped_sections:
        lines.append(
            "- **Skipped (marker deleted by human):** "
            + ", ".join(f"`{s}`" for s in skipped_sections)
        )
    if claims_warnings:
        lines.append(
            "- **Policy phrase warnings (`claims_warn`):** "
            + ", ".join(f"`{w}`" for w in claims_warnings)
        )
    if dropped_lines:
        lines.append(f"- **Dropped unverified lines ({len(dropped_lines)}):**")
        for dl in dropped_lines[:10]:
            lines.append(f"  - `{dl}`")

    lines.extend(
        ["", "### Claim -> Proof", "", "| Claim | Kind | Proof / Source |", "|---|---|---|"]
    )
    seen_tokens: set[str] = set()
    for vc in supported:
        tok = vc.claim.raw_token
        if tok in seen_tokens:
            continue
        seen_tokens.add(tok)
        lines.append(f"| `{tok}` | {vc.claim.kind} | `{vc.source or 'repo'}` |")
        if len(seen_tokens) >= 20:
            break

    prefixed = [c for c in recent_commits if c.prefix][:8]
    for c in prefixed:
        lines.append(f"| `{c.prefix}: {c.subject}` | commit | `{c.sha}` ({c.date}) |")

    if drift_items:
        lines.extend(["", "### Removed / Drifted Claims Found in Existing README", ""])
        for vc in drift_items:
            d = vc.drift
            why = (
                f"removed in `{d.sha}` ({d.date}): {d.subject}"
                if d and d.sha
                else (d.note if d else "missing")
            )
            lines.append(f"- `{vc.claim.raw_token}` (line {vc.claim.line_no}): {why}")

    return "\n".join(lines) + "\n"


def _new_target_header(main_readme: str, fallback: str = "Project") -> str:
    """Start of a fresh second README: the project's title from README.md (else `fallback`,
    the repo folder name), and a note that the hand-written README is separate."""
    title = fallback
    for line in main_readme.splitlines():
        if line.startswith("# "):
            title = line[2:].strip() or title
            break
    return (
        f"# {title} (generated by Strata)\n\n"
        "> Built from this repository's code and commits, and fact-checked against them. "
        "The hand-written README.md is separate and is not changed by Strata.\n"
    )


def generate_readme(
    repo_path: Path | None = None,
    *,
    llm_client: GeminiClient | None = None,
    init: bool = False,
    target: str | None = None,
) -> ReadmeResult:
    """Generate, verify, repair, and apply marked sections for `repo_path`.

    `target` (default: `[readme] path` in .strata.toml, else README.md) is the only file whose
    text is used for markers and returned for writing. README.md is then only read, as the
    project's own description when there is no problem statement."""
    root = resolve_repo_root(repo_path)
    bare = is_bare_repo(root)
    config = load_config(root) if not bare else load_config(None)
    facts = extract_facts(root, commit_window=config.readme.commit_window)
    target_path = (target or config.readme.path or "README.md").replace("\\", "/")
    main_readme = read_repo_file(root, "README.md", bare=bare) or ""
    readme_text = read_repo_file(root, target_path, bare=bare)
    if readme_text is None:
        # README.md may open with HTML (a banner) and have no "# " title: use the repo name.
        name = root.name[:1].upper() + root.name[1:] if not bare else "Project"
        readme_text = (
            _new_target_header(main_readme, fallback=name) if target_path != "README.md" else ""
        )
    readme_text = readme_text or "# Project\n"
    problem_text = (
        read_repo_file(root, config.project.problem, bare=bare) or main_readme or readme_text
    )

    archetype, concrete = detect_archetypes(facts, problem_text, config=config)
    specs = select_sections(concrete, facts, config)
    existing = parse_markers(readme_text)

    own_client = llm_client is None
    client = llm_client or GeminiClient()
    rendered: dict[str, str] = {}
    all_dropped: list[str] = []
    all_supported: list[VerifiedClaim] = []

    try:
        for spec in specs:
            if existing and spec.section_id not in existing and not init:
                continue
            prior = existing[spec.section_id].inner_text if spec.section_id in existing else ""
            candidate = _llm_section(client, spec, facts, problem_text, prior, archetype)
            if not candidate:
                candidate = _render_offline_section(spec, facts, problem_text, archetype)

            sup, miss, _unk, _ratio = verify_markdown(candidate, facts)
            if miss and client.enabled:
                repaired = _repair_section(
                    client, candidate, [vc.claim.raw_token for vc in miss], facts
                )
                if repaired:
                    candidate = repaired
                    sup, miss, _unk, _ratio = verify_markdown(candidate, facts)

            if miss:
                candidate, dropped = _strip_missing_lines(candidate, miss)
                all_dropped.extend(dropped)
                sup, _miss2, _unk2, _ratio2 = verify_markdown(candidate, facts)

            all_supported.extend(sup)
            rendered[spec.section_id] = candidate
    finally:
        if own_client:
            client.close()

    # Check drift on any pre-existing unmarked missing claims for the PR table.
    _, old_missing, _, _ = verify_markdown(readme_text, facts)
    for vc in old_missing:
        vc.drift = find_drift(root, vc.claim)

    new_readme, updated_ids, skipped_ids = apply_sections(
        readme_text,
        rendered,
        [s.section_id for s in specs],
        init=init,
    )
    warnings = _check_claim_warnings(new_readme, config)
    pr_body = build_pr_body(
        archetype=archetype,
        updated_sections=updated_ids,
        skipped_sections=skipped_ids,
        supported=all_supported,
        recent_commits=facts.recent_commits,
        dropped_lines=all_dropped,
        claims_warnings=warnings,
        drift_items=old_missing,
    )
    return ReadmeResult(
        readme_text=new_readme,
        changed=new_readme != readme_text,
        archetype=archetype,
        updated_sections=updated_ids,
        skipped_sections=skipped_ids,
        dropped_lines=all_dropped,
        claims_warnings=warnings,
        supported=all_supported,
        pr_body=pr_body,
        path=target_path,
    )
