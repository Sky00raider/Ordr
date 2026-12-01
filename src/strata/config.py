"""Configuration loader for `.strata.toml` with typed defaults."""

from __future__ import annotations

import tomllib
from pathlib import Path

from strata.types import StrataConfig

CONFIG_FILENAME = ".strata.toml"


def load_config(repo_root: Path | None = None) -> StrataConfig:
    """Load `.strata.toml` from `repo_root` or return safe defaults."""
    root = repo_root if repo_root is not None else Path.cwd()
    cfg_path = root / CONFIG_FILENAME
    if not cfg_path.is_file():
        return StrataConfig()

    try:
        raw = cfg_path.read_bytes()
        data = tomllib.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return StrataConfig()

    if not isinstance(data, dict):
        return StrataConfig()
    return StrataConfig.from_dict(data)
