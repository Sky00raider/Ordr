"""Load optional .strata.toml with typed defaults."""

from __future__ import annotations

import tomllib
from pathlib import Path

from strata.types import (
    ClassifyConfig,
    HooksConfig,
    ProjectConfig,
    ReadmeConfig,
    StrataConfig,
)


def load_config(repo_root: Path | None = None) -> StrataConfig:
    """Load `.strata.toml` from `repo_root` if present; otherwise return safe defaults."""
    if repo_root is None:
        repo_root = Path.cwd()
    path = repo_root / ".strata.toml"
    if not path.is_file():
        return StrataConfig()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return StrataConfig()
    if not isinstance(raw, dict):
        return StrataConfig()
    proj = raw.get("project", {})
    cls_raw = raw.get("classify", {})
    hooks_raw = raw.get("hooks", {})
    readme_raw = raw.get("readme", {})
    return StrataConfig(
        project=ProjectConfig(
            problem=str(proj.get("problem", "PROBLEM.md")),
            archetype=str(proj.get("archetype", "auto")),
        ),
        classify=ClassifyConfig(
            paths={str(k): str(v) for k, v in cls_raw.get("paths", {}).items()},
            llm=bool(cls_raw.get("llm", True)),
            max_diff_bytes=int(cls_raw.get("max_diff_bytes", 12288)),
        ),
        hooks=HooksConfig(
            strict=bool(hooks_raw.get("strict", False)),
            protected=[str(p) for p in hooks_raw.get("protected", [])],
        ),
        readme=ReadmeConfig(
            claims_warn=[str(w) for w in readme_raw.get("claims_warn", [])],
            sections_keep=[str(s) for s in readme_raw.get("sections_keep", [])],
            commit_window=int(readme_raw.get("commit_window", 30)),
            path=str(readme_raw.get("path", "README.md")).replace("\\", "/") or "README.md",
        ),
    )
