# Strata v2 — Full Implementation Plan & 2-Person Zero-Conflict Split

> **One-liner:** AI suggests commit messages and README updates, deterministic code verifies every technical fact against the repo, and a human approves before anything lands.

- **Challenge:** wHACKiest — Brownie Challenge 1 (*Intelligent Commit Classification & Personalized README Generation*)
- **Repository:** New standalone public repo `strata` (`Ordr` consumes it via `.strata.toml` + caller workflow)
- **Stack:** Python 3.11+, standard library (`tomllib`, `subprocess`, `re`, `json`, `pathlib`, `shlex`) + `httpx` (Gemini REST). Zero heavy dependencies for fast CI installs.
- **Default Model:** `gemini-3.8-flash` (overridable via `STRATA_MODEL` env var or `action.yml` input)
- **Total Wall-Clock Build Time:** **~4.5 hours** with 2 people working in parallel (vs. 7.5 hours solo), with **zero merge conflicts** by construction.

### Core Innovations Baked In
1. **Innovation #1 — Closed Loop (Commits → Personalized README):** Part 1 (wHACKiest commits) and Part 2 (README Action) form one compounding system. Recent typed commits (`whack`, `brainwave`, `blueprint`, `tune`, `experiment`, `polish`, `checkpoint`) are routed directly into archetype-specific README sections and cited by SHA in the PR's **Claim → Proof** table.
2. **Innovation #2 — Actionable Mixed-Commit Split (`strata split`):** When staged changes span multiple categories, `prepare-commit-msg` emits ready-to-run shell commands (POSIX/Git Bash safe via `shlex.quote`), paired with `strata split --stage <prefix>` which safely unstages only non-selected files (`git reset HEAD -- <other-files>`) without ever auto-committing.

---

## 1. Repository Layout

```text
strata/
  pyproject.toml                 # name = "strata-kit", script: strata = "strata.cli:main"
  README.md                      # dogfooded and managed by Strata itself
  PROBLEM.md                     # Brownie Challenge 1 problem statement
  action.yml                     # composite GitHub Action
  .pre-commit-hooks.yaml         # added after install-hook is green
  .github/workflows/
    readme.yml                   # caller workflow (dogfood + copy-paste template)
    ci.yml                       # pytest + ruff on ubuntu-latest & windows-latest
  src/strata/
    __init__.py
    types.py                     # FROZEN in Phase 0: all shared dataclasses/TypedDicts
    config.py                    # FROZEN in Phase 0: loads .strata.toml with typed defaults
    git.py                       # FROZEN in Phase 0: safe subprocess, bare clone, diff/log
    llm.py                       # FROZEN in Phase 0: Gemini 3.8 Flash REST client + fallback
    cli.py                       # FROZEN in Phase 0: pre-wired lazy subcommand router
    commits.py                   # Person A (Innov #1): parses wHACKiest commit history
    facts.py                     # Person A: extracts RepoFacts JSON (+ cmd_facts)
    claims.py                    # Person A: extracts checkable technical claims from Markdown
    verify.py                    # Person A: Supported / Missing / Unknown claim verification
    drift.py                     # Person A: finds commit SHA that removed/renamed Missing tokens
    audit.py                     # Person A: 0-100 Trust Score, Repo DNA, safe URL clone (+ cmd_audit)
    rules.py                     # Stubbed in Phase 0 -> Person B: pure deterministic prefix locks
    classify.py                  # Person B: hybrid router + lockfile-safe 12 KB diff + fallback
    split.py                     # Person B (Innov #2): split commands + `strata split --stage`
    secrets.py                   # Person B: high-confidence secret & .env detector
    hooks.py                     # Person B: prepare-commit-msg & commit-msg (+ cmd_hook)
    install.py                   # Person B: .git/hooks shims + backups (+ cmd_install_hook)
    readme/
      __init__.py                # Person A
      archetype.py               # Person A: AI/ML, fintech, web-app, dev-tool, mixed detection
      sections.py                # Person A: dynamic section pruning + commit-to-section routing
      markers.py                 # Person A: deterministic CRLF-safe marker state machine
      render.py                  # Person A: prose -> verify -> 1-shot repair -> Claim->Proof table
      cli_cmd.py                 # Person A: cmd_readme (--write, --pr-body, --github-output, --init)
  tests/
    conftest.py                  # FROZEN in Phase 0: shared tmp git repo builder fixtures
    test_commits.py              # Person A
    test_facts.py                # Person A
    test_claims_verify_drift.py  # Person A
    test_audit.py                # Person A
    test_markers_render.py       # Person A
    test_rules_classify.py       # Person B
    test_split.py                # Person B
    test_hooks_secrets.py        # Person B
    test_install.py              # Person B
  examples/
    make_history.py              # Person B: deterministic builder for fintech-demo & aiml-demo
    fintech-demo/                # generated by make_history.py (Ordr-like UPI payments API)
    aiml-demo/                   # generated by make_history.py (sklearn churn pipeline)
```

