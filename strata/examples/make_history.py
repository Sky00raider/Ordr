"""Deterministic builder for `fintech-demo` and `aiml-demo` repositories."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import subprocess
from pathlib import Path


def _handle_readonly(func, path, exc_info):  # type: ignore[no-untyped-def]
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _git(repo: Path, *args: str) -> None:
    env = os.environ.copy()
    env.update(
        {
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "Strata Demo",
            "GIT_AUTHOR_EMAIL": "demo@strata.local",
            "GIT_COMMITTER_NAME": "Strata Demo",
            "GIT_COMMITTER_EMAIL": "demo@strata.local",
        }
    )
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )


def _init_repo(target: Path) -> Path:
    if target.exists():
        shutil.rmtree(target, onerror=_handle_readonly)
    target.mkdir(parents=True, exist_ok=True)
    _git(target, "init")
    _git(target, "config", "user.name", "Strata Demo")
    _git(target, "config", "user.email", "demo@strata.local")
    return target


def _commit(repo: Path, files: dict[str, str], message: str) -> None:
    for rel_path, content in files.items():
        full = repo / rel_path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content, encoding="utf-8")
        _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", message)


def build_fintech_demo(dest_root: Path) -> Path:
    """Create a realistic Fintech approval-gate repo with drifted README & multi-commit history."""
    repo = _init_repo(dest_root / "fintech-demo")

    _commit(
        repo,
        {
            "PROBLEM.md": (
                "# PayGate\n\n"
                "Build a safe UPI payout approval gate where an operator proposes a payout "
                "and a verifier signs off before settlement.\n"
            ),
            "pyproject.toml": (
                '[project]\nname = "paygate"\nversion = "0.1.0"\n'
                'dependencies = ["fastapi>=0.115", "pydantic>=2.8"]\n'
                '\n[project.scripts]\npaygate-cli = "paygate.cli:main"\n'
            ),
            ".env.example": "UPI_MERCHANT_SECRET=placeholder\nPAYGATE_PORT=8080\n",
            "README.md": (
                "# PayGate\n\n"
                "## Transaction Flow\n"
                "Uses `UPI_MERCHANT_SECRET` on port `8080` via `paygate/gate.py`.\n"
            ),
        },
        "blueprint: scaffold PayGate fintech project",
    )
    _commit(
        repo,
        {
            "src/paygate/__init__.py": "",
            "src/paygate/gate.py": (
                "import os\n\n"
                "def verify_mandate(amount: int) -> bool:\n"
                "    secret = os.getenv('UPI_MERCHANT_SECRET', '')\n"
                "    return bool(secret) and 0 < amount <= 1500\n"
            ),
        },
        "whack: add payout mandate verification gate",
    )
    _commit(
        repo,
        {
            "tests/test_gate.py": (
                "from paygate.gate import verify_mandate\n\n"
                "def test_rejects_zero_amount() -> None:\n"
                "    assert not verify_mandate(0)\n"
            ),
        },
        "checkpoint: add unit tests for payout mandate limits",
    )
    # Introduce deliberate drift: rename UPI_MERCHANT_SECRET -> PAYGATE_HMAC_KEY without README sync
    _commit(
        repo,
        {
            ".env.example": "PAYGATE_HMAC_KEY=placeholder\nPAYGATE_PORT=8080\n",
            "src/paygate/gate.py": (
                "import os\n\n"
                "def verify_mandate(amount: int) -> bool:\n"
                "    secret = os.getenv('PAYGATE_HMAC_KEY', '')\n"
                "    if amount <= 0 or amount > 1500:\n"
                "        return False\n"
                "    return bool(secret)\n"
            ),
        },
        "unbreak: harden mandate bounds and rotate hmac env var",
    )
    return repo


def build_aiml_demo(dest_root: Path) -> Path:
    """Create a realistic AI/ML churn prediction repo with drifted README & multi-commit history."""
    repo = _init_repo(dest_root / "aiml-demo")

    _commit(
        repo,
        {
            "PROBLEM.md": (
                "# ChurnRadar\n\n"
                "Predict customer churn risk from usage events with an interpretable ML pipeline.\n"
            ),
            "pyproject.toml": (
                '[project]\nname = "churnradar"\nversion = "0.1.0"\n'
                'dependencies = ["scikit-learn>=1.5", "pydantic>=2.8"]\n'
                '\n[project.scripts]\nchurn-predict = "churnradar.cli:main"\n'
            ),
            ".env.example": "MODEL_PATH=artifacts/churn.pkl\n",
            "README.md": (
                "# ChurnRadar\n\n"
                "## Model Architecture\n"
                "Loads `MODEL_PATH` and runs `src/churnradar/train.py`.\n"
            ),
        },
        "blueprint: initialize ChurnRadar ML repository",
    )
    _commit(
        repo,
        {
            "src/churnradar/__init__.py": "",
            "src/churnradar/train.py": (
                "import os\n\n"
                "def train_churn_model(rows: list[float]) -> float:\n"
                "    path = os.getenv('MODEL_PATH', 'artifacts/churn.pkl')\n"
                "    return sum(rows) / max(len(rows), 1) if path else 0.0\n"
            ),
        },
        "brainwave: implement baseline customer churn predictor",
    )
    _commit(
        repo,
        {
            "tests/test_train.py": (
                "from churnradar.train import train_churn_model\n\n"
                "def test_empty_rows() -> None:\n"
                "    assert train_churn_model([]) == 0.0\n"
            ),
        },
        "checkpoint: add baseline churn predictor tests",
    )
    # Introduce deliberate drift: MODEL_PATH -> CHURN_MODEL_URI & rename module
    _commit(
        repo,
        {
            ".env.example": "CHURN_MODEL_URI=artifacts/churn_v2.pkl\n",
            "src/churnradar/pipeline.py": (
                "import os\n\n"
                "def predict_churn_score(features: list[float]) -> float:\n"
                "    uri = os.getenv('CHURN_MODEL_URI', 'artifacts/churn_v2.pkl')\n"
                "    return round(sum(features) / max(len(features), 1), 3) if uri else 0.0\n"
            ),
        },
        "brainwave: promote churn pipeline and update model URI env var",
    )
    return repo


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Strata demo git repositories.")
    parser.add_argument(
        "--out",
        default="demo-repos",
        help="Output directory where fintech-demo and aiml-demo will be created",
    )
    args = parser.parse_args(argv)
    out_dir = Path(args.out).resolve()
    fintech = build_fintech_demo(out_dir)
    aiml = build_aiml_demo(out_dir)
    print(f"Created {fintech}")
    print(f"Created {aiml}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
