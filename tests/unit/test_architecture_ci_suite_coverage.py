"""Guard: every suite run_all_tests.sh exercises gates CI or is an owned exclusion.

Regression coverage for the post-PR-#1299 silent-breakage gap: PR #1299
merged with CI green, yet ``./run_all_tests.sh`` immediately showed 12 BDD +
32 E2E failures on main. Root cause: the BDD suite had **zero** CI coverage
(no job in ``.github/workflows/ci.yml``), and the aggregation/gating job
must propagate BDD/E2E failures so a red suite turns CI red.

This is a configuration-contract assertion: the workflow file is parsed as
YAML data and the job graph is inspected. It is NOT a source-code AST scan.

Every suite in ``tox.ini`` ``env_list`` maps to a Summary gate job in
``_LOCAL_SUITE_TO_SUMMARY_GATE``, or has an ``UngatedSuite`` record in
``UNGATED_LOCAL_SUITES`` naming the open issue that owns it.
``test_local_suites_map_or_explicit_exclusion`` fails on a new unmapped suite
and on a record whose suite became mapped, so the registry can only shrink.
"""

from dataclasses import dataclass
from enum import StrEnum

import pytest

from scripts.ci.workflow_helpers import load_ci_workflow
from tests.unit._architecture_helpers import assert_violations_match_allowlist, tox_env_list

# Suite jobs that must appear in summary.needs — a suite that runs but is absent
# from summary.needs leaves CI green on its failure (PR #1299 silent-breakage class).
# A frozen literal: parking a suite in UNGATED_LOCAL_SUITES cannot remove one.
REQUIRED_SUMMARY_GATES = frozenset({"unit-tests", "integration-tests", "e2e-tests", "bdd-tests", "admin-ui-tests"})

# Local suite -> the summary.needs job that fails CI when that suite fails.
_LOCAL_SUITE_TO_SUMMARY_GATE: dict[str, str] = {
    "unit": "unit-tests",
    "integration": "integration-tests",
    "bdd": "bdd-tests",
    "admin": "admin-ui-tests",
    "e2e": "e2e-tests",
    # bdd-tests runs pytest tests/collection/ over the shard and in-network records.
    "collection": "bdd-tests",
}


class SuiteGateState(StrEnum):
    """How an ungated local suite relates to CI."""

    NO_AUTOMATED_RUN = "no_automated_run"
    RUNS_REPORT_ONLY = "runs_report_only"
    COVERED_BY_OTHER_JOB = "covered_by_other_job"


@dataclass(frozen=True)
class UngatedSuite:
    """One local suite that does not gate Summary, and the open issue that owns it."""

    owner_issue: int
    state: SuiteGateState
    why: str
    ci_job: str | None = None


UNGATED_LOCAL_SUITES: dict[str, UngatedSuite] = {
    "ui": UngatedSuite(
        owner_issue=2303,
        state=SuiteGateState.NO_AUTOMATED_RUN,
        why=(
            "tox -e ui needs the E2E compose stack and Playwright. No workflow job runs "
            "tests/ui. admin-ui-tests runs tests/admin against Postgres and is not a substitute."
        ),
    ),
    "quality": UngatedSuite(
        owner_issue=2470,
        state=SuiteGateState.COVERED_BY_OTHER_JOB,
        why="quality-gate runs make quality-ci. It does not run tox -e quality.",
        ci_job="quality-gate",
    ),
    "storyboard": UngatedSuite(
        owner_issue=2471,
        state=SuiteGateState.RUNS_REPORT_ONLY,
        why=(
            "storyboard-conformance runs ./run_all_tests.sh storyboard and is absent from "
            "summary.needs until the conformance ledger is re-verified."
        ),
        ci_job="storyboard-conformance",
    ),
}

# Suite -> owner, written separately so swapping two records' owners fails the guard.
_UNGATED_OWNER_ISSUES = {"ui": 2303, "quality": 2470, "storyboard": 2471}


