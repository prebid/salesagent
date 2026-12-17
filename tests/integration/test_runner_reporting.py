"""Runner output/artifact contracts have no buyer wire, so BDD cannot reach them.

Run the real shell orchestrators; only Docker, the test command and audit engine
are replaced at their external process boundaries.
"""

import json
import re

import pytest

from scripts.audit.run_identity import adcp_pin
from scripts.check_truncated_reports import truncation_report
from scripts.report_suite_failures import failure_report
from tests.helpers.run_all_tests import _RUNS_THE_BASH_RUNNER, _run_with_stubbed_docker


@_RUNS_THE_BASH_RUNNER
@pytest.mark.parametrize("args", [(), ("ci", "tests/test_stub.py")], ids=["in-network", "targeted-host"])
@pytest.mark.parametrize("audit_exit", [0, 23], ids=["audit-passes", "audit-fails"])
def test_real_runner_retains_audit_diagnostics_and_emits_plain_verdict(tmp_path, args, audit_exit):
    proc, _ = _run_with_stubbed_docker(tmp_path, args=args, RUN_ALL_SKIP_AUDIT="0", AUDIT_STUB_EXIT=str(audit_exit))

    assert proc.returncode == (0 if audit_exit == 0 else 1), proc.stdout + proc.stderr
    verdict = "Security audit passed" if audit_exit == 0 else "Security audit FAILED (exit 23)"
    assert re.search(rf"^{re.escape(verdict)}(?:$| —)", proc.stdout, re.MULTILINE), proc.stdout
    (audit_log,) = (tmp_path / "workdir" / "test-results").glob("*/security_audit.log")
    assert audit_log.read_text() == "audit stdout\naudit stderr\n"
    assert json.loads(audit_log.with_name("meta.json").read_text())["adcp"] == adcp_pin()
    if audit_exit:
        assert "audit stderr" in proc.stdout, proc.stdout


