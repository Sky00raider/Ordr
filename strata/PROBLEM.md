# Brownie Challenge 1: Intelligent Commit Classification & Personalized README Generation

## Part 1: Intelligent Commit Classification (wHACKiest Prefixes)
Developers frequently mix bug fixes, features, UI tweaks, tests, and config changes, then rush commit messages. Strata inspects staged changes before committing, classifies them into the 9 wHACKiest categories (`whack`, `unbreak`, `polish`, `brainwave`, `experiment`, `blueprint`, `scribble`, `tune`, `checkpoint`), suggests a meaningful `<prefix>: <description>` message, flags mixed commits with executable `strata split --stage` commands, and blocks accidental secrets before any commit lands.

## Part 2: Personalized, Fact-Verified README Generation
Generic README templates hide what makes a project unique, and stale READMEs lie about env vars, commands, ports, and files that moved or disappeared. Strata reads `PROBLEM.md`, extracts deterministic `RepoFacts` and recent wHACKiest commits from git history, detects the project archetype (`ai-ml`, `fintech`, `web-app`, `dev-tool`, or `mixed`), updates only marked sections while preserving human prose, verifies every concrete technical claim against the repository, and opens a rolling PR with a Claim -> Proof table.
