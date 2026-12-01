"""Deterministic claim verification against extracted RepoFacts."""

from __future__ import annotations

import re
import sys

from strata.claims import extract_claims
from strata.types import Claim, RepoFacts, VerifiedClaim

SHELL_BUILTINS = frozenset(
    {
        "git",
        "cd",
        "ls",
        "dir",
        "echo",
        "export",
        "set",
        "source",
        "cp",
        "copy",
        "mv",
        "rm",
        "mkdir",
        "cat",
        "curl",
        "python",
        "python3",
        "pip",
        "pip3",
        "uv",
        "docker",
        "docker-compose",
        "uvicorn",
        "npx",
        "node",
        "chmod",
    }
)

IGNORED_PATHS = frozenset({"README.md", "PROBLEM.md"})


def _repo_modules(facts: RepoFacts) -> set[str]:
    """Every module `python -m` can run from this repo: `src/pkg/mod.py` -> `pkg.mod`,
    `src/pkg/__main__.py` -> `pkg`, and the same for top-level packages without `src/`."""
    mods: set[str] = set()
    for f in facts.files:
        if not f.endswith(".py"):
            continue
        rel = f[4:] if f.startswith("src/") else f
        parts = rel[:-3].split("/")
        if parts[-1] == "__main__":
            parts = parts[:-1]
        elif parts[-1] == "__init__":
            continue
        if parts and all(p.isidentifier() for p in parts):
            mods.add(".".join(parts))
    return mods


def _known_scripts(facts: RepoFacts) -> set[str]:
    scripts = set(facts.cli_scripts) | set(facts.test_commands)
    scripts.update(f"make {t}" for t in facts.make_targets)
    scripts.update(f"npm run {s}" for s in facts.npm_scripts)
    for mod in _repo_modules(facts):
        scripts.add(f"python -m {mod}")
    return scripts


_PY_M = re.compile(r"^python3?\s+-m\s+([A-Za-z_][\w.]*)")


def _outside_module(token: str, facts: RepoFacts) -> bool:
    """`python -m X` where X is Python's own (venv, pip, http.server) or an installed
    dependency (pytest, uvicorn): not a repo claim, so it is not checked."""
    m = _PY_M.match(token)
    if not m:
        return False
    top = m.group(1).split(".")[0]
    deps = {d.lower().replace("-", "_") for d in facts.dependencies.get("python", [])}
    return top in sys.stdlib_module_names or top in {"pip", "pytest"} or top.lower() in deps


def _verify_one(claim: Claim, facts: RepoFacts, scripts: set[str]) -> VerifiedClaim:
    token = claim.raw_token
    if claim.kind == "path":
        norm = token.rstrip("/").replace("\\", "/")
        if norm in IGNORED_PATHS:
            return VerifiedClaim(claim=claim, status="unknown")
        if norm in facts.files:
            return VerifiedClaim(claim=claim, status="supported", source=norm)
        if any(f.startswith(norm + "/") for f in facts.files):
            return VerifiedClaim(claim=claim, status="supported", source=f"{norm}/")
        return VerifiedClaim(claim=claim, status="missing")

    if claim.kind == "env_var":
        if token in facts.env_vars:
            return VerifiedClaim(
                claim=claim,
                status="supported",
                source=facts.sources.get(token, ".env.example"),
            )
        return VerifiedClaim(claim=claim, status="missing")

    if claim.kind == "port":
        port_num = int(token)
        if port_num in facts.ports:
            return VerifiedClaim(
                claim=claim,
                status="supported",
                source=facts.sources.get(str(port_num), "source"),
            )
        return VerifiedClaim(claim=claim, status="missing")

    if claim.kind == "script":
        head = token.split()[0]
        m = _PY_M.match(token)
        if m and f"python -m {m.group(1)}" in scripts:
            return VerifiedClaim(claim=claim, status="supported", source=f"python -m {m.group(1)}")
        if _outside_module(token, facts):
            return VerifiedClaim(claim=claim, status="unknown")
        if token in scripts:
            return VerifiedClaim(
                claim=claim,
                status="supported",
                source=facts.sources.get(token, "repo"),
            )
        if head in SHELL_BUILTINS and not token.startswith(("make ", "npm ", "python -m ")):
            return VerifiedClaim(claim=claim, status="unknown")
        return VerifiedClaim(claim=claim, status="missing")

    if claim.kind == "flag":
        return VerifiedClaim(claim=claim, status="unknown")

    return VerifiedClaim(claim=claim, status="unknown")


def verify_markdown(
    markdown: str,
    facts: RepoFacts,
) -> tuple[list[VerifiedClaim], list[VerifiedClaim], list[VerifiedClaim], float]:
    """Verify claims in `markdown` against `facts`.

    Returns `(supported, missing, unknown, fact_match)`.
    """
    scripts = _known_scripts(facts)
    claims = extract_claims(markdown, known_scripts=set(facts.cli_scripts))
    supported: list[VerifiedClaim] = []
    missing: list[VerifiedClaim] = []
    unknown: list[VerifiedClaim] = []

    for claim in claims:
        vc = _verify_one(claim, facts, scripts)
        if vc.status == "supported":
            supported.append(vc)
        elif vc.status == "missing":
            missing.append(vc)
        else:
            unknown.append(vc)

    denom = len(supported) + len(missing)
    fact_match = len(supported) / denom if denom else 1.0
    return supported, missing, unknown, fact_match
