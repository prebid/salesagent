# CI Pipeline

Authoritative workflow: [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)

Legacy `.github/workflows/test.yml` is removed by PR #1372. Branch
protection must reference the new rendered check names — see
[Branch protection migration](#branch-protection-migration) below.

## Prerequisites

PR #1372 (**PR3**) depends on PR #1370 (**PR2**: uv.lock, pre-commit, dependency
groups). Merge PR2 first, then rebase PR3 onto `upstream/main`:

```bash
git fetch upstream
git checkout ci/pr3-ci-authoritative-pipeline
git rebase upstream/main
git diff upstream/main --stat   # target: ~20-30 files, no alembic/versions/ changes
```

## Required checks (20 rendered names after PR #1379)

Run `./scripts/capture-rendered-names.sh` after any job rename. The frozen guard
[`tests/unit/test_architecture_required_ci_checks_frozen.py`](../../tests/unit/test_architecture_required_ci_checks_frozen.py)
must stay in sync.

PR #1372 (PR3) establishes **18** checks. PR #1379 adds **2 BDD shard** checks
plus the aggregate `CI / BDD Tests` status proxy (replacing PR3's single BDD job).

| Rendered check name | Job |
|---------------------|-----|
| `CI / Quality Gate` | Static analysis (ruff, mypy, duplication) — **no pytest** |
| `CI / Type Check` | mypy |
| `CI / Schema Contract` | AdCP contract tests |
| `CI / Security Audit` | uv-secure against `uv.lock` |
| `CI / Quickstart` | docker compose health |
| `CI / Smoke Tests` | import smoke + skip-decorator guard |
| `CI / Unit Tests` | unit + harness with coverage artifact |
| `CI / Unit Tests (Windows)` | the same unit + harness run on windows-latest, no coverage. Runs on pushes, `workflow_dispatch` and release-please pull requests (head branch `release-please--*`); skipped on other pull requests, where it reports as skipped and branch protection accepts that |
| `CI / Integration (creative)` | integration shard |
| `CI / Integration (product)` | integration shard |
| `CI / Integration (media-buy)` | integration shard |
| `CI / Integration (infra)` | integration shard |
| `CI / Integration (other)` | integration shard |
| `CI / E2E Tests` | full stack |
| `CI / Admin UI Tests` | admin suite |
| `CI / BDD Tests (Shard 1/2)` | BDD greedy scenario shard |
| `CI / BDD Tests (Shard 2/2)` | BDD greedy scenario shard |
| `CI / BDD Tests` | aggregate status proxy (shard pass/fail) |
| `CI / Migration Roundtrip` | alembic upgrade |
| `CI / Coverage` | `--fail-under` from `.coverage-baseline` using unit + BDD artifacts |
| `CI / Summary` | aggregation gate |

## Job order: quick gates first

Quality Gate, Type Check and Unit Tests start at once. The heavy suites wait for
all three to pass: the Integration shards, E2E Tests, BDD In-Network, Storyboard
Conformance, Admin UI Tests and the BDD shards each list them under `needs`. A
lint, type or unit failure therefore stops the run before it takes a runner for
any of them. Schema Contract, Security Audit, Quickstart, Smoke Tests and
Migration Roundtrip are short and still start at once.

When a gate fails, the heavy suites show as skipped and the run fails. Branch
protection still blocks the merge: the BDD Tests aggregate fails because its
shards did not succeed, and a matrix job skipped this way reports no
`Integration (...)` or `BDD Tests (Shard n/4)` check at all, so those required
checks stay pending. The cost is latency: on a green run the heavy suites start
about ten minutes later, once Unit Tests has finished.

## BDD Test Shards

BDD tests (`tests/bdd/test_*.py`, 13 files) run in **2 parallel shards** via
greedy min-load assignment by Gherkin scenario count (`scripts/ci/shard_split.py`).
Each shard uploads coverage; the **Coverage** job combines unit + BDD shard
artifacts and enforces `.coverage-baseline`. The aggregate `BDD Tests` job is
status-only. Shard jobs route pytest through the shared `_pytest` composite.

| Shard | Files | Scenarios (approx.) |
|-------|------:|--------------------:|
| 1/2 | 5 | 479 |
| 2/2 | 8 | 441 |

Reproduce a CI shard locally:

```bash
uv run pytest $(uv run python scripts/ci/shard_paths.py bdd 1)
```

`make test-bdd` (full `tests/bdd/`) runs the same scenarios as both shards combined.

**Load metric note:** greedy assignment balances Gherkin `Scenario` line counts (~920 total). Collected pytest items are much higher (~9×) because each scenario expands by `Examples:` rows and transport parametrization. Wall-clock is dominated by slow DB-heavy scenarios, not test volume — the reason 2 shards was chosen over 3–4.

The partition is graded against the real run's collection in `tests/collection/test_architecture_ci_bdd_shard_partition.py`.

## Integration Test Shards

Integration tests are split into 5 parallel shards by entity marker. Shards use a
**strict partition** (priority: creative → product → media-buy → infra → other) so
multi-marker files run in exactly one shard — measured overlap on the pre-fix
markers was 14 duplicate file assignments across shards 1–4.

| Shard | Markers |
|-------|---------|
| creative | `creative` |
| product | `product and not creative` |
| media-buy | `(media_buy or delivery) and not creative and not product` |
| infra | `(transport or auth or … or agent) and not creative and not product and not media_buy and not delivery` |
| other | negation of all 15 markers above |

Each shard runs against a GitHub Actions service container (Postgres 15).

**Admin UI** and **BDD** jobs also require the Postgres service container plus
`_postgres` (wait + migrate) — admin blueprint tests use the `integration_db` fixture.

## E2E Tests

The workflow sets `ADCP_TESTING: true` at the top level for integration/BDD/smoke
jobs. The **E2E job overrides this to empty** so `tests/e2e/conftest.py` starts
`docker-compose.e2e.yml` itself (same as legacy `test.yml`). Do not set
`ADCP_TESTING=true` on the E2E pytest step — that path assumes an already-running
stack on `ADCP_SALES_PORT` and fails with "Server not ready after 60s".

## Reference Creative Agent

The `creative` shard starts a reference creative agent from the upstream
[adcontextprotocol/adcp](https://github.com/adcontextprotocol/adcp) server.
This is the full adcp monolith — the creative agent is one route within it.

### Pinning to a known-good commit

The upstream repo is actively developed and its migrations can break without
warning. We pin to a specific commit SHA via the GitHub archive API:

```yaml
curl -sL https://github.com/adcontextprotocol/adcp/archive/<SHA>.tar.gz \
  | tar xz -C /tmp/adcp-server --strip-components=1
```

**Why archive API instead of `git clone`?** GitHub's smart HTTP protocol does
not allow `git fetch` of arbitrary SHAs on repositories you don't own. A shallow
clone (`--depth 1`) only gets HEAD. The archive endpoint works for any public
commit without authentication.

**When to update the pin:** After verifying that upstream HEAD's migrations run
cleanly. Check the `community_points` / `users` table FK ordering — this was the
failure that prompted pinning (April 2026).

The pin lives only in [`scripts/creative-agent-stack.sh`](../../scripts/creative-agent-stack.sh)
— both CI and `run_all_tests.sh` call that script so local and CI cannot diverge.

### CI image cache (ghcr.io) and retries

On ephemeral GitHub Actions runners, local `/tmp` tarball reuse and `docker image
inspect` guards do not survive between runs. Pin-keyed images in GHCR avoid a
full monolith compile on warm CI runs.

**Publish (trusted `main` context only).** The
[`publish-creative-agent.yml`](../../.github/workflows/publish-creative-agent.yml)
workflow runs on `push` to `main` and `workflow_dispatch`. It logs in to
`ghcr.io` and calls `creative-agent-stack.sh publish`, which builds from the
pinned tarball and pushes `ghcr.io/<repo>/adcp-creative-agent:${IMAGE_TAG}`.
`IMAGE_TAG` is `${ADCP_PIN}-p<checksum>`, where the checksum covers the script's three
patches to the agent source (the Fly size check, the MCP rate limit, and the dependency
updates), so changing a patch publishes a new tag instead of reusing an image built without it.
The dependency-update patch moves the agent's vulnerable npm packages and the base image's
Debian packages to fixed versions without bumping `ADCP_PIN`, and deletes the bundled npm
after the build's last npm command; the Trivy scan after publish shows what is left. It regenerates the lockfile as of a fixed
date in the patch, so one tag always names one dependency tree.
If the tag already exists, publish is a no-op. Publish failures fail the
workflow loudly (unlike the test shard, which degrades gracefully).

**CI test shard (pull-only).** The creative matrix leg logs in to `ghcr.io`
(authenticated pulls dodge anonymous rate limits and work for public images
from fork PRs), sets `CREATIVE_AGENT_GHCR_IMAGE`, and calls
`creative-agent-stack.sh up`:

- **Warm run** (public image tag `${IMAGE_TAG}` in ghcr.io): `docker pull` +
  retag to local `adcp-creative-agent` — no compile.
- **Cold / degraded** (package absent, private, or pull blip): fetch tarball and
  `docker build` locally. The shard never pushes.

**Local.** `run_all_tests.sh` calls `up` without `CREATIVE_AGENT_GHCR_IMAGE` —
plain `docker build`, same pin source.

Tarball fetch (`curl -f`), `docker pull`, and `docker build` each retry up to
3 times with exponential backoff to absorb transient `ECONNRESET` flakes.
Publish also retries `docker push`.

The `integration-tests` job grants `packages: read` for GHCR pulls. Publishing
uses `packages: write` only in `publish-creative-agent.yml` on `main`.

**Maintainer prerequisites (org/repo — one-time):**

1. After merge, trigger `Publish creative agent image` via `workflow_dispatch`
   and confirm it creates `adcp-creative-agent` (not `denied: Create
   organization package`). If denied, enable Actions package creation in Org →
   Packages or have an admin pre-create the empty package, then re-run.
2. Set the GHCR package **Public** so fork PRs can pull. Until then, the
   creative shard builds locally everywhere (green, no speedup).

**Fork PR caveat:** warm-cache pull is not verifiable on a fork PR until the
public package exists. Measure the real pull time on `main` before claiming
#1189's <30s warm step — a large image may still exceed 30s; slimming the
image is a sensible follow-up if needed.

### Creative agent infrastructure

The agent runs in its own Docker network (`creative-net`) with a separate
Postgres 16 instance (`adcp-postgres`). It is not connected to the test
database used by our integration tests.

```
creative-net:
  adcp-postgres (Postgres 16, user=adcp, db=adcp_registry)
  creative-agent (port 9999 → 8080)
```

## Fail fast on pull requests

On a pull request, the first failure in the heavy suites stops the run:

- The BDD shard and Integration matrices set `fail-fast` on pull requests, so
  one failed row cancels its siblings. Pushes keep `fail-fast: false` and report
  every row.
- The `cancel-run-on-*` jobs, one each for the BDD shards, the Integration
  matrix and Admin UI Tests, run only when that suite failed. They cancel the
  rest of the run with `gh run cancel`, and only they hold `actions: write`.
  They never act on a push, so runs on `main`, release commits and manual
  dispatches always finish. They are skipped for pull requests from forks,
  because a fork's token is read-only; there only the matrix fail-fast applies.

A cancelled run shows the first failure. Fix it and push; the next run reports
the rest.

## Security Audit

The `Security Audit` job runs `scripts/security-audit.sh`, which invokes
`uv-secure` against `uv.lock`. Any known vulnerability in a pinned dependency
fails the build unless explicitly ignored with documented rationale in the
script. Fix by bumping the affected package in `pyproject.toml` and running
`uv lock`.

## Draft pull requests

On a draft pull request CI runs only the quick jobs: Quality Gate, Type Check,
Schema Contract, Security Audit, Quickstart, Smoke Tests, Unit Tests and
Migration Roundtrip. The Integration shards, E2E Tests, BDD In-Network,
Storyboard Conformance, Admin UI Tests, the BDD shards, the BDD Tests aggregate,
Coverage and Summary are skipped. Marking the pull request ready for review
triggers a run (`ready_for_review` is one of the `pull_request` types) that
cancels any run still going for that branch and runs every job. A draft
cannot be merged, so skipping the required checks on it does not weaken
branch protection.

## Postgres Health Check

The service container uses `pg_isready -U adcp_user` for health checks. The
`-U` flag is required — without it, `pg_isready` defaults to the OS user
(`root` on GitHub Actions runners), which produces noisy "role root does not
exist" log entries.

## Branch protection migration

**Do this before merging PR #1372**, or PRs will show green checks that are not
required (or stay blocked on stale `Test Suite / …` names).

### Maintainer checklist

1. Merge PR #1370 (PR2) and rebase PR #1372 (PR3) onto `main`.
2. Run `./scripts/capture-rendered-names.sh` on the rebased PR branch and copy the output.
3. In GitHub → Settings → Rules → `main` branch protection:
   - Remove legacy required checks prefixed with `Test Suite /`.
   - Add all 18 checks prefixed with `CI /` from the script output.
4. Keep non-CI required checks unchanged (`check-pr-title`, CodeQL, `security.yml` jobs, etc.).
5. Merge PR #1372 only after a test PR shows all 18 `CI / …` checks as required and green.
6. After PR #1379 (BDD sharding): add the 2 `CI / BDD Tests (Shard …/2)` required checks and keep `CI / BDD Tests` as the aggregate proxy — **separate** branch-protection update from PR3.

### Local vs CI quality targets

| Target | Runs pytest? | Used by |
|--------|--------------|---------|
| `make quality-ci` | No | CI Quality Gate job |
| `make quality` | Yes (`tests/unit/ -x`) | Local pre-commit habit |
| `make quality-full` | Full suites via `run_all_tests.sh` | Pre-PR local gate |

### Local vs CI Postgres isolation (D9, #1233)

Local `tox -e integration` and `make test-int` reuse a **persistent** Postgres
instance (agent-db or Docker stack on the host). CI integration/admin/BDD jobs
start a **fresh** `postgres:17-alpine` service container per job run.

Cross-test isolation bugs that depend on process-wide factory binding (see
`tests/admin/conftest.py`) can reproduce locally but not in CI, or vice versa.

**Diagnostic:** run `tox -p` or `./run_all_tests.sh quick` locally against a
shared Postgres, then compare with the same slice in CI. If a failure is
isolation-specific, inspect factory session binding and tenant scoping — not
Postgres version drift (guarded by `test_architecture_postgres_image_anchor`).

### Legacy `requires_server` tests removed (D11, #1233)

Integration/admin tests marked ``@pytest.mark.requires_server`` were deselected
by ``-m "not requires_server"`` in tox and CI and never executed (many used the
in-process ``mcp_server`` fixture rather than an external server). Equivalent
coverage lives in ``tests/e2e/`` via ``live_server`` / ``docker_services_e2e``.

**Post-#1234 follow-up — still #1233 scope:**

| Item | Tracking | When |
|------|----------|------|
| `test_sell_readiness_browser.py` admin browser flows | #1233 D11 follow-up | Dedicated admin+e2e-stack CI job |

### GAM regression (D13, #1477)

~20 tests in `tests/e2e/test_gam_*.py` carry `@pytest.mark.requires_gam`. They
call the live GAM sandbox network and are **excluded from per-PR CI** (quota,
credential blast radius on fork PRs). Each run books real orders, line items and
creatives on that network. The harness archives the orders and line items, but a GAM
network counts archived objects against its object limits and creatives cannot be
archived, so the suite runs weekly and on releases rather than daily.

| Property | Value |
|----------|-------|
| Workflow | [`.github/workflows/gam-nightly.yml`](../../.github/workflows/gam-nightly.yml) |
| Trigger | Weekly cron (`07:00 UTC` Mondays), `workflow_dispatch`, and `workflow_call` from `release-please.yml` on each release commit: `build-and-push` needs `gam-regression`, so a failing GAM run blocks publishing the image. A release runs the suite on its first attempt only: re-running a failed GAM job skips the suite, calls nothing on the network, and lets the image publish (a maintainer's override, noted as a warning on `build-and-push`) |
| Branch | `main` only (`if: github.ref == 'refs/heads/main'`) |
| Environment | `gam-nightly` — create under **Settings → Environments**, restrict deployment branches to `main` |
| Secret | `GAM_SERVICE_ACCOUNT_JSON` on the `gam-nightly` environment (not repo-level; unavailable to fork PRs) |
| Variables | `GAM_SUITE_NETWORK_CODE`, `GAM_SUITE_ADVERTISER_ID`, `GAM_SUITE_AD_UNIT_IDS` on the `gam-nightly` environment: the network the tests book against, an advertiser on it, and comma-separated ACTIVE ad units on it |
| Preflight | `scripts/gam_prerequisites_check.py --suite-network` before the tests; the job fails if the secret is unset or a check fails |
| Command | `pytest tests/e2e/ -m requires_gam` (tests that request `docker_services_e2e` still start the e2e stack via conftest) |
| BDD job | `gam-bdd-in-network`, after `gam-e2e`: `./run_all_tests.sh bdd_e2e -- -k "..."` runs the e2e_rest items of the `local-gam-*` and `local-uc006-gam-*` features and the e2e_admin item of T-ADMIN-REFUSAL-041 on the in-network stack; reports uploaded as the `gam-bdd-in-network-results` artifact |
| `DATABASE_URL` | `postgresql://adcp_user:secure_password_change_me@127.0.0.1:5435/postgres` — GHA `services.postgres` on host port 5435 |

Failures notify repository watchers via GitHub's default workflow notifications.

**Local equivalent** (requires credentials + Docker). The network is configuration
(`ToolingSettings.gam_suite_network`), all or nothing: each contributor names the network
their suite books against. With no GAM setting at all the preflight prints
`GAM: not configured` (`./run_all_tests.sh` prints it itself, without uv, when no `GAM_*`
variable is set) and the GAM tests xfail as "this environment configures no GAM
network"; with some of them, a test fails naming each one that is unset; with all of them the
preflight prints `GAM: configured, network <code>` and the tests book against it. The same
settings drive the GAM BDD scenarios on e2e_rest, `./run_all_tests.sh` checks them first
with the read-only preflight below (`--skip-gam-preflight` or `GAM_SUITE_PREFLIGHT_SKIP=1`
runs the suites anyway), and the run records the outcome as `gam_network` in `meta.json`.

```bash
export GAM_SERVICE_ACCOUNT_KEY_FILE=/path/to/key.json   # or GAM_SERVICE_ACCOUNT_JSON='{...}'
export GAM_SUITE_NETWORK_CODE=<your suite network> GAM_SUITE_ADVERTISER_ID=<an advertiser on it>
export GAM_SUITE_AD_UNIT_IDS=<ad unit>,<ad unit>         # ACTIVE ad units on it
export ENCRYPTION_KEY=<the stack's key>                 # the key is stored encrypted, as the server stores it
uv run python scripts/gam_prerequisites_check.py --suite-network
export DATABASE_URL=postgresql://adcp_user:secure_password_change_me@127.0.0.1:5435/postgres
uv run pytest tests/e2e/ -m requires_gam -v --timeout=300
```

### Maintainer check for a PR's GAM inventory

Use [GAM PR inventory regression](../../.github/workflows/gam-pr.yml) when a
contributor needs help verifying ad-unit targeting. Review the exact commit,
including its tests. A maintainer or admin can choose **Run workflow** on
`main`, enter the open PR number and full reviewed head SHA, and select a suite.

| Suite | What runs on the PR with Google's client stubbed | What trusted main checks on GAM |
|---|---|---|
| `seller` | REST order creation and order approval | Seller's first configured ad unit, including descendants |
| `inventory-profile` | REST profile selection, precedence and mapping fallback on immediate and approved buys | Second distinct configured ad unit, including descendants |

The `inventory-profile` suite requires the inventory-profile BDD module on the PR.
For either suite, every ad-unit case listed by [`contract()`](../../scripts/gam_pr.py)
on `main` must run and produce its expected targeting. A missing case, a
targeting mismatch or a changed PR head stops the live check. Placement cases
run against the stub only. Both suites use dependencies from `main`.

The PR runs inside a disposable container with a private Postgres service.
Treat its result as untrusted. A PR could change its tests to claim success.
A separate hosted runner checks the PR head again and uses only the fixed
targeting rules on `main`. It receives no PR files, logs, caches or request
bodies. Keep the service account in the `gam-nightly` environment restricted to
`main`. Use its existing network settings and approval rules.

The job books one live order and line item per distinct physical target in the
selected suite. It reads each line item back and attempts to archive
both objects even on failure. Archived objects still count toward quota. Avoid
overlap with release and weekly runs. Re-running jobs skips bookings. A fresh
dispatch spends quota again.

Post the run link, suite and tested SHA on the PR. Describe the result as
**REST targeting plus a live GAM inventory round trip**. The PR server never
authenticates to Google. This leaves end-to-end authentication, the full booking
payload and the live `e2e_rest` suite unverified.

## Layered pre-commit model (PR 4 of #1234)

| Layer | Trigger | Enforcement |
|-------|---------|-------------|
| Commit (~12 hooks) | `git commit` | ruff, hygiene, gitleaks, repo-invariants — warm target <2s |
| Pre-push (~11 hooks) | `git push` | docs, routes, contracts, mypy — installed via `default_install_hook_types` |
| pytest `arch_guard` | `make quality` | AST guards in `tests/unit/test_architecture_*.py` |
| CI | PR to main | `make quality-ci` in Quality Gate + dedicated jobs (**20** frozen checks after PR #1379) |

Requires pre-commit ≥3.2.0. Run `pre-commit install` once per clone (installs both commit and pre-push hooks). If `pre-commit install` fails with a version-too-old `FatalError`, upgrade with `uv tool install pre-commit`.

Running `make quality` or `make quality-ci` may update the tracked ratchet
baselines (`.duplication-baseline`, `.type-ignore-baseline`,
`.ruff-complexity-baseline`, `.mypy-untyped-defs-baseline`) when counts
decrease. Commit those updates intentionally; CI runs are ephemeral and do
not persist baseline writes.

Checks invoked directly by `make quality-ci` (not via `pre-commit run --all-files` in the Quality Gate):

- **CI-only** (no commit/pre-push stage): `check_code_duplication`, `check-gam-auth-support`,
  `check_response_attribute_access`.
- **Dual-stage** (`pre-push + ci-step` in the coverage map): `check-route-conflicts`,
  `type-ignore-no-regression`, `check-docs-links`, `no-hardcoded-urls`.

See [`.pre-commit-coverage-map.yml`](../../.pre-commit-coverage-map.yml) for hook migration mapping.

## Alembic migrations

`alembic/versions/` is excluded from `ruff format` in `pyproject.toml`. Never
reformat or edit committed migration files in CI PRs — it violates project policy
and creates review noise.

## GitHub Code Quality vs CodeQL scoping (#1422)

Two separate analyzers can comment on Python PRs:

| Analyzer | Configured by | Alembic exclusions |
|----------|---------------|-------------------|
| **CodeQL** (security workflow) | In-repo [`.github/codeql/codeql-config.yml`](../../.github/codeql/codeql-config.yml) | `paths-ignore: alembic/versions/` — honored |
| **Code Quality** (`github-code-quality[bot]`) | GitHub org/repo **Advanced Security → Code Quality** settings | **Not** driven by `codeql-config.yml`; **path exclusions not available yet** (public preview) |

### Problem

Code Quality flags alembic module globals (`revision`, `down_revision`, `branch_labels`, `depends_on`) as "Unused global variable". Those globals are Alembic's public migration API — false positives on every migration touch.

### Current disposition (2026-07)

GitHub Code Quality **does not support path/directory exclusions** today. Org admins cannot mirror `.github/codeql/codeql-config.yml` `paths-ignore` in Code Quality settings — only language selection and runner choice are exposed. GitHub staff have path customization on the roadmap ([community discussion #186446](https://github.com/orgs/community/discussions/186446)).

**Impact:** bot comments are non-gating (COMMENTED, never a failing check) — comment noise only.

**Options until path exclusion ships:**

1. **Wait** (default) — apply `alembic/versions/` exclusion the moment GitHub ships directory customization. Intended scope is already documented here and cross-linked from [`.github/codeql/codeql-config.yml`](../../.github/codeql/codeql-config.yml) via #1491.
2. **Disable Code Quality for Python** — removes alembic false positives but also drops genuine `src/` findings. All-or-nothing; use only if noise becomes intolerable.

Do **not** hunt org settings for a path-exclusion checkbox that does not exist yet.

Track: [#1422](https://github.com/prebid/salesagent/issues/1422).
