"""Deterministic repository fact extraction (local working tree or bare clone)."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from strata.commits import parse_commits
from strata.config import load_config
from strata.git import is_bare_repo, list_repo_files, read_repo_file, resolve_repo_root
from strata.types import RepoFacts

EXT_TO_LANG: dict[str, str] = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".jsx": "javascript",
    ".go": "go",
    ".rs": "rust",
    ".java": "java",
    ".rb": "ruby",
    ".sh": "shell",
    ".sql": "sql",
    ".html": "html",
    ".css": "css",
}

_DEP_NAME_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)")
_ENV_LINE_RE = re.compile(r"^\s*([A-Z][A-Z0-9_]{2,})\s*=")
_PY_ENV_RE = re.compile(r"""os\.(?:environ(?:\.get)?|getenv)\(\s*["']([A-Z][A-Z0-9_]{2,})["']""")
_JS_ENV_RE = re.compile(r"""process\.env\.([A-Z][A-Z0-9_]{2,})""")
_MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.-]*):")
_PORT_RE = re.compile(
    r"(?:EXPOSE\s+|port\s*[:=]\s*|localhost:|127\.0\.0\.1:|0\.0\.0\.0:)(\d{2,5})\b",
    re.IGNORECASE,
)

ML_DEPS = frozenset(
    {"torch", "tensorflow", "scikit-learn", "sklearn", "xgboost", "lightgbm", "transformers"}
)
PAYMENTS_DEPS = frozenset({"stripe", "razorpay", "paypal", "paytm", "upi"})
WEB_DEPS = frozenset(
    {"fastapi", "flask", "django", "starlette", "express", "react", "next", "vite"}
)
CLI_DEPS = frozenset({"click", "typer", "argparse", "rich"})


def _clean_dep_name(spec: str) -> str | None:
    match = _DEP_NAME_RE.match(spec)
    return match.group(1).lower() if match else None


def _add_unique(target: list[str], value: str) -> None:
    if value and value not in target:
        target.append(value)


def _add_source(sources: dict[str, str], key: str, loc: str) -> None:
    sources.setdefault(key, loc)


def _scan_pyproject(
    content: str,
    facts: RepoFacts,
) -> None:
    try:
        data = tomllib.loads(content)
    except tomllib.TOMLDecodeError:
        return
    project = data.get("project", {})
    for spec in project.get("dependencies", []):
        name = _clean_dep_name(str(spec))
        if name:
            _add_unique(facts.dependencies["python"], name)
            _add_source(facts.sources, name, "pyproject.toml")
    for group in project.get("optional-dependencies", {}).values():
        if isinstance(group, list):
            for spec in group:
                name = _clean_dep_name(str(spec))
                if name:
                    _add_unique(facts.dependencies["python"], name)
                    _add_source(facts.sources, name, "pyproject.toml")
    for script in project.get("scripts", {}):
        _add_unique(facts.cli_scripts, str(script))
        _add_source(facts.sources, str(script), "pyproject.toml")


def _scan_requirements(content: str, rel_path: str, facts: RepoFacts) -> None:
    for line in content.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped or stripped.startswith("-"):
            continue
        name = _clean_dep_name(stripped)
        if name:
            _add_unique(facts.dependencies["python"], name)
            _add_source(facts.sources, name, rel_path)


def _scan_package_json(content: str, rel_path: str, facts: RepoFacts) -> None:
    try:
        data = json.loads(content)
    except ValueError:
        return
    if not isinstance(data, dict):
        return
    for section in ("dependencies", "devDependencies"):
        deps = data.get(section, {})
        if isinstance(deps, dict):
            for name in deps:
                _add_unique(facts.dependencies["node"], str(name).lower())
                _add_source(facts.sources, str(name).lower(), rel_path)
    scripts = data.get("scripts", {})
    if isinstance(scripts, dict):
        for name in scripts:
            _add_unique(facts.npm_scripts, str(name))
            _add_source(facts.sources, f"npm run {name}", rel_path)
        if "test" in scripts:
            _add_unique(facts.test_commands, "npm test")
            _add_source(facts.sources, "npm test", rel_path)
    bin_field = data.get("bin")
    if isinstance(bin_field, dict):
        for name in bin_field:
            _add_unique(facts.cli_scripts, str(name))
            _add_source(facts.sources, str(name), rel_path)
    elif isinstance(bin_field, str) and isinstance(data.get("name"), str):
        _add_unique(facts.cli_scripts, data["name"])
        _add_source(facts.sources, data["name"], rel_path)
    if isinstance(data.get("main"), str):
        _add_unique(facts.entrypoints, data["main"])


def _scan_env_file(content: str, rel_path: str, facts: RepoFacts) -> None:
    for idx, line in enumerate(content.splitlines(), 1):
        match = _ENV_LINE_RE.match(line)
        if match:
            var = match.group(1)
            _add_unique(facts.env_vars, var)
            _add_source(facts.sources, var, f"{rel_path}:{idx}")


def _scan_makefile(content: str, rel_path: str, facts: RepoFacts) -> None:
    for idx, line in enumerate(content.splitlines(), 1):
        match = _MAKE_TARGET_RE.match(line)
        if match:
            target = match.group(1)
            if not target.startswith("."):
                _add_unique(facts.make_targets, target)
                _add_source(facts.sources, f"make {target}", f"{rel_path}:{idx}")


