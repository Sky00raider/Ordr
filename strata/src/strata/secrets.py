"""Secret detection, pre-egress diff redaction, and non-blocking PII warnings."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path

from strata.git import get_staged_diff, get_staged_files, normalize_git_path
from strata.rules import match_glob

_BLOCKED_FILE_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "**/.env",
    "**/.env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "credentials*.json",
    "**/credentials*.json",
)

_ALLOWED_ENV_EXAMPLES: tuple[str, ...] = (
    ".env.example",
    ".env.template",
    ".env.sample",
    "**/.env.example",
    "**/.env.template",
    "**/.env.sample",
)

_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("openai_or_anthropic_key", re.compile(r"sk-[A-Za-z0-9_-]{20,}")),
    ("github_token", re.compile(r"ghp_[A-Za-z0-9]{36}")),
    ("github_pat", re.compile(r"github_pat_[A-Za-z0-9_]{20,}")),
    ("aws_access_key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private_key", re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")),
    ("google_oauth_token", re.compile(r"AQ\.[A-Za-z0-9_-]{30,}")),
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z_-]{35}")),
)

_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(?:API_KEY|SECRET_KEY|ACCESS_TOKEN|PRIVATE_KEY|AUTH_TOKEN|PASSWORD)\b"
    r"""\s*[:=]\s*["']?([A-Za-z0-9_./+=-]{20,})["']?"""
)

_PHONE_RE = re.compile(r"(?<!\d)(?:\+?91[- ]?)?[6-9]\d{9}(?!\d)")

_PHONE_IGNORE_GLOBS: tuple[str, ...] = (
    "tests/**",
    "test/**",
    "**/*fixture*",
    "*.md",
    "docs/**",
    "examples/**",
    "catalogue.json",
    "expected.json",
)

_PLACEHOLDER_WORDS = ("example", "placeholder", "dummy", "your_", "changeme", "xxxx", "****")


@dataclass
class SecretFinding:
    """Detected secret or sensitive file staged for commit."""

    kind: str
    file_path: str
    masked_preview: str
    line_no: int | None = None


def mask_secret(token: str) -> str:
    """Return a non-recoverable masked representation (`****`) of a secret."""
    if token.startswith("-----BEGIN"):
        return "-----BEGIN **** PRIVATE KEY-----"
    for prefix in ("sk-", "ghp_", "github_pat_", "AKIA", "AQ.", "AIza"):
        if token.startswith(prefix):
            return f"{prefix}****"
    return "****"


def _shannon_entropy(value: str) -> float:
    if not value:
        return 0.0
    counts: dict[str, int] = {}
    for ch in value:
        counts[ch] = counts.get(ch, 0) + 1
    length = len(value)
    return -sum((c / length) * math.log2(c / length) for c in counts.values())


def _is_placeholder(value: str) -> bool:
    lowered = value.lower()
    return any(word in lowered for word in _PLACEHOLDER_WORDS)


def redact_secrets(
    text: str,
    *,
    file_path: str = "<diff>",
    mask_token: str = "****",
) -> tuple[str, list[SecretFinding]]:
    """Scan text for high-confidence secrets and redact them in-place."""
    findings: list[SecretFinding] = []
    redacted = text

    for kind, pattern in _SECRET_PATTERNS:

        def _replace(match: re.Match[str], _kind: str = kind) -> str:
            raw = match.group(0)
            findings.append(
                SecretFinding(
                    kind=_kind,
                    file_path=file_path,
                    masked_preview=mask_secret(raw),
                )
            )
            return mask_token if mask_token == "****" else f"[REDACTED_SECRET:{_kind}]"

        redacted = pattern.sub(_replace, redacted)

    def _replace_assign(match: re.Match[str]) -> str:
        val = match.group(1)
        if _is_placeholder(val) or _shannon_entropy(val) < 3.4:
            return match.group(0)
        findings.append(
            SecretFinding(
                kind="high_entropy_secret",
                file_path=file_path,
                masked_preview="****",
            )
        )
        token = mask_token if mask_token == "****" else "[REDACTED_SECRET:high_entropy_secret]"
        return match.group(0).replace(val, token)

    redacted = _ASSIGNMENT_RE.sub(_replace_assign, redacted)
    return redacted, findings


def is_blocked_secret_file(path: str) -> bool:
    """Return True if staged path is a sensitive file (`.env`, `.pem`, `.key`, etc.)."""
    norm = normalize_git_path(path)
    for allow in _ALLOWED_ENV_EXAMPLES:
        if match_glob(norm, allow):
            return False
    return any(match_glob(norm, pattern) for pattern in _BLOCKED_FILE_GLOBS)


def _iter_added_diff_lines(diff_text: str) -> list[tuple[str, int, str]]:
    """Extract `(file_path, approx_line_no, line_text)` for added lines in unified diff."""
    results: list[tuple[str, int, str]] = []
    current_file = "<unknown>"
    line_no = 0
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            if target.startswith("b/"):
                target = target[2:]
            if target != "/dev/null":
                current_file = normalize_git_path(target)
            continue
        if line.startswith("--- ") or line.startswith("diff --git "):
            continue
        if line.startswith("@@ "):
            m = re.search(r"\+(\d+)", line)
            line_no = int(m.group(1)) - 1 if m else 0
            continue
        if line.startswith("+"):
            line_no += 1
            results.append((current_file, line_no, line[1:]))
        elif not line.startswith("-"):
            line_no += 1
    return results


def scan_staged_secrets(
    repo_root: Path, staged_files: list[str] | None = None
) -> list[SecretFinding]:
    """Inspect staged files and added diff lines for secrets or `.env` files."""
    files = staged_files if staged_files is not None else get_staged_files(repo_root)
    findings: list[SecretFinding] = []

    for path in files:
        if is_blocked_secret_file(path):
            findings.append(
                SecretFinding(
                    kind="sensitive_file",
                    file_path=path,
                    masked_preview="****",
                )
            )

    diff_text = get_staged_diff(repo_root, unified=0)
    for file_path, line_no, content in _iter_added_diff_lines(diff_text):
        _, line_findings = redact_secrets(content, file_path=file_path)
        for item in line_findings:
            item.line_no = line_no
            findings.append(item)

    return findings


def scan_phone_warnings(repo_root: Path, staged_files: list[str] | None = None) -> list[str]:
    """Return non-blocking warnings for phone-like numbers in staged source diffs."""
    files = staged_files if staged_files is not None else get_staged_files(repo_root)
    check_files = [f for f in files if not any(match_glob(f, pat) for pat in _PHONE_IGNORE_GLOBS)]
    if not check_files:
        return []

    diff_text = get_staged_diff(repo_root, files=check_files, unified=0)
    warnings: list[str] = []
    for file_path, line_no, content in _iter_added_diff_lines(diff_text):
        match = _PHONE_RE.search(content)
        if match:
            warnings.append(f"{file_path}:{line_no}: possible phone number detected (****)")
    return warnings
