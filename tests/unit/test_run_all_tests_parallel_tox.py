"""The default in-network run must invoke ``tox -p``, not serial ``tox``.

The runner was serial from 2026-06-18, on an OOM rationale that a live
all-7-suites ``tox -p`` run disproved: the ``PYTEST_XDIST_AUTO_NUM_WORKERS`` /
``BDD_XDIST_N`` caps genuinely reach the in-network tests container, and memory
peaked at ~40.5% of the box -- well under the 70% fail threshold -- with zero
OOM-kills. Serial made the run's critical path the SUM of every suite rather
than the longest one.

Runs the REAL run_all_tests.sh end to end (real arg parsing, real env/suite
resolution, real command construction) rather than grepping its source, so it
asserts on genuine behavior instead of text shape. The principal thing replaced
is the ``docker`` binary on PATH -- a stub that records every invocation and
exits 0 -- because standing up the full Postgres/app/proxy compose stack is not
needed to observe *which command run_all_tests.sh hands to tox*, and doing so
would make this slow, non-hermetic, and dependent on a real Docker daemon.
Docker orchestration is the external boundary being stubbed, not the subject.

The helper scripts run_all_tests.sh calls on the host are copied in REAL
wherever their only reach outside the process is through that stubbed
``docker``; only the one that would touch the host's Python toolchain and
generate real X.509 material is replaced. See ``_REAL_HOST_SCRIPTS`` /
``_HOST_SCRIPT_STUBS``.

Also covers ``scripts/check_truncated_reports.py``, the predicate BOTH runners
apply to decide whether a green-looking run actually reported everything it
collected. Nothing graded it before: it was inline shell in one runner and
absent from the other.
"""

import json
from pathlib import Path

import pytest

from scripts import check_truncated_reports
from scripts.check_truncated_reports import truncation_report
from scripts.ci.shard_split import SHARD_COUNTS
from tests.helpers.run_all_tests import _RUNS_THE_BASH_RUNNER, _run_with_stubbed_docker


def _tox_invocation_tokens(docker_log: Path) -> list[str]:
    """Extracts the argv tokens run_all_tests.sh hands to `tox` inside the
    tests container, from the recorded `docker compose ... run ... tox ...`
    call (the only stubbed `docker` invocation that names `tox`).
    """
    tox_lines = [line for line in docker_log.read_text(encoding="utf-8").splitlines() if " tox " in f" {line} "]
    assert len(tox_lines) == 1, f"expected exactly one docker invocation naming tox, got: {tox_lines!r}"
    tokens = tox_lines[0].split()
    tox_index = tokens.index("tox")
    return tokens[tox_index + 1 :]