def _scan_source_file(content: str, rel_path: str, facts: RepoFacts) -> None:
    lower = rel_path.lower()
    is_test = lower.startswith("tests/") or "/tests/" in lower or lower.endswith("_test.py")
    for idx, line in enumerate(content.splitlines(), 1):
        for pattern in (_PY_ENV_RE, _JS_ENV_RE):
            for match in pattern.finditer(line):
                var = match.group(1)
                _add_unique(facts.env_vars, var)
                _add_source(facts.sources, var, f"{rel_path}:{idx}")
        if not is_test and (
            lower.endswith((".py", ".yml", ".yaml", ".toml", ".json", ".js", ".ts"))
            or Path(lower).name.startswith("dockerfile")
        ):
            for match in _PORT_RE.finditer(line):
                port = int(match.group(1))
                if 80 <= port <= 65535:
                    if port not in facts.ports:
                        facts.ports.append(port)
                    _add_source(facts.sources, str(port), f"{rel_path}:{idx}")
    if lower.endswith(".py") and not is_test:
        if 'if __name__ == "__main__":' in content or "if __name__ == '__main__':" in content:
            _add_unique(facts.entrypoints, rel_path)
        if Path(lower).name == "__main__.py":
            _add_unique(facts.entrypoints, rel_path)


def _compute_signals(facts: RepoFacts) -> dict[str, int]:
    py_deps = set(facts.dependencies["python"])
    node_deps = set(facts.dependencies["node"])
    all_deps = py_deps | node_deps
    joined = " ".join(facts.files + facts.env_vars).lower()

    ml = sum(2 for d in all_deps if d in ML_DEPS)
    ml += sum(1 for kw in ("model", "train", "predict", "dataset", "churn", "eval") if kw in joined)

    payments = sum(2 for d in all_deps if d in PAYMENTS_DEPS)
    payments += sum(
        1
        for kw in ("upi", "paise", "payment", "checkout", "mandate", "fintech", "ledger", "invoice")
        if kw in joined
    )

    web = sum(2 for d in all_deps if d in WEB_DEPS)
    web += sum(
        1 for kw in ("webhook", "server", "route", "frontend", "html", "css", "app") if kw in joined
    )

    cli = sum(2 for d in all_deps if d in CLI_DEPS) + len(facts.cli_scripts) * 2
    cli += 1 if "cli" in joined else 0
    return {"ml": ml, "payments": payments, "web": web, "cli": cli}


def extract_facts(
    repo_path: Path | None = None,
    *,
    commit_window: int | None = None,
) -> RepoFacts:
    """Extract deterministic `RepoFacts` from a working tree or bare git repository."""
    root = resolve_repo_root(repo_path)
    bare = is_bare_repo(root)
    config = load_config(root) if not bare else load_config(None)
    window = commit_window if commit_window is not None else config.readme.commit_window

    files = list_repo_files(root, bare=bare)
    lang_counts: Counter[str] = Counter()
    facts = RepoFacts(files=files)

    for rel_path in files:
        ext = Path(rel_path).suffix.lower()
        if ext in EXT_TO_LANG:
            lang_counts[EXT_TO_LANG[ext]] += 1
        _add_source(facts.sources, rel_path, rel_path)

        name = Path(rel_path).name
        if name == "pyproject.toml":
            text = read_repo_file(root, rel_path, bare=bare)
            if text:
                _scan_pyproject(text, facts)
        elif name.startswith("requirements") and name.endswith(".txt"):
            text = read_repo_file(root, rel_path, bare=bare)
            if text:
                _scan_requirements(text, rel_path, facts)
        elif name == "package.json":
            text = read_repo_file(root, rel_path, bare=bare)
            if text:
                _scan_package_json(text, rel_path, facts)
        elif name in (".env.example", ".env.template"):
            text = read_repo_file(root, rel_path, bare=bare)
            if text:
                _scan_env_file(text, rel_path, facts)
        elif name in ("Makefile", "makefile"):
            text = read_repo_file(root, rel_path, bare=bare)
            if text:
                _scan_makefile(text, rel_path, facts)

        if ext in (
            ".py",
            ".js",
            ".ts",
            ".tsx",
            ".jsx",
            ".yml",
            ".yaml",
            ".toml",
        ) or name.startswith("Dockerfile"):
            text = read_repo_file(root, rel_path, bare=bare)
            if text:
                _scan_source_file(text, rel_path, facts)

    if "pytest" in facts.dependencies["python"] or any(
        f.startswith("tests/") or Path(f).name.startswith("test_") for f in files
    ):
        _add_unique(facts.test_commands, "pytest")
        _add_source(facts.sources, "pytest", "tests/")

    facts.languages = dict(lang_counts.most_common())
    facts.signals = _compute_signals(facts)
    profile, recent = parse_commits(root, limit=window)
    facts.commit_profile = profile
    facts.recent_commits = recent
    return facts


def cmd_facts(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="strata facts", description="Extract RepoFacts JSON.")
    parser.add_argument("path", nargs="?", default=".", help="Path inside target git repository")
    parser.add_argument("--json", action="store_true", help="Output JSON (default)")
    args = parser.parse_args(list(argv or []))
    facts = extract_facts(Path(args.path))
    print(json.dumps(facts.to_dict(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(cmd_facts(sys.argv[1:]))
