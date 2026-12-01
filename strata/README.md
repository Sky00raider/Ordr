# Strata

<!-- strata:section:overview:start -->
## Overview

Strata inspects staged changes, suggests wHACKiest-prefixed commit messages, verifies every technical README claim against deterministic repository facts, and opens a Claim -> Proof pull request.
<!-- strata:section:overview:end -->

<!-- strata:section:quickstart:start -->
## Quickstart

```bash
pip install -e .
strata --help
pytest
```
<!-- strata:section:quickstart:end -->

<!-- strata:section:install:start -->
## Installation

```bash
pip install -e .
```
<!-- strata:section:install:end -->

<!-- strata:section:commands:start -->
## Commands

- `strata` (CLI script from `pyproject.toml`)
<!-- strata:section:commands:end -->

<!-- strata:section:integrations:start -->
## Integrations

- `action.yml`
- `.github/workflows/readme.yml`
- `src/strata/audit.py`
- `src/strata/readme/render.py`
<!-- strata:section:integrations:end -->