@_RUNS_THE_BASH_RUNNER
@pytest.mark.parametrize("tree", ["clean", "dirty", None], ids=["clean", "dirty", "unidentified"])
def test_targeted_runner_writes_real_identity_before_the_test_command(tmp_path, tree):
    commit = "a" * 40 if tree else ""
    observation = tmp_path / "metadata-at-test-start.txt"
    proc, _ = _run_with_stubbed_docker(
        tmp_path,
        args=("ci", "tests/test_stub.py"),
        SA_RUN_COMMIT=commit,
        SA_RUN_BRANCH="work/runner-contract" if tree else "",
        SA_RUN_TREE=tree or "",
        RUNNER_TEST_META_OBSERVATION=str(observation),
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert observation.read_text().strip().endswith("/meta.json")
    (metadata_path,) = (tmp_path / "workdir" / "test-results").glob("*/meta.json")
    metadata = json.loads(metadata_path.read_text())
    assert (metadata["commit"], metadata["branch"], metadata["tree"], metadata["source"]) == (
        commit or None,
        "work/runner-contract" if tree else None,
        tree,
        "env" if tree else "absent",
    )
    assert metadata["adcp"] == adcp_pin()


@_RUNS_THE_BASH_RUNNER
@pytest.mark.parametrize(
    ("report", "expected_exit"),
    [
        ({"exitcode": 0}, 0),
        ({"exitcode": 5}, 1),
        ({}, 1),
        (None, 1),
    ],
    ids=["passed-report", "failed-report", "missing-exitcode", "invalid-report"],
)
def test_host_identity_is_not_a_pytest_report_but_invalid_reports_fail(tmp_path, report, expected_exit):
    payload = "not JSON" if report is None else json.dumps({"summary": {"total": 1, "collected": 1}, **report})
    proc, _ = _run_with_stubbed_docker(tmp_path, runner="run_all_tests_host.sh", args=("ci",), HOST_STUB_REPORT=payload)

    assert proc.returncode == expected_exit, proc.stdout + proc.stderr
    (metadata_path,) = (tmp_path / "workdir" / "test-results").glob("*/meta.json")
    assert json.loads(metadata_path.read_text())["adcp"] == adcp_pin()


@_RUNS_THE_BASH_RUNNER
def test_audit_failure_does_not_replace_an_existing_runner_failure(tmp_path):
    proc, _ = _run_with_stubbed_docker(
        tmp_path, RUN_ALL_SKIP_AUDIT="0", AUDIT_STUB_EXIT="23", DOCKER_STUB_TOX_EXIT="17"
    )

    assert proc.returncode == 17, proc.stdout + proc.stderr
    assert "Security audit FAILED (exit 23)" in proc.stdout
    (audit_log,) = (tmp_path / "workdir" / "test-results").glob("*/security_audit.log")
    assert "audit stderr" in audit_log.read_text()


@_RUNS_THE_BASH_RUNNER
@pytest.mark.parametrize(
    "args", [("ci", "tests/test_stub.py"), ("quick",), ("ci",)], ids=["targeted", "quick", "full-host"]
)
def test_host_declares_exact_scheduled_reports_before_execution(tmp_path, args):
    observation = tmp_path / "roster-at-start.txt"
    proc, _ = _run_with_stubbed_docker(
        tmp_path, runner="run_all_tests_host.sh", args=args, RUNNER_TEST_ROSTER_OBSERVATION=str(observation)
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    (roster,) = (tmp_path / "workdir" / "test-results").glob("*/.suites")
    names = roster.read_text().strip().split(",")
    assert observation.read_text().strip().split(",") == names
    reports = {path.stem for path in roster.parent.glob("*.json") if path.name != "meta.json"}
    assert set(names) == reports
    if len(args) > 1:
        assert names == ["targeted"]
    elif args == ("quick",):
        assert set(names) == {"unit", "integration"}


@_RUNS_THE_BASH_RUNNER
def test_a_declared_targeted_report_cannot_silently_disappear(tmp_path):
    proc, _ = _run_with_stubbed_docker(tmp_path, args=("ci", "tests/test_stub.py"), RUNNER_TEST_DEAD_SUITE="targeted")

    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "targeted.json: unreadable" in proc.stdout + proc.stderr


@_RUNS_THE_BASH_RUNNER
def test_shared_checkers_read_the_published_full_network_roster(tmp_path):
    proc, _ = _run_with_stubbed_docker(tmp_path, E2E_WORKERS="2", BDD_SHARD_XDIST_N="")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    (roster,) = (tmp_path / "workdir" / "test-results").glob("innet_*/.suites")
    names = set(roster.read_text().strip().split(","))
    assert {"bdd_inprocess", "bdd_e2e", "quality"} <= names
    assert "bdd" not in names
    assert not any(name.startswith("bdd-inprocess-s") for name in names)
    assert {path.stem for path in roster.parent.glob("*.json") if path.name != "meta.json"} == names
    # An incomplete identity is still not a suite, with or without a roster.
    (roster.parent / "meta.json").write_text('{"schema":')
    for checker in (truncation_report, failure_report):
        assert checker(str(roster.parent)) == []
    (roster.parent / "quality.json").unlink()
    for checker in (truncation_report, failure_report):
        assert any("quality.json: unreadable" in problem for problem in checker(str(roster.parent)))


@_RUNS_THE_BASH_RUNNER
@pytest.mark.parametrize("stale_project", [None, "other-running-project"])
def test_failed_host_startup_runs_both_owned_cleanups_and_preserves_status(tmp_path, stale_project):
    proc, docker_log = _run_with_stubbed_docker(
        tmp_path,
        runner="run_all_tests_host.sh",
        args=("ci",),
        initial_stack_project=stale_project,
        DOCKER_STUB_BUILD_EXIT="31",
        COMPOSE_PROJECT_NAME="unowned-ambient-project",
    )

    assert proc.returncode == 31, proc.stdout + proc.stderr
    assert "checkout stack torn down" in proc.stdout
    assert "Stack stopped" in proc.stdout
    commands = docker_log.read_text().splitlines()
    downs = [line for line in commands if " down -v" in line]
    assert downs and all(re.search(r"-p adcp-test-[0-9a-f]{8} down -v", line) for line in downs)
    assert all("other-running-project" not in line and "unowned-ambient-project" not in line for line in commands)
    assert not (tmp_path / "workdir/.test-stack.env").exists()


@_RUNS_THE_BASH_RUNNER
@pytest.mark.parametrize("receipt", [None, ""], ids=["missing", "empty"])
def test_test_stack_down_without_a_receipt_never_uses_an_ambient_project(tmp_path, receipt):
    proc, docker_log = _run_with_stubbed_docker(
        tmp_path,
        runner="scripts/test-stack.sh",
        args=("down",),
        initial_stack_project=receipt,
        COMPOSE_PROJECT_NAME="unowned-ambient-project",
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert not docker_log.read_text().strip()


@_RUNS_THE_BASH_RUNNER
@pytest.mark.parametrize("ambient_ports", [False, True], ids=["absent-ports", "old-ports"])
def test_test_stack_status_reports_pending_ports_for_startup_receipt(tmp_path, monkeypatch, ambient_ports):
    for key in ("POSTGRES_PORT", "ADCP_SALES_PORT", "ADCP_TLS_PORT", "WEBHOOK_CAPTURE_PORT"):
        if ambient_ports:
            monkeypatch.setenv(key, "55555")
        else:
            monkeypatch.delenv(key, raising=False)
    proc, _ = _run_with_stubbed_docker(
        tmp_path, runner="scripts/test-stack.sh", args=("status",), initial_stack_project="adcp-test-1234abcd"
    )

    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "COMPOSE_PROJECT_NAME=adcp-test-1234abcd" in proc.stdout
    assert "POSTGRES_PORT=<pending>" in proc.stdout
    assert "ADCP_SALES_PORT=<pending>" in proc.stdout
    assert "55555" not in proc.stdout


@_RUNS_THE_BASH_RUNNER
def test_failed_test_stack_teardown_retains_receipt_and_reports_failure(tmp_path):
    proc, _ = _run_with_stubbed_docker(
        tmp_path,
        runner="scripts/test-stack.sh",
        args=("down",),
        initial_stack_project="adcp-test-1234abcd",
        DOCKER_STUB_DOWN_EXIT="47",
    )

    assert proc.returncode == 47, proc.stdout + proc.stderr
    assert "injected Docker teardown failure" in proc.stderr
    assert "Stack stopped" not in proc.stdout
    assert "adcp-test-1234abcd" in (tmp_path / "workdir/.test-stack.env").read_text()
