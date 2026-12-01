"""Frozen shared contracts for Strata v2 (Phase 0)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal

WHACK_PREFIXES: tuple[str, ...] = (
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

WHACKIEST_PREFIXES: tuple[str, ...] = WHACK_PREFIXES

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

ClaimKind = Literal["path", "env_var", "script", "flag", "port"]
ClaimStatus = Literal["supported", "missing", "unknown"]
Archetype = Literal["ai-ml", "fintech", "web-app", "dev-tool", "mixed"]


@dataclass
class CommitRecord:
    sha: str
    prefix: str | None
    subject: str
    date: str
    files: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommitRecord:
        return cls(
            sha=str(data["sha"]),
            prefix=data.get("prefix"),
            subject=str(data["subject"]),
            date=str(data["date"]),
            files=list(data.get("files", [])),
        )


@dataclass
class RepoFacts:
    files: list[str] = field(default_factory=list)
    languages: dict[str, int] = field(default_factory=dict)
    dependencies: dict[str, list[str]] = field(default_factory=lambda: {"python": [], "node": []})
    cli_scripts: list[str] = field(default_factory=list)
    make_targets: list[str] = field(default_factory=list)
    npm_scripts: list[str] = field(default_factory=list)
    env_vars: list[str] = field(default_factory=list)
    ports: list[int] = field(default_factory=list)
    entrypoints: list[str] = field(default_factory=list)
    test_commands: list[str] = field(default_factory=list)
    signals: dict[str, int] = field(
        default_factory=lambda: {"ml": 0, "payments": 0, "web": 0, "cli": 0}
    )
    commit_profile: dict[str, int] = field(default_factory=dict)
    recent_commits: list[CommitRecord] = field(default_factory=list)
    # Exact provenance for audit output, e.g. {"CHANNEL": ".env.example:84"}
    sources: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("sources", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RepoFacts:
        return cls(
            files=list(data.get("files", [])),
            languages=dict(data.get("languages", {})),
            dependencies=dict(data.get("dependencies", {"python": [], "node": []})),
            cli_scripts=list(data.get("cli_scripts", [])),
            make_targets=list(data.get("make_targets", [])),
            npm_scripts=list(data.get("npm_scripts", [])),
            env_vars=list(data.get("env_vars", [])),
            ports=list(data.get("ports", [])),
            entrypoints=list(data.get("entrypoints", [])),
            test_commands=list(data.get("test_commands", [])),
            signals=dict(data.get("signals", {"ml": 0, "payments": 0, "web": 0, "cli": 0})),
            commit_profile=dict(data.get("commit_profile", {})),
            recent_commits=[CommitRecord.from_dict(c) for c in data.get("recent_commits", [])],
            sources=dict(data.get("sources", {})),
        )


@dataclass
class Claim:
    line_no: int
    raw_token: str
    kind: ClaimKind
    line_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Claim:
        return cls(**data)


@dataclass
class DriftResult:
    token: str
    sha: str | None = None
    author: str | None = None
    date: str | None = None
    subject: str | None = None
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DriftResult:
        return cls(**data)


@dataclass
class VerifiedClaim:
    claim: Claim
    status: ClaimStatus
    source: str | None = None
    drift: DriftResult | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "claim": self.claim.to_dict(),
            "status": self.status,
            "source": self.source,
            "drift": self.drift.to_dict() if self.drift else None,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> VerifiedClaim:
        drift_raw = data.get("drift")
        return cls(
            claim=Claim.from_dict(data["claim"]),
            status=data["status"],
            source=data.get("source"),
            drift=DriftResult.from_dict(drift_raw) if drift_raw else None,
        )


@dataclass
class AuditReport:
    target: str
    trust_score: int
    facts_only: bool
    fact_match: float
    honesty: float | None
    decided_commits: int
    archetype: str
    top_languages: list[str]
    commit_profile: dict[str, int]
    supported: list[VerifiedClaim] = field(default_factory=list)
    missing: list[VerifiedClaim] = field(default_factory=list)
    unknown: list[VerifiedClaim] = field(default_factory=list)
    undocumented_facts: list[str] = field(default_factory=list)
    honesty_mismatches: list[dict[str, str]] = field(default_factory=list)
    badge_markdown: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "trust_score": self.trust_score,
            "facts_only": self.facts_only,
            "fact_match": self.fact_match,
            "honesty": self.honesty,
            "decided_commits": self.decided_commits,
            "archetype": self.archetype,
            "top_languages": self.top_languages,
            "commit_profile": self.commit_profile,
            "supported": [v.to_dict() for v in self.supported],
            "missing": [v.to_dict() for v in self.missing],
            "unknown": [v.to_dict() for v in self.unknown],
            "undocumented_facts": self.undocumented_facts,
            "honesty_mismatches": self.honesty_mismatches,
            "badge_markdown": self.badge_markdown,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AuditReport:
        return cls(
            target=str(data["target"]),
            trust_score=int(data["trust_score"]),
            facts_only=bool(data["facts_only"]),
            fact_match=float(data["fact_match"]),
            honesty=data.get("honesty"),
            decided_commits=int(data.get("decided_commits", 0)),
            archetype=str(data.get("archetype", "dev-tool")),
            top_languages=list(data.get("top_languages", [])),
            commit_profile=dict(data.get("commit_profile", {})),
            supported=[VerifiedClaim.from_dict(v) for v in data.get("supported", [])],
            missing=[VerifiedClaim.from_dict(v) for v in data.get("missing", [])],
            unknown=[VerifiedClaim.from_dict(v) for v in data.get("unknown", [])],
            undocumented_facts=list(data.get("undocumented_facts", [])),
            honesty_mismatches=list(data.get("honesty_mismatches", [])),
            badge_markdown=str(data.get("badge_markdown", "")),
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

    @property
    def lines_changed(self) -> int:
        return self.added_lines + self.deleted_lines

    @property
    def share(self) -> float:
        return self.percentage

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SplitGroup:
        return cls(
            prefix=str(data.get("prefix", "")),
            files=list(data.get("files", [])),
            added_lines=int(data.get("added_lines", data.get("lines_changed", 0))),
            deleted_lines=int(data.get("deleted_lines", 0)),
            percentage=float(data.get("percentage", data.get("share", 0.0))),
            reason=str(data.get("reason", "")),
        )


@dataclass
class ClassificationResult:
    """Output of hybrid commit classification over staged changes."""

    primary: str
    description: str
    confidence: float
    source: str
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
            **asdict(self),
            "groups": [g.to_dict() for g in self.groups],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ClassificationResult:
        return cls(
            primary=str(data.get("primary", "whack")),
            description=str(data.get("description", "")),
            confidence=float(data.get("confidence", 0.0)),
            source=str(data.get("source", "offline-fallback")),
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
    claims_warn: list[str] = field(default_factory=list)
    sections_keep: list[str] = field(default_factory=list)
    commit_window: int = 30
    # The file the generator reads markers from and writes to. Another path (for example
    # docs/README.strata.md) leaves the hand-written README.md untouched.
    path: str = "README.md"


@dataclass
class StrataConfig:
    project: ProjectConfig = field(default_factory=ProjectConfig)
    classify: ClassifyConfig = field(default_factory=ClassifyConfig)
    hooks: HooksConfig = field(default_factory=HooksConfig)
    readme: ReadmeConfig = field(default_factory=ReadmeConfig)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StrataConfig:
        return cls(
            project=ProjectConfig(**data.get("project", {})),
            classify=ClassifyConfig(**data.get("classify", {})),
            hooks=HooksConfig(**data.get("hooks", {})),
            readme=ReadmeConfig(**data.get("readme", {})),
        )