class TestCISuiteCoverage:
    """BDD and E2E suites must run in CI and gate the test summary."""

    @pytest.mark.arch_guard
    def test_bdd_job_exists(self):
        """BDD aggregate + parallel shard jobs must exist in CI."""
        jobs = load_ci_workflow()["jobs"]

        assert "bdd-tests" in jobs, "No 'bdd-tests' aggregate job in .github/workflows/ci.yml."
        assert "bdd-tests-shard" in jobs, "No 'bdd-tests-shard' matrix job in .github/workflows/ci.yml."

    @pytest.mark.arch_guard
    def test_bdd_shards_run_the_bdd_suite(self):
        """Each BDD shard must resolve paths via shard_paths and run pytest."""
        shard_job = load_ci_workflow()["jobs"]["bdd-tests-shard"]
        steps_text = " ".join(
            str(step.get("run", "")) + " " + str(step.get("uses", "")) + " " + str(step.get("with", {}))
            for step in shard_job.get("steps", [])
        )

        assert "shard_paths.py bdd" in steps_text, (
            "bdd-tests-shard must resolve test files via scripts/ci/shard_paths.py bdd."
        )
        assert "./.github/actions/_pytest" in steps_text or "pytest" in steps_text, (
            "bdd-tests-shard must invoke pytest (via _pytest composite or explicit run)."
        )

    @pytest.mark.arch_guard
    def test_bdd_shards_have_postgres_service(self):
        """BDD harnesses use the integration_db fixture (real PostgreSQL)."""
        services = load_ci_workflow()["jobs"]["bdd-tests-shard"].get("services", {})

        assert "postgres" in services, "bdd-tests-shard has no postgres service."

    @pytest.mark.arch_guard
    def test_bdd_aggregate_is_status_proxy_only(self):
        """Aggregate BDD job must gate shard status, not merge coverage."""
        aggregate = load_ci_workflow()["jobs"]["bdd-tests"]
        steps_text = " ".join(str(step.get("run", "")) for step in aggregate.get("steps", []))
        assert "needs.bdd-tests-shard.result" in steps_text, "bdd-tests aggregate must fail when bdd-tests-shard fails."
        assert "coverage combine" not in steps_text, (
            "bdd-tests aggregate must not merge coverage; that belongs in the Coverage job."
        )

    @pytest.mark.arch_guard
    def test_admin_job_has_postgres_service(self):
        """Admin blueprint tests use integration_db and require PostgreSQL."""
        admin_job = load_ci_workflow()["jobs"]["admin-ui-tests"]
        services = admin_job.get("services", {})

        assert "postgres" in services, (
            "The 'admin-ui-tests' job has no 'postgres' service. Admin tests use "
            "the integration_db fixture and require a real PostgreSQL instance."
        )

    @pytest.mark.arch_guard
    def test_integration_job_uses_entity_shards(self):
        """Integration tests must run in parallel entity shards (legacy parity)."""
        integration_job = load_ci_workflow()["jobs"]["integration-tests"]
        matrix = integration_job.get("strategy", {}).get("matrix", {})
        include = matrix.get("include", [])
        groups = {row["group"] for row in include}

        assert groups == {"creative", "product", "media-buy", "infra", "other"}, (
            "integration-tests must shard by entity marker groups to keep CI wall time bounded."
        )

        step_text = " ".join(
            str(step.get("run", "")) + " " + str(step.get("with", {}).get("extra_args", ""))
            for step in integration_job.get("steps", [])
        )
        assert "matrix.marker" in step_text, (
            "integration-tests must filter pytest with matrix.marker, not run the full suite serially."
        )

    @pytest.mark.arch_guard
    def test_integration_shards_use_strict_partition(self):
        """Shards 2–4 must exclude earlier shard markers to avoid duplicate runs."""
        integration_job = load_ci_workflow()["jobs"]["integration-tests"]
        markers = {row["group"]: row["marker"] for row in integration_job["strategy"]["matrix"]["include"]}

        assert markers["creative"] == "creative"
        assert "and not creative" in markers["product"]
        assert "and not creative" in markers["media-buy"]
        assert "and not product" in markers["media-buy"]
        assert "and not creative" in markers["infra"]
        assert "and not product" in markers["infra"]
        assert "and not media_buy" in markers["infra"]
        assert "and not delivery" in markers["infra"]

    @pytest.mark.arch_guard
    def test_quality_gate_does_not_run_unit_tests(self):
        """Quality Gate runs static checks only; unit tests run once in unit-tests."""
        quality_job = load_ci_workflow()["jobs"]["quality-gate"]
        run_steps = " ".join(str(step.get("run", "")) for step in quality_job.get("steps", []))

        assert "make quality-ci" in run_steps, "quality-gate must invoke make quality-ci (no pytest)."
        assert "pytest" not in run_steps, "quality-gate must not re-run unit tests."

    @pytest.mark.arch_guard
    def test_coverage_job_reuses_test_artifacts(self):
        """Coverage gate must not re-run pytest; it combines unit + BDD artifacts."""
        coverage_job = load_ci_workflow()["jobs"]["coverage"]
        needs = coverage_job.get("needs", [])
        steps_text = " ".join(
            str(step.get("name", "")) + " " + str(step.get("uses", "")) for step in coverage_job.get("steps", [])
        )

        assert "unit-tests" in needs, "coverage job must depend on unit-tests."
        assert "bdd-tests-shard" in needs, "coverage job must depend on bdd-tests-shard."
        assert steps_text.count("download-artifact") >= 2, (
            "coverage job must download unit and BDD shard coverage artifacts."
        )
        run_steps = " ".join(str(step.get("run", "")) for step in coverage_job.get("steps", []))
        assert "pytest" not in run_steps, "coverage job must not re-run tests."
        assert "coverage combine" in run_steps, "coverage job must combine unit and BDD coverage data."

    @pytest.mark.arch_guard
    def test_coverage_gate_requires_all_bdd_shard_artifacts(self):
        """Coverage must fail on partial BDD shard artifact sets, not combine survivors."""
        coverage_job = load_ci_workflow()["jobs"]["coverage"]
        run_steps = " ".join(str(step.get("run", "")) for step in coverage_job.get("steps", []))

        assert "SHARD_COUNTS" in run_steps, "coverage gate must read SHARD_COUNTS from shard_split."
        assert "expected_bdd_shards" in run_steps, "coverage gate must bind BDD shard count to a variable."
        assert "Missing BDD coverage artifact for shard" in run_steps, (
            "coverage gate must fail when any shard's .coverage.bdd-N file is missing."
        )
        bdd_downloads = [
            step.get("with", {})
            for step in coverage_job.get("steps", [])
            if step.get("with", {}).get("pattern") == "bdd-shard-*-coverage"
        ]
        assert bdd_downloads, "coverage job must download BDD shard artifacts via bdd-shard-*-coverage pattern."
        assert bdd_downloads[0].get("path") == "bdd-coverage-shards", (
            "BDD shard coverage artifacts must land under bdd-coverage-shards/."
        )

    @pytest.mark.arch_guard
    def test_ci_jobs_declare_permissions_and_timeout(self):
        """Every CI job must declare permissions and timeout (workflow hygiene)."""
        jobs = load_ci_workflow()["jobs"]
        missing: list[str] = []
        for job_name, job in jobs.items():
            if "permissions" not in job:
                missing.append(f"{job_name}: permissions")
            if "timeout-minutes" not in job:
                missing.append(f"{job_name}: timeout-minutes")
        assert not missing, "CI jobs missing hygiene fields:\n" + "\n".join(f"  - {m}" for m in missing)

    @pytest.mark.arch_guard
    def test_summary_gates_every_required_job(self):
        """summary must include every suite gate AND fail for every job in summary.needs."""
        workflow = load_ci_workflow()
        summary = workflow["jobs"]["summary"]
        needs = summary["needs"]
        check_text = " ".join(str(step.get("run", "")) for step in summary.get("steps", []))

        assert isinstance(needs, list) and needs, "summary.needs must list every upstream gate job."
        missing = REQUIRED_SUMMARY_GATES - set(needs)
        assert not missing, (
            f"summary.needs dropped required suite gate(s) {sorted(missing)}. A suite that runs but is "
            "absent from summary.needs leaves CI green on its failure."
        )
        for required in needs:
            assert required in workflow["jobs"], (
                f"summary.needs lists unknown job '{required}'. Update summary.needs or add the missing job definition."
            )
            token = f"needs.{required}.result"
            assert token in check_text, (
                f"summary's result-check step does not inspect '{token}'. "
                f"A failing {required} job would not fail CI even though it is listed in needs[]."
            )

    @pytest.mark.arch_guard
    def test_type_check_uses_make_target(self):
        """Type Check job must invoke the same entrypoint as local make typecheck."""
        type_check = load_ci_workflow()["jobs"]["type-check"]
        run_steps = " ".join(str(step.get("run", "")) for step in type_check.get("steps", []))
        assert "make typecheck" in run_steps, "type-check job must run make typecheck for CI/local parity."

    @pytest.mark.arch_guard
    def test_smoke_tests_do_not_duplicate_skip_guard(self):
        """Skip-decorator enforcement belongs in the smoke suite, not a workflow grep step."""
        smoke_job = load_ci_workflow()["jobs"]["smoke-tests"]
        step_text = " ".join(f"{step.get('name', '')} {step.get('run', '')}" for step in smoke_job.get("steps", []))
        skip_marker = "@" + "pytest" + ".mark.skip"
        assert skip_marker not in step_text, (
            "smoke-tests must not grep for skip decorators in a workflow step; "
            "TestNoSkippedTests is the single source of truth."
        )

    @pytest.mark.arch_guard
    def test_skip_guard_single_source_of_truth_exists(self):
        """The SSoT the workflow delegates to must exist, or enforcement is unguarded."""
        from tests.smoke.test_smoke_basic import TestNoSkippedTests

        assert hasattr(TestNoSkippedTests, "test_no_skip_decorators"), (
            "TestNoSkippedTests.test_no_skip_decorators is the declared single source of truth for skip enforcement."
        )

    @pytest.mark.arch_guard
    def test_bdd_and_e2e_run_on_pull_request(self):
        """The gate is worthless if it doesn't run on PRs.

        Cost-aware: it must reuse the existing pull_request trigger, not add
        new triggers.
        """
        workflow = load_ci_workflow()
        # PyYAML parses the bare ``on:`` key as the boolean True.
        triggers = workflow.get("on", workflow.get(True))

        assert "pull_request" in triggers, (
            "The CI workflow does not trigger on pull_request, so BDD/E2E gating would never run before merge."
        )

    @pytest.mark.arch_guard
    def test_local_suites_map_or_explicit_exclusion(self):
        """Each tox.ini env_list suite maps to a Summary gate or has an owned UngatedSuite record."""
        suites = tox_env_list()
        stale_keys = sorted(suite for suite in _LOCAL_SUITE_TO_SUMMARY_GATE if suite not in suites)
        assert not stale_keys, (
            f"_LOCAL_SUITE_TO_SUMMARY_GATE names suites tox.ini env_list no longer lists: {stale_keys}. "
            "Drop the map entry in the same change, or restore the suite."
        )
        assert_violations_match_allowlist(
            {suite for suite in suites if suite not in _LOCAL_SUITE_TO_SUMMARY_GATE},
            set(UNGATED_LOCAL_SUITES),
            fix_hint=(
                "Map the suite to a Summary gate job in _LOCAL_SUITE_TO_SUMMARY_GATE, "
                "or add an UngatedSuite record that names an open, assigned owner issue."
            ),
        )
        unrequired = sorted(set(_LOCAL_SUITE_TO_SUMMARY_GATE.values()) - REQUIRED_SUMMARY_GATES)
        assert not unrequired, f"mapped Summary jobs {unrequired} are missing from REQUIRED_SUMMARY_GATES"

    @pytest.mark.arch_guard
    def test_ungated_suite_records_are_consistent(self):
        """Owners are distinct and bound to their suite; a named CI job exists and is not a required gate."""
        owners = {suite: record.owner_issue for suite, record in UNGATED_LOCAL_SUITES.items()}
        assert len(set(owners.values())) == len(owners), f"owner issues are not distinct: {owners}"
        assert owners == _UNGATED_OWNER_ISSUES, "an UngatedSuite record names another suite's owner issue"
        jobs = load_ci_workflow()["jobs"]
        for suite, record in UNGATED_LOCAL_SUITES.items():
            assert record.why.strip(), f"{suite}: UngatedSuite.why is empty"
            if record.state is SuiteGateState.NO_AUTOMATED_RUN:
                assert record.ci_job is None, f"{suite} is NO_AUTOMATED_RUN but names CI job {record.ci_job!r}"
                continue
            assert record.ci_job in jobs, f"{suite} names CI job {record.ci_job!r}, which ci.yml does not define"
            assert record.ci_job not in REQUIRED_SUMMARY_GATES, (
                f"{suite} is parked behind {record.ci_job!r}, a required Summary gate. Map the suite instead."
            )