@_RUNS_THE_BASH_RUNNER
@pytest.mark.slow
def test_default_run_invokes_tox_with_parallel_flag(tmp_path):
    """The default (no-flag) invocation must run `tox -p`.

    Genuine multi-suite parallelism, matching what the live all-suites run
    proved safe: 7 suites concurrently, ~40.5% peak box memory, no OOM.
    """
    proc, docker_log = _run_with_stubbed_docker(tmp_path)

    assert proc.returncode == 0, (
        f"run_all_tests.sh (stubbed docker) exited {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    )

    tox_args = _tox_invocation_tokens(docker_log)

    assert "-p" in tox_args, (
        "run_all_tests.sh's default tox invocation must include -p (parallel "
        f"multi-suite execution) but did not: tox {' '.join(tox_args)}"
    )


def _published_run(tmp_path: Path) -> Path:
    runs = list((tmp_path / "workdir" / "test-results").glob("innet_*"))
    assert len(runs) == 1, runs
    return runs[0]


@_RUNS_THE_BASH_RUNNER
@pytest.mark.slow
def test_the_run_records_the_gam_network_its_preflight_stated(tmp_path):
    """meta.json and the run's last line carry the preflight's "GAM: ..." statement (here the stand-in's)."""
    import json

    # A GAM setting hands the decision to the preflight; with none the runner answers itself.
    proc, _ = _run_with_stubbed_docker(tmp_path, GAM_SUITE_NETWORK_CODE="1")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    meta = json.loads((_published_run(tmp_path) / "meta.json").read_text())
    assert (meta["gam_network"], proc.stdout.splitlines()[-1]) == (
        "configured, network stand-in",
        "GAM network: configured, network stand-in",
    )


@_RUNS_THE_BASH_RUNNER
@pytest.mark.slow
def test_the_fast_path_publishes_its_shards_as_one_bdd_inprocess(tmp_path):
    """Every reader keys on one report per suite, and `.suites` must name what is published."""
    proc, docker_log = _run_with_stubbed_docker(tmp_path, E2E_WORKERS="2", BDD_SHARD_XDIST_N="")

    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    shard_envs = [f"bdd-inprocess-s{shard}" for shard in range(1, SHARD_COUNTS["bdd"] + 1)]
    assert ",".join(shard_envs) in " ".join(_tox_invocation_tokens(docker_log))

    run = _published_run(tmp_path)
    report = json.loads((run / "bdd_inprocess.json").read_text(encoding="utf-8"))
    assert report["summary"]["total"] == len(shard_envs)
    payloads = json.loads((run / "payloads" / "bdd_inprocess.json").read_text(encoding="utf-8"))
    assert sorted(payloads["nodes"]) == shard_envs
    assert not list(run.rglob("bdd-inprocess-s*.json"))

    suites = (run / ".suites").read_text(encoding="utf-8").strip().split(",")
    assert "bdd_inprocess" in suites
    assert not [suite for suite in suites if suite.startswith("bdd-inprocess-s")]


@_RUNS_THE_BASH_RUNNER
@pytest.mark.slow
@pytest.mark.parametrize(
    ("bdd_xdist_n", "per_shard"),
    [("", 8 // SHARD_COUNTS["bdd"]), ("16", 16 // SHARD_COUNTS["bdd"])],
)
def test_the_shards_divide_the_callers_worker_budget(tmp_path, bdd_xdist_n, per_shard):
    """cassini asks for BDD_XDIST_N=16. Ignoring it would halve the box's BDD workers."""
    # Both named explicitly: this suite itself runs inside a shard-aware runner's env.
    proc, _ = _run_with_stubbed_docker(tmp_path, E2E_WORKERS="8", BDD_XDIST_N=bdd_xdist_n, BDD_SHARD_XDIST_N="")

    assert f"BDD_SHARD_XDIST_N={per_shard} " in proc.stdout, proc.stdout


@_RUNS_THE_BASH_RUNNER
@pytest.mark.slow
def test_a_dead_shard_fails_the_run_and_publishes_no_merged_suite(tmp_path):
    """A survivor published alone would be internally consistent and go green."""
    proc, _ = _run_with_stubbed_docker(tmp_path, E2E_WORKERS="2", DOCKER_STUB_DEAD_SUITE="bdd-inprocess-s2")

    assert proc.returncode == 1, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    assert "refusing to publish a partial suite" in proc.stderr

    run = _published_run(tmp_path)
    assert not (run / "bdd_inprocess.json").exists()
    assert (run / "bdd-inprocess-s1.json").exists()


# ---------------------------------------------------------------------------
# The truncation predicate both runners share
# ---------------------------------------------------------------------------


def _write_report(directory: Path, name: str, **summary) -> None:
    (directory / name).write_text(json.dumps({"summary": summary}), encoding="utf-8")


def test_a_suite_that_reported_everything_it_collected_is_not_flagged(tmp_path):
    _write_report(tmp_path, "unit.json", collected=5846, total=5846, deselected=0, failed=0)
    assert truncation_report(str(tmp_path)) == []


def test_a_deselected_suite_is_not_mistaken_for_a_truncated_one(tmp_path):
    """`collected` counts what collection FOUND, before -m/-k filtering.

    The plain `bdd` env legitimately reports collected 9895 / deselected 323 /
    total 9572. Without subtracting deselection this predicate reddens every
    marker-filtered suite -- a guard that cries wolf gets deleted.
    """
    _write_report(tmp_path, "bdd.json", collected=9895, total=9572, deselected=323, failed=0)
    assert truncation_report(str(tmp_path)) == []


def test_a_truncated_suite_is_flagged_even_though_it_claims_zero_failures(tmp_path):
    """The signature of the bug: items missing, `failed` reading 0.

    A dead xdist worker ends the session after relaying only the tests already
    collected back, so exit code and `failed` both say the run was fine.
    """
    _write_report(tmp_path, "unit.json", collected=5846, total=5430, deselected=0, failed=0)

    problems = truncation_report(str(tmp_path))

    assert len(problems) == 1, problems
    assert "416 item(s) never reported" in problems[0], problems[0]


def test_an_unreadable_report_is_a_finding_not_a_pass(tmp_path):
    """A truncated run can also corrupt its own JSON; silence would be wrong."""
    (tmp_path / "unit.json").write_text("{not json", encoding="utf-8")

    problems = truncation_report(str(tmp_path))

    assert len(problems) == 1 and "unreadable" in problems[0], problems


def test_a_half_written_identity_record_is_not_reported_as_a_truncated_suite(tmp_path):
    """``meta.json`` is not a suite report, and the SAME event produces both.

    A whole identity record is inert here -- it carries no ``summary``, so
    ``collected`` and ``total`` are both absent and the predicate above returns
    nothing. The case that is NOT inert is the one the predicate exists for: a
    run killed mid-write leaves a half-written ``meta.json``, and read as a
    report that is "unreadable", which this check reddens with the diagnosis
    "the run is TRUNCATED" and "an xdist worker died". Both sentences would be
    about the identity record rather than about any suite, and they would fail a
    run whose suites all reported in full.
    """
    _write_report(tmp_path, "unit.json", collected=10, total=10, deselected=0, failed=0)
    (tmp_path / "meta.json").write_text('{\n "schema": 1,\n "commit": "0c53', encoding="utf-8")

    assert truncation_report(str(tmp_path)) == []


def test_the_predicate_exits_non_zero_so_a_shell_caller_can_branch_on_it(tmp_path):
    """Both runners consume this through `if ! python3 ...`, not by parsing."""
    _write_report(tmp_path, "unit.json", collected=100, total=40, deselected=0, failed=0)
    assert check_truncated_reports.main(["check_truncated_reports.py", str(tmp_path)]) == 1

    _write_report(tmp_path, "unit.json", collected=100, total=100, deselected=0, failed=0)
    assert check_truncated_reports.main(["check_truncated_reports.py", str(tmp_path)]) == 0