---

## 2. Frozen Contracts (Locked in Phase 0 Before Splitting)

### 2.1 `.strata.toml` Schema (Optional — All Defaults Safe)
```toml
[project]
problem = "PROBLEM.md"              # fallback: existing README.md
archetype = "auto"                  # "auto" | "ai-ml" | "fintech" | "web-app" | "dev-tool"

[classify]
paths = { "src/ordr/bot/llm.py" = "brainwave", "src/ordr/store/web/**" = "polish" }
llm = true                          # false = deterministic rules only
max_diff_bytes = 12288              # 12 KB prioritized source diff budget

[hooks]
strict = false                      # true = warnings also block commit
protected = ["src/ordr/gate/db.py"]

[readme]
claims_warn = ["first", "only", "proves", "live Swiggy", "real orders"]
sections_keep = []                  # force-include section ids even if sparse
commit_window = 30                  # recent commits fed into README generation (Innov #1)
```

### 2.2 Frozen `RepoFacts` JSON Schema
```json
{
  "files": ["src/ordr/gate/server.py"],
  "languages": {"python": 142, "javascript": 3},
  "dependencies": {"python": ["fastapi", "fastmcp"], "node": []},
  "cli_scripts": ["ordr-start"],
  "make_targets": [],
  "npm_scripts": [],
  "env_vars": ["GEMINI_API_KEY", "CHANNEL"],
  "ports": [8001, 8002],
  "entrypoints": ["src/ordr/start.py"],
  "test_commands": ["pytest"],
  "signals": {"ml": 0, "payments": 6, "web": 3, "cli": 2},
  "commit_profile": {"whack": 8, "brainwave": 4, "blueprint": 3, "unbreak": 5, "checkpoint": 4},
  "recent_commits": [
    {
      "sha": "a1b2c3d",
      "prefix": "whack",
      "subject": "add UPI webhook verification",
      "date": "2026-12-01",
      "files": ["src/ordr/gate/webhook.py"]
    }
  ]
}
```

### 2.3 Shared Interfaces (`src/strata/types.py`, `src/strata/rules.py`, `src/strata/cli.py`)
- **`src/strata/types.py`** defines all shared dataclasses with `.to_dict()` / `.from_dict()` helpers:
  - `CommitRecord`, `RepoFacts`
  - `Claim`, `VerifiedClaim`, `DriftResult`, `AuditReport`
  - `SplitGroup`, `ClassificationResult`
  - `StrataConfig`
- **`src/strata/rules.py`** (stubbed in Phase 0, implemented by Person B):
  ```python
  def classify_files_by_rules(files: list[str], config: StrataConfig) -> str | None:
      """Return a locked wHACKiest prefix (confidence 1.0) if rules are unambiguous, else None."""
      return None
  ```
- **`src/strata/cli.py`** (pre-wired in Phase 0 so neither person edits it again):
  - `strata facts` → `strata.facts:cmd_facts` (Person A)
  - `strata audit` → `strata.audit:cmd_audit` (Person A)
  - `strata readme` → `strata.readme.cli_cmd:cmd_readme` (Person A)
  - `strata install-hook` → `strata.install:cmd_install_hook` (Person B)
  - `strata hook` → `strata.hooks:cmd_hook` (Person B)
  - `strata split` → `strata.split:cmd_split` (Person B)

