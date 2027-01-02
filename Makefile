.PHONY: setup quality quality-ci quality-full pre-pr lint-fix lint typecheck test-fast test-full
.PHONY: test-stack-up test-stack-down test-all test-cov test-entity
.PHONY: test-int test-bdd test-e2e creative-formats-refresh mutation-check-breaker
.PHONY: check-dormant

setup:
	uv run python scripts/setup-dev.py

# The dormancy/collection guards, without requiring a running service stack.
# Real scenario execution is still graded by test-bdd and the bdd_e2e suite.
check-dormant:
	uv run pytest -q tests/unit/test_bdd_dormancy_baseline.py tests/unit/test_architecture_bdd_no_pass_steps.py tests/unit/test_architecture_feature_file_bound.py tests/unit/test_architecture_bdd_unrouted_is_refused.py tests/unit/test_architecture_bdd_scenario_liveness.py

# Recapture the reference format fixture from the pinned creative agent. Run only when
# the pin or the agent's catalog changes; the reviewed fixture diff is the drift gate.
# Runs inside the e2e compose network and tears it down afterwards. See issue #1418.
creative-formats-refresh:
	./scripts/dev/refresh-reference-formats.sh

quality-ci:
	uv run ruff format --check .
	uv run ruff check .
	uv run ruff check --config ruff-egress.toml --ignore-noqa --no-respect-gitignore src/ scripts/
	uv run ruff check --config ruff-boundary.toml --no-respect-gitignore src/ scripts/
	uv run ruff check --config ruff-ownership.toml --no-respect-gitignore src/ scripts/
	uv run ruff check --config ruff-layers.toml --ignore-noqa --no-respect-gitignore src/core/database/
	uv run ruff check --config ruff-adapter-layer.toml --ignore-noqa --no-respect-gitignore src/adapters/
	uv run ruff check --config ruff-serialization.toml --no-respect-gitignore src/ scripts/
	uv run ruff check --config ruff-environment.toml --no-respect-gitignore src/ scripts/
	# Structural rules, for the checks ruff cannot express. TID251 bans imports and
	# attributes, which is what makes the egress line above work; a credential header is
	# a dict-key string literal, so nothing in ruff or mypy can see it. .ast-grep/rules/
	# is scoped by each rule's own `files:`. Runs HERE and not only at the pre-push stage
	# the hook declares, because this repo's workflow merges locally and never pushes, so
	# a pre-push-only rule never executes at all.
	uv run ast-grep scan --config sgconfig.yml
	uv run mypy src/ .claude/scripts/ --config-file=mypy.ini
	# Layer-2 ratchets. These are declared stages:[pre-push] in .pre-commit-config.yaml, and
	# this repo's documented workflow (ephemeral branches merged LOCALLY, `git push` never run)
	# means the pre-push stage NEVER FIRES. They therefore ran nowhere, and drift accumulated
	# unseen: measured on 2026-09-01, mypy --check-untyped-defs was 15 above its committed
	# baseline on origin/main itself. Running them here is what makes `make quality` the gate
	# the workflow already assumes it is (salesagent-aemue.13).
	uv run python .pre-commit-hooks/check_type_ignore_count.py
	uv run python .pre-commit-hooks/check_fixme_citation_count.py
	uv run python .pre-commit-hooks/check_mypy_untyped_defs_count.py
	uv run python .pre-commit-hooks/check_ruff_complexity_count.py
	uv run python .pre-commit-hooks/check_route_conflicts.py
	uv run python .pre-commit-hooks/check_migration_completeness.py
	uv run python .pre-commit-hooks/check_code_duplication.py
	uv run python .pre-commit-hooks/check-gam-auth-support.py
	uv run python scripts/hooks/check_response_attribute_access.py $$(find src -name '*.py')
	# ALL 38 feature files, bound and unbound, at ZERO -- no --uc filter and no
	# baseline. Widened in three steps: UC-002/UC-003 -> the 16 bound files
	# (salesagent-3dawm.17) -> everything (salesagent-yz8mo), once the 529
	# non-canonical occurrences across 148 invented codes in the 20 unbound files
	# were corrected rather than allowlisted. An invented error code is now
	# unaddable ANYWHERE, including in a file no test module runs -- which is
	# where they were hiding, since an unbound file grades nothing and so never
	# failed on them.
	uv run python scripts/verify_feature_error_codes.py
	uv run python .pre-commit-hooks/check_route_conflicts.py
	uv run python .pre-commit-hooks/check_type_ignore_count.py
	uv run python .pre-commit-hooks/check_ruff_complexity_count.py
	uv run python .pre-commit-hooks/check_mypy_untyped_defs_count.py
	uv run python .pre-commit-hooks/check_fixme_citation_count.py
	uv run python .pre-commit-hooks/check_admin_raw_session_count.py
	uv run python .pre-commit-hooks/check_ad_server_id_branch_count.py
	uv run python .pre-commit-hooks/check_multi_code_status_count.py
	uv run python .pre-commit-hooks/check_adapter_blanket_except_count.py
	uv run python .pre-commit-hooks/check_docs_links.py
	uv run python .pre-commit-hooks/check_hardcoded_urls.py $$(find templates static -type f \( -name '*.html' -o -name '*.js' \) 2>/dev/null)

