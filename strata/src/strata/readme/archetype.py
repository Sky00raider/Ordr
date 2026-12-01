"""Project archetype detection from RepoFacts signals, PROBLEM.md, and commit profile."""

from __future__ import annotations

import re

from strata.types import RepoFacts, StrataConfig

VALID_ARCHETYPES = ("ai-ml", "fintech", "web-app", "dev-tool")

PROBLEM_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ai-ml": (
        "model",
        "llm",
        "ml",
        "training",
        "dataset",
        "inference",
        "churn",
        "embedding",
        "eval",
    ),
    "fintech": (
        "upi",
        "payment",
        "checkout",
        "mandate",
        "fintech",
        "merchant",
        "paise",
        "wallet",
        "escrow",
        "payout",
        "settlement",
        "transaction",
        "ledger",
        "billing",
    ),
    "web-app": ("web", "dashboard", "frontend", "react", "html", "webhook", "browser", "ui"),
    "dev-tool": (
        "cli",
        "hook",
        "github action",
        "linter",
        "sdk",
        "commit",
        "readme",
        "developer tool",
    ),
}


def _has_word(text: str, keyword: str) -> bool:
    return re.search(rf"\b{re.escape(keyword)}s?\b", text) is not None


def detect_archetypes(
    facts: RepoFacts,
    problem_text: str = "",
    *,
    config: StrataConfig | None = None,
) -> tuple[str, list[str]]:
    """Return `(archetype_label, concrete_archetypes)`.

    If `config.project.archetype` is forced (not `"auto"`), returns `(forced, [forced])`.
    Otherwise scores each archetype and returns `"mixed"` when a runner-up is within 30% of top.
    """
    if config and config.project.archetype in VALID_ARCHETYPES:
        forced = config.project.archetype
        return forced, [forced]

    lower_problem = problem_text.lower()
    scores: dict[str, float] = {
        "ai-ml": float(facts.signals.get("ml", 0)),
        "fintech": float(facts.signals.get("payments", 0)),
        "web-app": float(facts.signals.get("web", 0)),
        "dev-tool": float(facts.signals.get("cli", 0)),
    }

    for arch, keywords in PROBLEM_KEYWORDS.items():
        # Whole words only: a plain substring test counted "ui" in "build" and "ml" in "html",
        # which made almost every project look like a web app (found on the fintech demo).
        scores[arch] += sum(1.5 for kw in keywords if _has_word(lower_problem, kw))

    scores["ai-ml"] += facts.commit_profile.get("brainwave", 0) * 1.5
    scores["web-app"] += facts.commit_profile.get("polish", 0) * 1.5

    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], VALID_ARCHETYPES.index(kv[0])))
    top_name, top_score = ranked[0]
    second_name, second_score = ranked[1]

    if top_score <= 0:
        return "dev-tool", ["dev-tool"]
    if second_score > 0 and second_score >= 0.7 * top_score:
        return "mixed", [top_name, second_name]
    return top_name, [top_name]


def detect_archetype(
    facts: RepoFacts,
    problem_text: str = "",
    *,
    config: StrataConfig | None = None,
) -> str:
    """Return the single archetype label (`ai-ml`, `fintech`, `web-app`, `dev-tool`, or `mixed`)."""
    label, _ = detect_archetypes(facts, problem_text, config=config)
    return label
