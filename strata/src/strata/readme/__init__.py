"""Personalized, fact-verified README generation (Innovation #1)."""

from strata.readme.archetype import detect_archetype, detect_archetypes
from strata.readme.markers import apply_sections, parse_markers
from strata.readme.render import build_pr_body, generate_readme

__all__ = [
    "apply_sections",
    "build_pr_body",
    "detect_archetype",
    "detect_archetypes",
    "generate_readme",
    "parse_markers",
]
