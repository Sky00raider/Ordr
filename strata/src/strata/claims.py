"""Extract checkable technical claims from Markdown documents."""

from __future__ import annotations

import re

from strata.types import Claim

_BACKTICK_RE = re.compile(r"`([^`\n]+)`")
_ENV_VAR_RE = re.compile(r"^[A-Z][A-Z0-9_]{3,}$")
_PORT_RE = re.compile(
    r"(?:localhost:|127\.0\.0\.1:|0\.0\.0\.0:|\bport\s+)(\d{2,5})\b",
    re.IGNORECASE,
)
_FLAG_RE = re.compile(r"\s(--[a-z0-9][a-z0-9-]*)\b")
_SHELL_LANGS = frozenset({"", "sh", "bash", "zsh", "shell", "console", "powershell", "pwsh"})

KNOWN_PATH_FILENAMES = frozenset(
    {
        "pyproject.toml",
        "package.json",
        "Makefile",
        "Dockerfile",
        "README.md",
        "PROBLEM.md",
        ".env.example",
        ".strata.toml",
    }
)
PATH_EXTS = (
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".json",
    ".toml",
    ".yml",
    ".yaml",
    ".md",
    ".txt",
    ".html",
    ".css",
    ".sh",
)
IGNORED_ENV_TOKENS = frozenset(
    {
        "README",
        "PROBLEM",
        "CHANGELOG",
        "LICENSE",
        "TODO",
        "NOTE",
        "HTTP",
        "HTTPS",
        "JSON",
        "HTML",
        "YAML",
        "TOML",
        "CRLF",
        "UTF8",
        "TRUE",
        "FALSE",
        "NONE",
        "NULL",
        "HEAD",
        "MAIN",
        "POST",
        "GET",
        "PUT",
        "DELETE",
        "PATCH",
        "YOUR_API_KEY",
        "YOUR_KEY",
        "API_KEY",
        "SECRET_KEY",
        "YOUR_TOKEN",
        "EXAMPLE_VAR",
        "EXAMPLE_TOKEN",
    }
)


def _looks_like_path(token: str) -> bool:
    if " " in token or "://" in token or token.startswith(("http", "<", "--", "$")):
        return False
    clean = token.rstrip("/").split("#", 1)[0]
    if not clean or clean in (".", ".."):
        return False
    if clean in KNOWN_PATH_FILENAMES:
        return True
    if "/" in clean and not clean.startswith("/"):
        return True
    return clean.endswith(PATH_EXTS)


def _first_command_token(line: str) -> tuple[str, str] | None:
    stripped = line.strip()
    if not stripped or stripped.startswith(("#", "//", "<!--", "---")):
        return None
    if stripped.startswith(("$ ", "> ")):
        stripped = stripped[2:].strip()
    parts = stripped.split()
    if not parts:
        return None
    head = parts[0]
    if head in ("python", "python3") and len(parts) >= 3 and parts[1] == "-m":
        return f"python -m {parts[2]}", stripped
    if head in ("npm", "pnpm", "yarn") and len(parts) >= 2:
        if parts[1] == "run" and len(parts) >= 3:
            return f"{head} run {parts[2]}", stripped
        if parts[1] in ("test", "start", "build"):
            return f"{head} {parts[1]}", stripped
    if head == "make" and len(parts) >= 2 and not parts[1].startswith("-"):
        return f"make {parts[1]}", stripped
    if re.match(r"^[A-Za-z][A-Za-z0-9_.-]*$", head):
        return head, stripped
    return None


def extract_claims(markdown: str, *, known_scripts: set[str] | None = None) -> list[Claim]:
    """Extract verifiable `(line_no, raw_token, kind, line_text)` claims from Markdown."""
    claims: list[Claim] = []
    seen: set[tuple[int, str, str]] = set()
    in_fence = False
    fence_lang = ""
    scripts_set = known_scripts or set()

    def add(line_no: int, token: str, kind: str, line_text: str) -> None:
        key = (line_no, token, kind)
        if key not in seen:
            seen.add(key)
            claims.append(Claim(line_no=line_no, raw_token=token, kind=kind, line_text=line_text))  # type: ignore[arg-type]

    for line_no, raw_line in enumerate(markdown.splitlines(), 1):
        stripped = raw_line.strip()
        if stripped.startswith("```"):
            if not in_fence:
                in_fence = True
                fence_lang = stripped[3:].strip().lower()
            else:
                in_fence = False
                fence_lang = ""
            continue

        if in_fence:
            if fence_lang in _SHELL_LANGS:
                cmd = _first_command_token(raw_line)
                if cmd is not None:
                    token, rest = cmd
                    add(line_no, token, "script", raw_line)
                    base_cmd = token.split()[0]
                    if base_cmd in scripts_set or base_cmd == "strata":
                        for flag in _FLAG_RE.findall(rest):
                            add(line_no, f"{base_cmd} {flag}", "flag", raw_line)
                for match in _PORT_RE.finditer(raw_line):
                    add(line_no, match.group(1), "port", raw_line)
            continue

        for match in _BACKTICK_RE.finditer(raw_line):
            token = match.group(1).strip()
            if _ENV_VAR_RE.match(token) and token not in IGNORED_ENV_TOKENS:
                add(line_no, token, "env_var", raw_line)
            elif _looks_like_path(token):
                add(line_no, token.split("#", 1)[0], "path", raw_line)

        for match in _PORT_RE.finditer(raw_line):
            add(line_no, match.group(1), "port", raw_line)

    return claims
