# Contributing to Prebid Sales Agent

Thanks for your interest in contributing! Full contributor documentation lives at:
**[`docs/development/README.md`](docs/development/README.md)** (canonical).

## Quick start

1. Fork and clone the repo.
2. Install dev dependencies: `uv sync --group dev`
3. Install both pre-commit hook stages:
   ```bash
   pre-commit install --hook-type pre-commit --hook-type pre-push
   ```
4. See [Getting started](docs/development/GETTING_STARTED.md) for setup and testing, and [Engineering standards](docs/development/engineering-standards.md) for the standards every change is reviewed against.

## PR title format (Conventional Commits)

PR titles MUST use one of these prefixes (release-please uses them to generate changelogs):

- `feat:` — new functionality (Features section)
- `fix:` — bug fix (Bug Fixes section)
- `refactor:` — code refactoring (Code Refactoring section)
- `docs:` — documentation only
- `chore:` — maintenance / dependencies (hidden from changelog)
- `perf:` — performance improvements

Without a recognized prefix, the change ships but won't appear in release notes.

## Keep the guides current

If your change alters behavior that a guide under `docs/` describes (deployment, user guide,
adapters, security, development), update that guide in the same pull request. Guides describe
the code as it is, not pull requests:

- Don't tell readers to build from a branch until a pull request merges, or to check one's status.
- When your pull request closes an issue, search `docs/` for its number and rewrite any passage
  that still describes it as a known issue or open work.

## Reporting security issues

See [SECURITY.md](SECURITY.md) — please use private vulnerability reporting, NOT public issues.