---

## 3. Detailed Module Specifications

### 3.1 `commits.py` & `facts.py` (Person A)
- **Unified file access (`git.py`):** `read_repo_file(repo, path, bare=bool)` uses `git show HEAD:<path>` in bare mode and disk reads in working-tree mode — **nothing from untrusted repos is ever executed**.
- **Files:** `git ls-files` (or `git ls-tree -r --name-only HEAD` in bare mode).
- **Dependencies:** `pyproject.toml` (`[project.dependencies]`), `requirements*.txt`, `package.json` (`dependencies` + `devDependencies`).
- **Scripts & entrypoints:** `[project.scripts]`, `package.json` `scripts`/`bin`, `Makefile` targets, `if __name__ == "__main__":`, `__main__.py`.
- **Env vars:** `.env.example`, regex scan on source files for `os.environ[...]`, `os.getenv(...)`, `process.env.X`.
- **Ports:** `EXPOSE`, `port=`, `:NNNN` in compose/config/server files.
- **Test commands:** `pytest` (if in deps/config or `tests/` exists), `npm test` (if in `package.json`).
- **Signals:** keyword/dependency counts for `ml`, `payments`, `web`, `cli`.
- **Recent commits (`commits.py`, Innovation #1):** `git log -n <commit_window> --name-only --format=COMMIT|%h|%ad|%s --date=short`, parsed for the 9 wHACKiest prefixes. Populates `commit_profile` and `recent_commits`; returns `{}` / `[]` gracefully on repos without prefixed commits.

### 3.2 `claims.py`, `verify.py`, `drift.py` (Person A)
- **Extractable claims (`claims.py`):** Tracks `(line_no, raw_token, kind)` for backticked paths, all-caps env vars (`^[A-Z][A-Z0-9_]{3,}$`), first command/script token in fenced shell blocks, CLI flags (`--[a-z0-9-]+`) next to known scripts, and ports (`localhost:NNNN`, `:NNNN`).
- **Verification (`verify.py`):**
  - `Supported`: matched in `RepoFacts` (records exact source, e.g. `.env.example:84`, `pyproject.toml`).
  - `Missing`: concrete checkable claim absent from `RepoFacts`.
  - `Unknown`: prose, external URLs, or generic placeholders (`YOUR_API_KEY`) — skipped, never penalized.
  - `fact_match = supported / (supported + missing)` (`1.0` if zero checkable claims).
- **Drift blame (`drift.py`):** Runs **only** on `Missing` claims:
  - Path: `git log -1 --diff-filter=D --format=%h|%an|%ad|%s --date=short -- <path>`, fallback to `--diff-filter=R` (renames).
  - Token (env var, script, port): `git log -1 -S"<token>" --format=... -- . ":!README.md"`.
  - Shallow clone check (`git rev-parse --is-shallow-repository`): if shallow and not found, report `"removed or changed before the last 50 commits"`; if full history and not found, report `"not found in git history (never existed or value edited)"`. Never guesses.

### 3.3 `audit.py` (Person A)
- **Remote URLs:** Clones into a temp dir with:
  ```bash
  git clone --bare --depth=50 --filter=blob:limit=512k -c core.hooksPath=/dev/null <url> <tmp>
  ```
  Env: `GIT_TERMINAL_PROMPT=0`, timeout 60s. Windows-safe cleanup via `shutil.rmtree(tmp, onerror=_handle_readonly)` (`os.chmod(path, stat.S_IWRITE)` then retry).
- **Commit Honesty Ratio:** For the last 30 wHACKiest-prefixed commits, calls `rules.classify_files_by_rules(commit.files, config)`. Whenever rules return a deterministic lock, compares with the commit's prefix. `honesty = matches / decided`.
- **Trust Score:**
  - If `decided > 0`: `round(70 * fact_match + 30 * honesty)`
  - Else: `round(100 * fact_match)` labeled `(facts only)`
- **Output:** Trust Score + Shields.io badge markdown snippet, Repo DNA line (archetype, top languages, commit profile), stale README lines with `file:line` and drift commit SHA, undocumented repo facts, commit honesty summary + up to 3 mismatch examples.
- **Flags:** `--json`, `--save-cache <file>`, `--from-cache <file>`.

### 3.4 `rules.py` & `classify.py` (Person B)
- **Deterministic Locks (`rules.py`, confidence `1.0`):**
  - All files match `*.md`, `docs/**`, `LICENSE*` → `scribble`
  - All files match `tests/**`, `*_test.*`, `test_*.*`, `*.spec.*` → `checkpoint`
  - All files match `.github/**`, `Dockerfile*`, `docker-compose*`, `pyproject.toml`, `Makefile` → `blueprint`
  - All files match a single `[classify].paths` rule → that prefix
- **Smart Diff Preparation (`classify.py`):**
  - Strip lockfiles (`package-lock.json`, `pnpm-lock.yaml`, `yarn.lock`, `uv.lock`, `poetry.lock`), minified assets (`*.min.*`), binary files, and snapshots (`*.snap`) from the diff body (keep them in file `+/-` stats only).
  - Run `git diff --cached --unified=2` (retaining `@@ ... @@ def/class` hunk headers), prioritizing source files first up to `max_diff_bytes` (12 KB).
- **Gemini Call (`llm.py`):**
  - Endpoint: `https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent` (default `gemini-3.8-flash`), `responseMimeType: "application/json"`, `timeout=15.0`.
  - Validates `primary` is one of the 9 prefixes; normalizes `description` (lowercase start, ≤72 chars, no trailing period).
  - **Offline / Error Fallback:** Deterministic heuristic (all new files → `whack`; test + small edit → `unbreak`; CSS/HTML/TSX/templates → `polish`; ML libs/models → `brainwave`; pure renames → `blueprint`; default → `whack` at `0.4`).
- **Mixed-Change Detection:** Groups staged files by category; when `>=2` prefix groups exist and the dominant group has `<70%` of changed lines, sets `is_mixed = True` with exact per-group line percentages.

### 3.5 `split.py` — Innovation #2 (Person B)
- **`prepare-commit-msg` Comment Block:** When `is_mixed` is true, appends ready-to-run shell commands (paths quoted with `shlex.quote`):
  ```text
  unbreak: search again for a new order in an old conversation

  # strata: primary=unbreak (llm, 0.88) | mixed: unbreak 58%, checkpoint 42%
  # strata: to split cleanly, abort (delete line above) and run:
  #   strata split --stage unbreak && git commit
  #   strata split --stage checkpoint && git commit
  # Or using plain git:
  #   git reset HEAD -- tests/test_bot_llm.py && git commit
  #   git add -- tests/test_bot_llm.py && git commit
  ```
- **`strata split` CLI:**
  - `strata split` (`--dry-run` default): classifies staged diff and prints grouped breakdown + copy-paste commands.
  - `strata split --stage <prefix>`: checks `git diff --name-only` vs `git diff --cached --name-only` to warn/refuse if any staged file has partial-hunk unstaged edits (unless `--force`), then runs **`git reset HEAD -- <files-not-in-prefix>`** so only `<prefix>` files remain staged. Never auto-commits.

### 3.6 `secrets.py`, `hooks.py`, `install.py`, `.pre-commit-hooks.yaml` (Person B)
- **`prepare-commit-msg <msg_file> [source] [sha]`:**
  - If `source in {"message", "merge", "squash", "commit"}`: exit 0 untouched.
  - Otherwise prepend `<prefix>: <description>` + `# strata:` metadata + split block if mixed.
  - Top-level `try/except`: any error prints one concise warning to stderr and **exits 0** (fail-open).
- **`commit-msg <msg_file>`:**
  1. **Secrets (HARD BLOCK — exit 1):** Scans staged diff for `sk-[A-Za-z0-9_-]{20,}`, `ghp_[A-Za-z0-9]{36}`, `AKIA[0-9A-Z]{16}`, `-----BEGIN .*PRIVATE KEY-----`, `AQ\.[A-Za-z0-9_-]{30,}`, or staged `.env*` (excluding `.env.example`, `.env.template`). Masks matched secrets as `****`.
  2. **Format check:** First non-comment line matches `^(whack|unbreak|polish|brainwave|experiment|blueprint|scribble|tune|checkpoint): .+` → warn (block only in `--strict` / `[hooks].strict = true`).
  3. **Intent mismatch:** Deterministic rule lock disagrees with typed prefix → warn (block only in `--strict`).
  4. **Protected paths & phone-like numbers** (10–12 digits starting with `6–9` or `91`, ignored in `tests/` and fixtures) → warn only.
- **`strata install-hook [--uninstall]`:** Writes `.git/hooks/prepare-commit-msg` and `commit-msg` using `sys.executable` converted to POSIX forward slashes (works in Windows Git Bash + venvs). Backs up existing hooks to `*.strata-bak`; `--uninstall` restores them.
- **`.pre-commit-hooks.yaml`:** Explicit `stages: [prepare-commit-msg]` and `stages: [commit-msg]`, `always_run: true`, `pass_filenames: false`.

### 3.7 `readme/*` — Innovation #1 (Person A)
- **Archetype Detection (`archetype.py`):** Scores `ai-ml`, `fintech`, `web-app`, `dev-tool` from `RepoFacts.signals` + `PROBLEM.md` keywords + `commit_profile` boost (`brainwave` → `ai-ml`, `polish` → `web-app`). Runner-up within 30% of top → **mixed** (merges both section sets).
- **Dynamic Section Pruning & Commit Routing (`sections.py`):**
  - Base sets: All (`overview`, `quickstart`, `configuration` — pruned if `env_vars` is empty unless in `sections_keep`), `ai-ml` (`models`, `data`, `evaluation`), `fintech` (`use-case`, `transaction-flow`, `security`), `web-app` (`features`, `architecture`, `usage`), `dev-tool` (`install`, `commands`, `integrations`).
  - **Commit-to-Section Routing:** `whack` → `overview`/`features`/`use-case`; `brainwave` → `models`/`evaluation`; `blueprint` → `architecture`/`transaction-flow`; `tune` → performance notes; `experiment` → caveats; `polish` → `features`/`usage`; `checkpoint` → `quickstart`/`evaluation`.
- **Deterministic Marker State Machine (`markers.py`):**
  - Preserves original line endings (`\r\n` vs `\n`).
  - **0 markers in README:** Bootstrap mode — inserts selected archetype blocks after the first `#` H1 heading, keeping all existing text untouched.
  - **`>=1` marker in README:** Update mode — replaces *only* existing marked blocks; deleted markers are **never re-added** unless `--init` is passed and are reported as `skipped` in the PR body.
- **Generation, Verification & 1-Shot Repair (`render.py`):**
  - Calls `gemini-3.8-flash` with `PROBLEM.md` (≤6 KB), `RepoFacts`, routed `recent_commits`, and prior block text.
  - Runs `claims.py` + `verify.py` on each generated block. If any `Missing` tokens appear, runs **1 fast LLM repair pass** with the exact rejected tokens. If any `Missing` token still remains (or offline), drops only the offending Markdown bullet/line (never splits on `.` inside paths, tables, or code fences) and logs it in the PR body.
  - **Offline / No-API-Key Mode:** Renders fact-backed tables + deterministic bullet summaries of routed `recent_commits` with short SHAs.
- **Unified Claim → Proof PR Table:** Cites code facts, commit SHAs (`whack: add UPI webhook -> a1b2c3d`), and drift removals (`removed in e4f5a6b`).

### 3.8 Hardened GitHub Action & Caller Workflow (Person A)

**`action.yml`** (avoids PEP 668 errors via isolated venv; keeps `pr_body.md` in `$RUNNER_TEMP` + `add-paths: README.md` so `pr_body.md` is never committed):
```yaml
name: strata-readme
description: Generate and fact-check personalized README sections from RepoFacts and wHACKiest commits.
inputs:
  gemini-api-key:
    required: false
    default: ""
  model:
    required: false
    default: "gemini-3.8-flash"
  pr-branch:
    required: false
    default: "strata/readme"

runs:
  using: composite
  steps:
    - uses: actions/setup-python@v5
      with:
        python-version: "3.11"

    - name: Install strata in isolated venv
      shell: bash
      run: |
        python -m venv "${RUNNER_TEMP}/strata-venv"
        "${RUNNER_TEMP}/strata-venv/bin/pip" install --quiet "${{ github.action_path }}"

    - id: gen
      name: Generate & verify README
      shell: bash
      env:
        GEMINI_API_KEY: "${{ inputs.gemini-api-key }}"
        STRATA_MODEL: "${{ inputs.model }}"
      run: |
        "${RUNNER_TEMP}/strata-venv/bin/strata" readme \
          --write \
          --pr-body "${RUNNER_TEMP}/pr_body.md" \
          --github-output

    - if: steps.gen.outputs.changed == 'true'
      uses: peter-evans/create-pull-request@v7
      with:
        branch: "${{ inputs.pr-branch }}"
        add-paths: README.md
        title: "scribble: update README from repo facts & commits"
        commit-message: "scribble: update README from repo facts & commits"
        body-path: "${{ runner.temp }}/pr_body.md"
```

**Caller Workflow (`.github/workflows/readme.yml`):**
```yaml
name: Strata README
on:
  push:
    branches: [main]
    paths: ["src/**", "PROBLEM.md", "pyproject.toml", "package.json", ".env.example", ".strata.toml"]

permissions:
  contents: write
  pull-requests: write

jobs:
  readme:
    if: github.actor != 'github-actions[bot]'
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 50
      - uses: <your-github-user>/strata@v1
        with:
          gemini-api-key: "${{ secrets.GEMINI_API_KEY }}"
```
*(One-time repo setup: Settings → Actions → General → Workflow permissions → enable **"Allow GitHub Actions to create and approve pull requests"**, and add `GEMINI_API_KEY` secret.)*

---

## 4. 2-Person Zero-Merge-Conflict Work Division

### 4.1 Git & Branch Rules (How Merge Conflicts Stay at Zero)
1. **Phase 0 (0:00–0:25) lands on `main` first.** Person A scaffolds the foundation files and pushes to `main` while Person B verifies a live `gemini-3.8-flash` API key call and configures GitHub Actions PR permissions.
2. **Freeze Phase 0 files after 0:25.** Neither person edits `pyproject.toml`, `types.py`, `config.py`, `git.py`, `llm.py`, `cli.py`, or `tests/conftest.py` during parallel sprints without a 2-minute sync commit on `main`.
3. **Strict Branch & File Isolation:**
   - **Person A** works exclusively on branch `feat/audit-readme`.
   - **Person B** works exclusively on branch `feat/hooks-split`.
   - **Zero overlapping production files and zero overlapping test files.**
4. **Only Two Cross-Track Seams (Pre-Locked in Phase 0):**
   - **Seam 1:** `RepoFacts` & `StrataConfig` dataclasses in `src/strata/types.py`.
   - **Seam 2:** `classify_files_by_rules(files: list[str], config: StrataConfig) -> str | None` in `src/strata/rules.py` (5-line stub in Phase 0; Person A calls it in `audit.py` and mocks it in `test_audit.py`; Person B writes the real implementation in `rules.py`).

### 4.2 Complete File Ownership Matrix

| File / Directory | Owner | Branch | Purpose |
|---|---|---|---|
| `pyproject.toml`, `.gitignore`, `PROBLEM.md`, `.github/workflows/ci.yml` | **Phase 0** | `main` | Packaging, Ruff/Pytest CI matrix |
| `src/strata/__init__.py`, `types.py`, `config.py`, `git.py`, `llm.py`, `cli.py` | **Phase 0** | `main` | Frozen contracts, Gemini client, pre-wired CLI router |
| `tests/conftest.py` | **Phase 0** | `main` | Shared temp git repo fixtures |
| `src/strata/commits.py`, `facts.py` | **Person A** | `feat/audit-readme` | RepoFacts + wHACKiest commit history extraction |
| `src/strata/claims.py`, `verify.py`, `drift.py`, `audit.py` | **Person A** | `feat/audit-readme` | Fact check, drift blame, Trust Score, safe URL audit |
| `src/strata/readme/*.py` (`archetype`, `sections`, `markers`, `render`, `cli_cmd`) | **Person A** | `feat/audit-readme` | Closed-loop README generator + Claim → Proof table |
| `action.yml`, `.github/workflows/readme.yml`, `README.md` | **Person A** | `feat/audit-readme` | Composite GitHub Action, caller workflow, dogfood README |
| `tests/test_commits.py`, `test_facts.py`, `test_claims_verify_drift.py`, `test_audit.py`, `test_markers_render.py` | **Person A** | `feat/audit-readme` | Unit & integration tests for Track A |
| `src/strata/rules.py`, `classify.py` | **Person B** | `feat/hooks-split` | Deterministic locks, smart 12 KB diff, hybrid classifier |
| `src/strata/split.py` | **Person B** | `feat/hooks-split` | Innovation #2: split comments & `strata split --stage` |
| `src/strata/secrets.py`, `hooks.py`, `install.py` | **Person B** | `feat/hooks-split` | Secret hard-block, git hooks, Windows-safe installer |
| `.pre-commit-hooks.yaml` | **Person B** | `feat/hooks-split` | Pre-commit framework integration (after `install-hook`) |
| `examples/make_history.py` (+ generated `fintech-demo/`, `aiml-demo/`) | **Person B** | `feat/hooks-split` | Scripted demo repos with drift commits |
| `tests/test_rules_classify.py`, `test_split.py`, `test_hooks_secrets.py`, `test_install.py` | **Person B** | `feat/hooks-split` | Unit & integration tests for Track B |

### 4.3 Parallel 4.5-Hour Timeline

| Time | Person A (`feat/audit-readme`) | Person B (`feat/hooks-split`) | Done-When Checkpoint |
|---|---|---|---|
| **0:00–0:25** *(Phase 0)* | Scaffold repo on `main`: `pyproject.toml`, `types.py`, `config.py`, `git.py`, `llm.py`, pre-wired `cli.py`, `rules.py` stub, `conftest.py`, `ci.yml`. Push `main`. | Verify live `gemini-3.8-flash` API call; enable GitHub Actions PR permissions on repo; draft `PROBLEM.md` & Ordr `.strata.toml`. Pull `main` & branch. | `pytest` runs cleanly on `main`; both devs branched off same SHA |
| **0:25–2:00** *(Sprint 1)* | Build `commits.py`, `facts.py`, `claims.py`, `verify.py`, `drift.py`, `audit.py` (local + safe bare URL clone + cache) + tests. | Build `rules.py`, `classify.py` (lockfile-filtered 12 KB diff + LLM + fallback), `split.py` (**Innov #2**), `secrets.py` + tests. | **A:** `strata audit` on Ordr + 1 OSS URL prints Trust Score & drift SHAs.<br>**B:** `pytest tests/test_rules_classify.py tests/test_split.py` green |
| **2:00–3:45** *(Sprint 2)* | Build `readme/*` (**Innov #1** commits→README loop, marker state machine, 1-shot repair, Claim→Proof table), `action.yml`, `readme.yml` + tests. | Build `hooks.py` (`$2` guards, split comments, secret block), `install.py`, `.pre-commit-hooks.yaml`, `examples/make_history.py` (`fintech-demo` + `aiml-demo`) + tests. | **A:** `strata readme --write` updates marked blocks + PR body.<br>**B:** `strata install-hook` works on Ordr; `make_history.py` builds both demo repos |
| **3:45–4:15** *(Merge)* | Wait 2 min for B's merge, then merge `feat/audit-readme` → `main` (**zero conflicts**). Run full `ruff check . && pytest`. | Merge `feat/hooks-split` → `main` first (populates real `rules.py`). Verify CI green on `ubuntu-latest` & `windows-latest`. | Full merged suite green; `audit.py` now computes live Commit Honesty using B's `rules.py` |
| **4:15–4:45** *(Demo Prep)* | Pre-run Action on Ordr branch so live rolling PR is open; save offline `audit` cache JSON; dogfood `strata` README. | Install hook on Ordr demo branch; test mixed commit → `strata split --stage` → fake key block live. Rehearse 2.5-min demo together. | End-to-end 2.5-min demo runs cleanly even with Wi-Fi off |

### 4.4 Cut Points if Time Tightens (Protects Ordr's Main Demo)
1. **First drop:** `.pre-commit-hooks.yaml` (Person B).
2. **Second drop:** `aiml-demo` in `make_history.py` (keep `fintech-demo` + live OSS `audit`).
3. **Third drop:** 1-shot LLM repair pass in `render.py` (keep deterministic line/bullet removal).

---

## 5. Offline Testing, Risks & Fallbacks

### Offline `pytest` Suite (Zero Network Calls)
- All Gemini calls mocked via `httpx.MockTransport`; all git operations run in `tmp_path` repos.
- **CI Matrix:** `ubuntu-latest` + `windows-latest` (`ruff check . && pytest`) to catch Windows path separators, read-only `.git` cleanup, and CRLF bugs early.

### Risks & Fallbacks
| Risk | Fallback |
|---|---|
| `gemini-3.8-flash` is slow or fails | 15s timeout → deterministic rule-based classifier + fact/commit-only README blocks |
| Venue Wi-Fi fails | Pre-saved `--from-cache` audit JSON + pre-opened GitHub PR |
| Actions returns `403` opening PR | Permissions enabled ahead of time; fallback uploads `README.md` + `pr_body.md` as workflow artifact |
| A hook bug blocks a commit | Top-level `try/except` in hooks exits `0` with a warning; **only** high-confidence secrets exit `1` |
| Windows Git Bash path/CRLF issues | POSIX `sys.executable` in hook shims; CRLF preservation in `markers.py`; tested on `windows-latest` |

---

## 6. 2.5-Minute Demo Script & Definition of Done

### Demo Script (2.5 Minutes)
1. **0:00–0:45 (`strata audit`):** Run `strata audit` live on a real public OSS repo (or a judge's repo) → instant 0–100 Trust Score, Shields.io badge, stale README lines, and exact git commits that broke them.
2. **0:45–1:40 (Hooks + Innovation #2):** On Ordr, stage a mixed change (`unbreak` + `checkpoint`) → `git commit` opens pre-filled with prefix, description, and executable `strata split --stage` commands; run `strata split --stage unbreak` to cleanly isolate it; then stage a fake `sk-...` key and show the instant masked block.
3. **1:40–2:30 (Action + Innovation #1):** Open the pre-generated rolling PR on GitHub → show untouched human prose outside markers, archetype-adapted sections populated from **both** `RepoFacts` and recent `whack:`/`brainwave:` commits, and the **Claim → Proof** table citing exact files and commit SHAs.

### Definition of Done (Mapped to Brownie Challenge 1)
- [ ] Staged changes inspected automatically → `prepare-commit-msg`
- [ ] All 9 wHACKiest prefixes in `<prefix>: <description>` format → `rules.py` + `classify.py` + `commit-msg`
- [ ] Meaningful message from actual diff → `gemini-3.8-flash` JSON + offline fallback
- [ ] Review, edit, and approve before committing → pre-filled editor, never auto-committed
- [ ] Ambiguous/mixed changes handled → primary + secondary breakdown + executable `strata split --stage`
- [ ] Problem statement + repo contents understood → `PROBLEM.md` + `RepoFacts` + `recent_commits`
- [ ] Category, tech, and features identified → `archetype.py` + `facts.py`
- [ ] Adapted sections per project type → `sections.py` proven across `fintech-demo`, `aiml-demo`, and OSS repos
- [ ] No generic templates, existing docs preserved → marker state machine + dynamic pruning + fact verification
- [ ] Runs automatically on relevant pushes → caller workflow `on.push.paths`
- [ ] Reusable across repositories → `pip install`, `strata install-hook`, `uses: <user>/strata@v1`, `strata audit <URL>`
