"""Dynamic section selection, pruning, and commit-to-section routing (Innovation #1)."""

from __future__ import annotations

from dataclasses import dataclass

from strata.types import CommitRecord, RepoFacts, StrataConfig

SECTION_TITLES: dict[str, str] = {
    "overview": "Overview",
    "quickstart": "Quickstart",
    "configuration": "Configuration",
    "models": "Models & Pipeline",
    "data": "Dataset & Features",
    "evaluation": "Evaluation & Tuning",
    "use-case": "Use Case",
    "transaction-flow": "Transaction Flow",
    "security": "Safety & Verification",
    "features": "Features",
    "architecture": "Architecture",
    "usage": "Usage",
    "install": "Installation",
    "commands": "Commands",
    "integrations": "Integrations",
}

ARCHETYPE_SECTIONS: dict[str, tuple[str, ...]] = {
    "ai-ml": ("models", "data", "evaluation"),
    "fintech": ("use-case", "transaction-flow", "security"),
    "web-app": ("features", "architecture", "usage"),
    "dev-tool": ("install", "commands", "integrations"),
}

COMMIT_ROUTING: dict[str, tuple[str, ...]] = {
    "whack": ("overview", "features", "use-case"),
    "brainwave": ("models", "evaluation"),
    "blueprint": ("architecture", "transaction-flow"),
    "tune": ("evaluation", "architecture", "commands"),
    "experiment": ("evaluation", "overview"),
    "polish": ("features", "usage"),
    "checkpoint": ("quickstart", "evaluation"),
    "unbreak": ("security", "overview"),
}


@dataclass(frozen=True)
class SectionSpec:
    section_id: str
    title: str
    commits: list[CommitRecord]


def _should_keep(section_id: str, facts: RepoFacts, keep: set[str]) -> bool:
    if section_id in keep:
        return True
    if section_id == "configuration":
        return bool(facts.env_vars)
    if section_id == "commands":
        return bool(
            facts.cli_scripts or facts.make_targets or facts.npm_scripts or facts.entrypoints
        )
    if section_id == "data":
        return bool(facts.files)
    return True


def select_sections(
    concrete_archetypes: list[str],
    facts: RepoFacts,
    config: StrataConfig,
) -> list[SectionSpec]:
    """Select, prune, and route recent wHACKiest commits into archetype-adapted sections."""
    keep = set(config.readme.sections_keep)
    ordered_ids: list[str] = ["overview", "quickstart"]

    for arch in concrete_archetypes:
        for sid in ARCHETYPE_SECTIONS.get(arch, ()):
            if sid not in ordered_ids:
                ordered_ids.append(sid)

    if "configuration" not in ordered_ids:
        ordered_ids.append("configuration")

    chosen = [sid for sid in ordered_ids if _should_keep(sid, facts, keep)]
    chosen_set = set(chosen)

    routed: dict[str, list[CommitRecord]] = {sid: [] for sid in chosen}
    for commit in facts.recent_commits:
        if not commit.prefix:
            continue
        targets = COMMIT_ROUTING.get(commit.prefix, ("overview",))
        placed = False
        for target in targets:
            if target in chosen_set:
                routed[target].append(commit)
                placed = True
                break
        if not placed and "overview" in chosen_set:
            routed["overview"].append(commit)

    return [
        SectionSpec(
            section_id=sid,
            title=SECTION_TITLES.get(sid, sid.replace("-", " ").title()),
            commits=routed[sid],
        )
        for sid in chosen
    ]
