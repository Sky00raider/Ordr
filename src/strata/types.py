"""Shared dataclasses and configuration schemas for Strata."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

WHACKIEST_PREFIXES: tuple[str, ...] = (
    "whack",
    "unbreak",
    "polish",
    "brainwave",
    "experiment",
    "blueprint",
    "scribble",
    "tune",
    "checkpoint",
)

PREFIX_PURPOSE: dict[str, str] = {
    "whack": "New features",
    "unbreak": "Bug fixes",
    "polish": "UI/UX improvements",
    "brainwave": "AI/ML implementations",
    "experiment": "Experiments and prototypes",
    "blueprint": "Architecture and refactoring",
    "scribble": "Documentation",
    "tune": "Performance improvements",
    "checkpoint": "Testing and validation",
}


@dataclass
class CommitRecord:
    """Parsed metadata for a single wHACKiest-style git commit."""

    sha: str
    prefix: str
    subject: str
    date: str
    files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommitRecord:
        return cls(
            sha=str(data.get("sha", "")),
            prefix=str(data.get("prefix", "")),
            subject=str(data.get("subject", "")),
            date=str(data.get("date", "")),
            files=list(data.get("files", [])),
        )


@dataclass
class RepoFacts:
    """Deterministic structural facts extracted from a repository."""

    files: list[str] = field(default_factory=list)
    languages: dict[str, int] = field(default_factory=dict)
    dependencies: dict[str, list[str]] = field(default_factory=dict)
    cli_scripts: list[str] = field(default_factory=list)
    make_targets: list[str] = field(default_factory=list)
    npm_scripts: list[str] = field(default_factory=list)
    env_vars: list[str] = field(default_factory=list)
    ports: list[int] = field(default_factory=list)
    entrypoints: list[str] = field(default_factory=list)
    test_commands: list[str] = field(default_factory=list)
    signals: dict[str, int] = field(default_factory=dict)
    commit_profile: dict[str, int] = field(default_factory=dict)
    recent_commits: list[CommitRecord] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "files": list(self.files),
            "languages": dict(self.languages),
            "dependencies": {k: list(v) for k, v in self.dependencies.items()},
            "cli_scripts": list(self.cli_scripts),
            "make_targets": list(self.make_targets),
            "npm_scripts": list(self.npm_scripts),
            "env_vars": list(self.env_vars),
            "ports": list(self.ports),
            "entrypoints": list(self.entrypoints),
            "test_commands": list(self.test_commands),
            "signals": dict(self.signals),
            "commit_profile": dict(self.commit_profile),
            "recent_commits": [c.to_dict() for c in self.recent_commits],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RepoFacts:
        return cls(
            files=list(data.get("files", [])),
            languages=dict(data.get("languages", {})),
            dependencies={k: list(v) for k, v in data.get("dependencies", {}).items()},
            cli_scripts=list(data.get("cli_scripts", [])),
            make_targets=list(data.get("make_targets", [])),
            npm_scripts=list(data.get("npm_scripts", [])),
            env_vars=list(data.get("env_vars", [])),
            ports=[int(p) for p in data.get("ports", [])],
            entrypoints=list(data.get("entrypoints", [])),
            test_commands=list(data.get("test_commands", [])),
            signals=dict(data.get("signals", {})),
            commit_profile=dict(data.get("commit_profile", {})),
            recent_commits=[CommitRecord.from_dict(c) for c in data.get("recent_commits", [])],
        )


@dataclass
class Claim:
    """Checkable technical claim extracted from Markdown documentation."""

    line_no: int
    raw_token: str
    kind: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Claim:
        return cls(
            line_no=int(data.get("line_no", 0)),
            raw_token=str(data.get("raw_token", "")),
            kind=str(data.get("kind", "")),
        )


@dataclass
class VerifiedClaim:
    """Verification outcome of a Claim against RepoFacts."""

    claim: Claim
    status: str  # "Supported" | "Missing" | "Unknown"
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim": self.claim.to_dict(),
            "status": self.status,
            "source": self.source,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VerifiedClaim:
        return cls(
            claim=Claim.from_dict(data.get("claim", {})),
            status=str(data.get("status", "Unknown")),
            source=str(data.get("source", "")),
        )


@dataclass
class DriftResult:
    """Git provenance identifying which commit broke a Missing claim."""

    claim: Claim
    commit_sha: str = ""
    author: str = ""
    date: str = ""
    subject: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim": self.claim.to_dict(),
            "commit_sha": self.commit_sha,
            "author": self.author,
            "date": self.date,
            "subject": self.subject,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DriftResult:
        return cls(
            claim=Claim.from_dict(data.get("claim", {})),
            commit_sha=str(data.get("commit_sha", "")),
            author=str(data.get("author", "")),
            date=str(data.get("date", "")),
            subject=str(data.get("subject", "")),
            note=str(data.get("note", "")),
        )


@dataclass
class AuditReport:
    """Repository audit summary produced by `strata audit`."""

    trust_score: int
    facts_only: bool
    fact_match: float
    honesty_ratio: float | None
    facts: RepoFacts
    stale_claims: list[DriftResult] = field(default_factory=list)
    undocumented: list[str] = field(default_factory=list)
    honesty_mismatches: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "trust_score": self.trust_score,
            "facts_only": self.facts_only,
            "fact_match": self.fact_match,
            "honesty_ratio": self.honesty_ratio,
            "facts": self.facts.to_dict(),
            "stale_claims": [d.to_dict() for d in self.stale_claims],
            "undocumented": list(self.undocumented),
            "honesty_mismatches": list(self.honesty_mismatches),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AuditReport:
        return cls(
            trust_score=int(data.get("trust_score", 0)),
            facts_only=bool(data.get("facts_only", True)),
            fact_match=float(data.get("fact_match", 1.0)),
            honesty_ratio=data.get("honesty_ratio"),
            facts=RepoFacts.from_dict(data.get("facts", {})),
            stale_claims=[DriftResult.from_dict(d) for d in data.get("stale_claims", [])],
            undocumented=list(data.get("undocumented", [])),
            honesty_mismatches=list(data.get("honesty_mismatches", [])),
        )


@dataclass
class SplitGroup:
    """Group of staged files sharing one inferred wHACKiest prefix."""

    prefix: str
    files: list[str] = field(default_factory=list)
    added_lines: int = 0
    deleted_lines: int = 0
    percentage: float = 0.0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SplitGroup:
        return cls(
            prefix=str(data.get("prefix", "")),
            files=list(data.get("files", [])),
            added_lines=int(data.get("added_lines", 0)),
            deleted_lines=int(data.get("deleted_lines", 0)),
            percentage=float(data.get("percentage", 0.0)),
            reason=str(data.get("reason", "")),
        )


@dataclass
class ClassificationResult:
    """Output of hybrid commit classification over staged changes."""

    primary: str
    description: str
    source: str  # "rules" | "llm" | "offline-fallback"
    confidence: float
    is_mixed: bool = False
    groups: list[SplitGroup] = field(default_factory=list)
    secondary: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    redacted_secrets: list[str] = field(default_factory=list)

    @property
    def commit_line(self) -> str:
        return f"{self.primary}: {self.description}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "primary": self.primary,
            "description": self.description,
            "source": self.source,
            "confidence": self.confidence,
            "is_mixed": self.is_mixed,
            "groups": [g.to_dict() for g in self.groups],
            "secondary": list(self.secondary),
            "reasons": list(self.reasons),
            "evidence": list(self.evidence),
            "redacted_secrets": list(self.redacted_secrets),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ClassificationResult:
        return cls(
            primary=str(data.get("primary", "whack")),
            description=str(data.get("description", "")),
            source=str(data.get("source", "offline-fallback")),
            confidence=float(data.get("confidence", 0.0)),
            is_mixed=bool(data.get("is_mixed", False)),
            groups=[SplitGroup.from_dict(g) for g in data.get("groups", [])],
            secondary=list(data.get("secondary", [])),
            reasons=list(data.get("reasons", [])),
            evidence=list(data.get("evidence", [])),
            redacted_secrets=list(data.get("redacted_secrets", [])),
        )


@dataclass
class ProjectConfig:
    problem: str = "PROBLEM.md"
    archetype: str = "auto"


@dataclass
class ClassifyConfig:
    paths: dict[str, str] = field(default_factory=dict)
    llm: bool = True
    max_diff_bytes: int = 12288


@dataclass
class HooksConfig:
    strict: bool = False
    protected: list[str] = field(default_factory=list)


@dataclass
class ReadmeConfig:
    claims_warn: list[str] = field(default_factory=lambda: ["first", "only", "proves"])
    sections_keep: list[str] = field(default_factory=list)
    commit_window: int = 30


@dataclass
class StrataConfig:
    """Typed `.strata.toml` configuration with safe defaults."""

    project: ProjectConfig = field(default_factory=ProjectConfig)
    classify: ClassifyConfig = field(default_factory=ClassifyConfig)
    hooks: HooksConfig = field(default_factory=HooksConfig)
    readme: ReadmeConfig = field(default_factory=ReadmeConfig)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StrataConfig:
        proj = data.get("project", {}) or {}
        cls_cfg = data.get("classify", {}) or {}
        hooks = data.get("hooks", {}) or {}
        readme = data.get("readme", {}) or {}
        return cls(
            project=ProjectConfig(
                problem=str(proj.get("problem", "PROBLEM.md")),
                archetype=str(proj.get("archetype", "auto")),
            ),
            classify=ClassifyConfig(
                paths={str(k): str(v) for k, v in (cls_cfg.get("paths") or {}).items()},
                llm=bool(cls_cfg.get("llm", True)),
                max_diff_bytes=int(cls_cfg.get("max_diff_bytes", 12288)),
            ),
            hooks=HooksConfig(
                strict=bool(hooks.get("strict", False)),
                protected=[str(p) for p in (hooks.get("protected") or [])],
            ),
            readme=ReadmeConfig(
                claims_warn=[
                    str(w) for w in readme.get("claims_warn", ["first", "only", "proves"])
                ],
                sections_keep=[str(s) for s in (readme.get("sections_keep") or [])],
                commit_window=int(readme.get("commit_window", 30)),
            ),
        )
