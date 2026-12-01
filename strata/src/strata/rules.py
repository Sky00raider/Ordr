"""Deterministic prefix classification rules for unambiguous repository changes."""

from __future__ import annotations

import ast
import re
from functools import lru_cache

from strata.git import normalize_git_path
from strata.types import WHACKIEST_PREFIXES, StrataConfig

_DOC_PATTERNS: tuple[str, ...] = (
    "*.md",
    "*.mdx",
    "*.rst",
    "docs/**",
    "LICENSE*",
    "COPYING*",
    "CHANGELOG*",
)

_TEST_PATTERNS: tuple[str, ...] = (
    "tests/**",
    "test/**",
    "**/tests/**",
    "**/test/**",
    "*_test.*",
    "test_*.*",
    "*.test.*",
    "*.spec.*",
    "conftest.py",
    "**/conftest.py",
)

_BLUEPRINT_PATTERNS: tuple[str, ...] = (
    ".github/**",
    "Dockerfile*",
    "docker-compose*",
    "compose.yaml",
    "compose.yml",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "Makefile",
    ".pre-commit-config.yaml",
    ".pre-commit-hooks.yaml",
    ".gitignore",
    ".strata.toml",
)


@lru_cache(maxsize=256)
def _compile_glob(pattern: str) -> re.Pattern[str]:
    """Translate a POSIX glob (including `**`) into an anchored regex."""
    norm = normalize_git_path(pattern)
    out = ["^"]
    i = 0
    n = len(norm)
    while i < n:
        ch = norm[i]
        if ch == "*":
            if i + 1 < n and norm[i + 1] == "*":
                if i + 2 < n and norm[i + 2] == "/":
                    out.append("(?:.+/)?")
                    i += 3
                    continue
                out.append(".*")
                i += 2
                continue
            out.append("[^/]*")
        elif ch == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(ch))
        i += 1
    out.append("$")
    return re.compile("".join(out))


def match_glob(path: str, pattern: str) -> bool:
    """Return True if a repository-relative path matches a POSIX glob.

    Patterns without a `/` match against the path basename at any depth (gitignore-style).
    """
    norm_path = normalize_git_path(path)
    norm_pat = normalize_git_path(pattern)
    if "/" not in norm_pat:
        basename = norm_path.rsplit("/", 1)[-1]
        return bool(_compile_glob(norm_pat).match(basename))
    return bool(_compile_glob(norm_pat).match(norm_path))


def classify_file_by_rules(path: str, config: StrataConfig) -> str | None:
    """Return a deterministic wHACKiest prefix for a single file path, or None."""
    norm = normalize_git_path(path)
    if not norm:
        return None

    for pattern, prefix in config.classify.paths.items():
        if prefix in WHACKIEST_PREFIXES and match_glob(norm, pattern):
            return prefix

    for pattern in _DOC_PATTERNS:
        if match_glob(norm, pattern):
            return "scribble"

    for pattern in _TEST_PATTERNS:
        if match_glob(norm, pattern):
            return "checkpoint"

    for pattern in _BLUEPRINT_PATTERNS:
        if match_glob(norm, pattern):
            return "blueprint"

    return None


def classify_files_by_rules(files: list[str], config: StrataConfig) -> str | None:
    """Return a locked wHACKiest prefix (confidence 1.0) if rules are unambiguous, else None."""
    if not files:
        return None

    matched: set[str] = set()
    for file_path in files:
        prefix = classify_file_by_rules(file_path, config)
        if prefix is None:
            return None
        matched.add(prefix)
        if len(matched) > 1:
            return None

    return next(iter(matched))


def _strip_python_docstrings(tree: ast.AST) -> ast.AST:
    """Return a copy of `tree` with module/class/function docstrings removed."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                node.body = node.body[1:]
    return tree


def is_python_docstring_or_comment_only(head_src: str | None, staged_src: str | None) -> bool:
    """Return True when two Python sources differ only in comments or docstrings."""
    if head_src is None or staged_src is None:
        return False
    if head_src == staged_src:
        return False
    try:
        head_tree = _strip_python_docstrings(ast.parse(head_src))
        staged_tree = _strip_python_docstrings(ast.parse(staged_src))
    except SyntaxError:
        return False
    return ast.dump(head_tree, include_attributes=False) == ast.dump(
        staged_tree, include_attributes=False
    )