# tests/harness/ is NOT optional here: tox's `unit` env runs
# `pytest tests/unit/ tests/harness/`, so anything under tests/harness/ was
# graded ONLY by a full-suite run and was invisible to the per-change gate.
# That gap is not theoretical -- tests/harness/test_forward_compat_acceptance.py
# went red on 2026-08-13 and stayed red across 47 commits and 4+ days, because
# every per-bead `make quality` ran a path that did not contain it. Keep this
# target's scope identical to tox's unit env.
quality:
	$(MAKE) quality-ci
	uv run pytest tests/unit/ tests/harness/ -x

quality-full:
	$(MAKE) quality
	./run_all_tests.sh ci

pre-pr: quality-full
	@echo ""
	@echo "✅ All CI checks passed — safe to push and create PR"

lint-fix:
	uv run ruff format .
	uv run ruff check --fix .

lint:
	uv run ruff check .

typecheck:
	uv run mypy src/ .claude/scripts/ --config-file=mypy.ini

test-fast:
	uv run pytest tests/unit/ -x

test-full:
	./run_all_tests.sh ci

# ─── tox-based test targets ──────────────────────────────────────

test-stack-up:
	@echo "Starting Docker test stack..."
	@./scripts/test-stack.sh up

test-stack-down:
	@echo "Stopping Docker test stack..."
	@./scripts/test-stack.sh down

test-all: test-stack-up
	tox -p; rc=$$?; $(MAKE) test-stack-down; exit $$rc

test-cov:
	@echo "Opening coverage report..."
	@open htmlcov/index.html 2>/dev/null || xdg-open htmlcov/index.html 2>/dev/null || echo "Open htmlcov/index.html in your browser"

# ─── Single-suite convenience targets ──────────────────────────
# Usage:
#   make test-int TARGET=tests/integration/test_products.py
#   make test-int TARGET=tests/integration/test_products.py ARGS="-k test_brand -v"
#   make test-bdd TARGET=tests/bdd/ ARGS="-k uc004"
#   make test-e2e TARGET=tests/e2e/test_mcp.py

test-int:
ifndef TARGET
	$(error TARGET is required. Usage: make test-int TARGET=tests/integration/test_file.py)
endif
	scripts/run-test.sh --db $(TARGET) $(ARGS)

test-bdd:
ifndef TARGET
	scripts/run-test.sh --db tests/bdd/ $(ARGS)
else
	scripts/run-test.sh --db $(TARGET) $(ARGS)
endif

test-e2e:
ifndef TARGET
	$(error TARGET is required. Usage: make test-e2e TARGET=tests/e2e/test_file.py)
endif
	scripts/run-test.sh --stack $(TARGET) $(ARGS)

# ─── Mutation gate (explicitly invoked, never part of a suite) ──
# Proves the e2e_rest circuit-breaker scenario actually grades the DEPLOYED
# server's breaker: deletes circuit_breaker.record_failure() from the server,
# rebuilds its image, and requires the scenario to REDDEN. Deliberately not in
# `quality`, `quality-full` or run_all_tests.sh — it runs the in-network bdd_e2e
# suite twice against two builds. See the script header for why it is a script.
mutation-check-breaker:
	scripts/mutation-check-webhook-breaker.sh

# ─── Entity-scoped test runs ────────────────────────────────────
# Usage: make test-entity ENTITY=delivery
#        make test-entity ENTITY="creative and unit"
ENTITY ?= ""
test-entity:
	uv run pytest tests/unit/ tests/integration/ tests/e2e/ tests/admin/ -m "$(ENTITY)" -x -v
