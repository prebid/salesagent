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
import shutil
import socket
import ssl
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import check_truncated_reports
from scripts.check_truncated_reports import truncation_report
from scripts.ci.shard_split import SHARD_COUNTS
from tests.helpers.bash_stubs import run_bash_with_stubs
from tests.helpers.local_http_origin import run_local_origin
from tests.helpers.tls_material import load_gen_test_tls, server_ssl_context
from tests.unit._run_all_tests_helpers import REPO_ROOT, RUNNER

_DOCKER_STUB = """#!/usr/bin/env bash
# Records every invocation of this fake `docker` (argv, space-joined and JSON) to
# $DOCKER_STUB_LOG, then reports success unconditionally so run_all_tests.sh's
# control flow proceeds exactly as it would against a real, healthy stack.
#
# "As it would against a healthy stack" includes WRITING THE REPORTS. tox runs
# inside the container, so nothing writes `<suite>.json` when `docker` is
# stubbed -- and the runner's missing-report branch correctly fails a
# run that produced none ("a suite that produced none was not measured"). A stub
# that swallows the tox call without leaving reports behind is simulating a
# stack where every suite died, not a healthy one. Emit a minimal report per
# suite on the tox invocation so the simulation is faithful; the shape is what
# scripts/check_truncated_reports.py reads (collected/total/deselected).
#
# The suites are whatever the runner just asked tox for (`... tests tox -p -e
# a,b,c`), so they are read off the invocation rather than restated here: a
# hard-coded list silently stops covering a suite the moment one is added, and
# the runner then fails the run for a report the stub never wrote -- which is
# how the `quality` env, added to ALL_SUITES upstream, turned this simulation
# into a red run that said nothing about the runner.
#
# They go where tox.ini sends them: $SUITE_REPORT_DIR, the container path the runner
# exports, which the `.:/app` bind mount maps onto this working directory. Writing
# them anywhere else would grade a runner that looks in the wrong place.
printf '%s\\n' "$*" >> "$DOCKER_STUB_LOG"
"$RUNNER_TEST_PYTHON" -c 'import json, sys; open(sys.argv[1], "a").write(json.dumps(sys.argv[2:]) + "\\n")' "$DOCKER_STUB_LOG.argv.jsonl" "$@"
case "$*" in
  *"port tls-proxy 8443") printf '127.0.0.1:55343\\n' ;;
  *build*) printf 'Building external image\\n' ;;
  *tox*)
    _reports="${SUITE_REPORT_DIR#/app/}"
    mkdir -p "$_reports/payloads"
    _envs="" _seen_tox=0 _take_next=0
    for _arg in "$@"; do
      if [ "$_take_next" = 1 ]; then _envs="$_arg"; break; fi
      # Only tox's own -e: `docker compose run` takes -e KEY=VAL too.
      if [ "$_seen_tox" = 1 ] && [ "$_arg" = "-e" ]; then _take_next=1; fi
      [ "$_arg" = "tox" ] && _seen_tox=1
    done
    for _s in ${_envs//,/ }; do
      # A suite that died before writing anything.
      [ "$_s" = "${DOCKER_STUB_DEAD_SUITE:-}" ] && continue
      printf '%s' '{"summary": {"collected": 1, "total": 1, "passed": 1, "deselected": 0}, "exitcode": 0}' \\
        > "$_reports/${_s}.json"
      # A BDD suite now emits TWO artifacts: the pytest report and the dispatched-request
      # payload capture (tests/bdd/payload_capture.py), and the runner fails a run whose
      # BDD suite produced no payload artifact for the same reason it fails one that
      # produced no report -- a suite that produced none was not measured. Emitting only
      # the report here would simulate a stack whose BDD suites all died halfway, which
      # is the failure this stub's comment above already warns against.
      case "$_s" in bdd*) printf '%s' "{\\"run\\": {\\"collected\\": 1}, \\"nodes\\": {\\"$_s\\": []}}" > "$_reports/payloads/${_s}.json" ;; esac
      # The storyboard suite publishes the runner's per-protocol summary to
      # test-results/ (tests/storyboard/test_storyboard_conformance.py, _publish_summary),
      # and the runner keeps that score inside the run directory -- a storyboard env that
      # produced no summary reads as not measured, so a healthy simulation writes both.
      case "$_s" in storyboard)
        mkdir -p test-results
        for _p in mcp a2a; do printf '%s' '{"passed": 1, "failed": 0, "failures": []}' > "test-results/storyboard_summary_${_p}.json"; done ;;
      esac
    done
    ;;
esac
exit 0
"""

#: Helper scripts run_all_tests.sh executes ON THE HOST that are copied in for
#: REAL, repo-relative to REPO_ROOT. Each one's only reach outside its own
#: process is through `docker`, which is already stubbed, so running the genuine
#: article is both hermetic and more faithful than a hand-written double:
#:
#:   creative-agent-stack.sh   `build` is docker image inspect/build/tag only.
#:   dev/alloc-e2e-subnet.sh   pure `ipaddress` arithmetic over the subnets
#:                             `docker network inspect` reports; against the
#:                             stub it sees none taken and prints a real
#:                             `E2E_NETWORK_SUBNET=<cidr>` for the runner's
#:                             `eval "export $(...)"` to consume. A double that
#:                             printed nothing would leave that variable unbound
#:                             under `set -u`.
#:   check_truncated_reports.py  pure-stdlib JSON arithmetic over $RESULTS_DIR
#:                             (main, PR #2091): the runner shells out to it
#:                             after collecting reports so a truncated suite is
#:                             not mistakable for a green one. It reaches
#:                             nothing outside the workdir, and its absence is
#:                             not inert -- whichever report-extraction shape
#:                             run_all_tests.sh settles on, a populated
#:                             $RESULTS_DIR makes the runner invoke it, and a
#:                             missing file would surface only as a python3
#:                             "No such file or directory" the rot guard below
#:                             has to name.
#:   report_suite_failures.py  the runner's second post-collection check (a suite
#:                             can report "failed 0" everywhere and still exit
#:                             non-zero), same pure-stdlib reach.
#:   _suite_reports.py         not invoked directly -- it is the report walk the
#:                             two checks above both import. Listing only the
#:                             entry points was how this sandbox went stale
#:                             once: it copies files rather than the tree, so a
#:                             missing shared dependency hands the runner a
#:                             scripts/ dir that cannot execute the checks it
#:                             invokes.
#:   audit/run_identity.py     the run's tree identity, written before any suite
#:                             (pure stdlib + `git`, reaching only the workdir).
#:                             BOTH an entry point and the shared dependency the
#:                             bullet above describes: the runner invokes it, and
#:                             _suite_reports.py imports its IDENTITY_FILE to
#:                             keep the record out of the report walk. The
#:                             workdir is not a repository, so it records an
#:                             absent identity and warns -- which is the faithful
#:                             simulation of the CI box, where git cannot name a
#:                             commit either.
_REAL_HOST_SCRIPTS = (
    "run_all_tests_host.sh",
    "scripts/test-stack.sh",
    "scripts/security-audit.sh",
    "scripts/security-ignored-vulns.sh",
    "scripts/creative-agent-stack.sh",
    "scripts/dev/alloc-e2e-subnet.sh",
    "scripts/check_truncated_reports.py",
    "scripts/report_suite_failures.py",
    "scripts/_suite_reports.py",
    "scripts/audit/run_identity.py",
    "scripts/ci/merge_shard_reports.py",
    "scripts/ci/shard_split.py",
    "scripts/ci/__init__.py",
)

#: Helper scripts run_all_tests.sh executes on the host that must NOT run for
#: real, mapped to the stub that replaces each.
#:
#: shard_paths.py reads the real tests/bdd tree, which this sandbox does not have. The
#: partition itself is graded by tests/collection/test_architecture_ci_bdd_shard_partition.py.
#:
#: ensure-test-tls.sh searches the HOST for a Python that has `cryptography`
#: (trying `uv run python`, which resolves and builds project environments) and
#: then generates real X.509 material on disk. That is host and toolchain reach,
#: and none of it bears on which command the runner hands to tox. Exiting 0 is
#: the faithful simulation: the runner reads it as "TLS material is present" and
#: skips its in-container fallback.
_HOST_SCRIPT_STUBS = {
    "scripts/ci/shard_paths.py": """print("tests/bdd/test_stub.py")
""",
    "scripts/dev/ensure-test-tls.sh": """#!/usr/bin/env bash
# Stands in for scripts/dev/ensure-test-tls.sh: reports that the stack's TLS
# material exists, without touching the host's Python toolchain or writing
# certificates. See _HOST_SCRIPT_STUBS.
exit 0
""",
    # storyboard-signing-env.sh derives the storyboard agent's signed-requests settings by
    # running `uv run python -m scripts.setup.storyboard_signing`, which resolves and builds
    # project environments -- the same host-toolchain reach ensure-test-tls.sh is stubbed
    # for, and none of it bears on which command the runner hands to tox.
    #
    # NO `exit 0` HERE, unlike the stub above: the runner SOURCES this one, so an `exit`
    # would end run_all_tests.sh itself at that line and the test would be asserting on a
    # run that never reached tox. Falling off the end returns 0, which is the faithful
    # simulation -- the runner reads it as "the settings were derived" and proceeds with
    # them unset, which is exactly what a stack brought up without them looks like.
    "scripts/dev/storyboard-signing-env.sh": """#!/usr/bin/env bash
# Stands in for scripts/dev/storyboard-signing-env.sh: exports nothing and returns 0,
# without reaching the host's Python toolchain. See _HOST_SCRIPT_STUBS.
:
""",
    # The GAM configuration preflight calls Google Ad Manager under the configured service
    # account: network reach, and none of it bears on which command the runner hands to tox.
    # A passing preflight is the faithful simulation. The gate itself is graded in
    # tests/unit/test_gam_suite_network_preflight.py.
    "scripts/gam_prerequisites_check.py": """print("GAM: configured, network stand-in")
""",
}


# run_all_tests.sh is the Docker-stack orchestrator for Linux and macOS hosts. Beyond
# bash it asserts POSIX permission bits on the bind-mounted logs/ directory and calls a
# host python3, none of which a Windows checkout has.
_RUNS_THE_BASH_RUNNER = pytest.mark.posix_only(
    "runs run_all_tests.sh, which checks POSIX permission bits on bind-mounted dirs and calls a host python3"
)


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


def _provision_runner_dependencies(workdir: Path) -> None:
    """Populates `workdir` with run_all_tests.sh and the helpers it shells out to.

    Copying is deliberate over stubbing wherever the real script's only external
    boundary is the stubbed `docker` -- see _REAL_HOST_SCRIPTS.
    """
    shutil.copy2(RUNNER, workdir / "run_all_tests.sh")

    for relative in _REAL_HOST_SCRIPTS:
        source = REPO_ROOT / relative
        assert source.is_file(), (
            f"{relative} is copied into this test's stub workdir but no longer exists in the repo; "
            "run_all_tests.sh's host dependencies have moved -- update _REAL_HOST_SCRIPTS."
        )
        destination = workdir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)

    for relative, body in _HOST_SCRIPT_STUBS.items():
        destination = workdir / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(body, encoding="utf-8")
        _make_executable(destination)


def _run_with_stubbed_docker(
    tmp_path: Path, *, args: tuple[str, ...] = (), **extra_env: str
) -> tuple[subprocess.CompletedProcess, Path]:
    """Runs the real run_all_tests.sh default invocation with `docker` stubbed.

    Returns the completed process and the path to the log of every command the
    script attempted to hand to `docker`.
    """
    workdir = tmp_path / "workdir"
    workdir.mkdir(parents=True)
    _provision_runner_dependencies(workdir)

    docker_log = tmp_path / "docker_calls.log"
    docker_log.touch()

    proc = run_bash_with_stubs(
        ["run_all_tests.sh", *args],
        stub_dir=tmp_path / "stub_bin",
        stubs={
            "docker": _DOCKER_STUB,
            "docker-compose": _DOCKER_STUB,
            "curl": """#!/usr/bin/env bash
printf 'curl %s\\n' "$*" >> "$DOCKER_STUB_LOG"
case "$*" in
  *creative-agent.localhost*health*)
    count="$(cat "$CREATIVE_HEALTH_STUB_COUNT" 2>/dev/null || echo 0)"
    count=$((count + 1))
    printf '%s' "$count" > "$CREATIVE_HEALTH_STUB_COUNT"
    [ "$count" -le "${CREATIVE_HEALTH_STUB_DELAY:-0}" ] && exit 7
    exit "${CREATIVE_HEALTH_STUB_EXIT:-0}" ;;
  */health*) exit 0 ;;
  *) echo "unexpected curl command: $*" >&2; exit 97 ;;
esac
""",
            "uv": """#!/usr/bin/env bash
[ "$1" = run ] || exit 97
shift
[ "$1" = --quiet ] && shift
case "$1" in
  python)
    shift
    case "$*" in
      *"from src.core.tools._boundary import invoke_tool"*) exit 0 ;;
      *) exec "$RUNNER_TEST_PYTHON" "$@" ;;
    esac ;;
  pytest)
    printf '%s\\n' "$CREATIVE_AGENT_URL" "$CREATIVE_AGENT_ORIGIN" "$SSL_CERT_FILE" \\
      "$ADCP_TLS_PORT" "$COMPOSE_PROJECT_NAME" > "$RUNNER_TEST_ENV_OBSERVATION"
    for arg in "$@"; do
      case "$arg" in --json-report-file=*) report="${arg#*=}" ;; esac
    done
    printf '%s' '{"summary":{"collected":1,"total":1,"passed":1},"exitcode":0}' > "$report"
    ;;
  *) echo "unexpected uv command: $*" >&2; exit 97 ;;
esac
""",
            "uvx": '#!/usr/bin/env bash\n[ "$1" = uv-secure ] || exit 97\nexit 0\n',
            "sleep": "#!/usr/bin/env bash\nexit 0\n",
        },
        env={
            "DOCKER_STUB_LOG": str(docker_log),
            "RUNNER_TEST_PYTHON": sys.executable,
            "RUNNER_TEST_ENV_OBSERVATION": str(tmp_path / "pytest-env.txt"),
            "CREATIVE_HEALTH_STUB_COUNT": str(tmp_path / "creative-health-count.txt"),
            # The dedicated CI security-audit check already owns this scan; skip it
            # here so a missing/real uvx on the test box can't affect this test.
            "RUN_ALL_SKIP_AUDIT": "1",
            **extra_env,
        },
        cwd=workdir,
    )

    # The rot guard. run_all_tests.sh gaining another host helper is the failure
    # this harness has already suffered once (a cross-branch merge added two,
    # and the run died at line 219 before reaching the assertion below). Naming
    # the missing path here turns that into a one-line diagnosis, and catches
    # the SILENT variant too -- a new dependency invoked as `helper.sh || true`
    # leaves the exit code 0 while the runner takes a branch it would never take
    # in production.
    missing = [line for line in proc.stderr.splitlines() if "No such file or directory" in line]
    assert not missing, (
        "run_all_tests.sh reached for a host file this stub workdir does not provide:\n"
        + "\n".join(missing)
        + "\n\nAdd it to _REAL_HOST_SCRIPTS (copy it, if its only external boundary is the "
        "stubbed `docker`) or to _HOST_SCRIPT_STUBS (double it, if running it for real would "
        "touch the network, the host toolchain, or a live Docker daemon)."
    )

    return proc, docker_log


@_RUNS_THE_BASH_RUNNER
@pytest.mark.parametrize("health_exit", [0, 60], ids=["healthy", "untrusted-certificate"])
def test_host_runner_uses_only_its_project_creative_tls_and_cleans_up(tmp_path, health_exit):
    proc, docker_log = _run_with_stubbed_docker(
        tmp_path,
        args=("ci", "tests/test_stub.py"),
        CREATIVE_HEALTH_STUB_EXIT=str(health_exit),
        CREATIVE_HEALTH_STUB_DELAY="2" if health_exit == 0 else "0",
    )
    calls = docker_log.read_text().splitlines()
    assert (proc.returncode == 0) == (health_exit == 0), proc.stdout + proc.stderr
    assert not any("agent.localhost:9443" in call or "localhost:9999" in call for call in calls), calls
    assert not any("rm -f creative-agent" in call or "--name creative-agent" in call for call in calls), calls
    image_check = next(i for i, call in enumerate(calls) if call.startswith("image inspect adcp-creative-agent:"))
    stack_start = next(i for i, call in enumerate(calls) if " up -d" in call)
    assert image_check < stack_start, calls
    assert any(
        "--cacert .test-tls/ca.pem" in call
        and "https://creative-agent.localhost:55343/api/creative-agent/health" in call
        for call in calls
    ), calls
    cleanup = [call for call in calls[stack_start + 1 :] if " down -v" in call]
    assert len(cleanup) == 1 and "-p adcp-test-" in cleanup[0], calls
    observation = tmp_path / "pytest-env.txt"
    assert observation.exists() == (health_exit == 0)
    assert (tmp_path / "creative-health-count.txt").read_text() == ("3" if health_exit == 0 else "60")
    if health_exit == 0:
        endpoint, origin, ca_bundle, port, project = observation.read_text().splitlines()
        assert endpoint == f"https://creative-agent.localhost:{port}/api/creative-agent/mcp"
        assert origin == "https://creative.adcontextprotocol.org"
        assert ca_bundle == str(tmp_path / "workdir/.test-tls/combined-ca.pem")
        assert project.startswith("adcp-test-")


@_RUNS_THE_BASH_RUNNER
def test_creative_agent_env_preserves_literal_endpoint_and_checkout_path(tmp_path):
    workdir = tmp_path / 'checkout "$(touch injected)"'
    workdir.mkdir()
    _provision_runner_dependencies(workdir)
    endpoint = 'https://creative-agent.localhost:55343/mcp?literal=$(touch injected)&quote="'
    proc = run_bash_with_stubs(
        [
            "-c",
            'eval "$(./scripts/creative-agent-stack.sh env "$1")"; '
            'printf "%s\\n" "$CREATIVE_AGENT_URL" "$CREATIVE_AGENT_ORIGIN" "$SSL_CERT_FILE"',
            "env-check",
            endpoint,
        ],
        stub_dir=tmp_path / "stub_bin",
        stubs={},
        cwd=workdir,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == [
        endpoint,
        "https://creative.adcontextprotocol.org",
        str(workdir / ".test-tls/combined-ca.pem"),
    ]
    assert not (workdir / "injected").exists()


def test_project_creative_agent_hostname_completes_a_verified_tls_handshake():
    generator = load_gen_test_tls()
    generator.ensure_test_tls()
    client = ssl.create_default_context(cafile=str(generator.CA_CERT))
    with run_local_origin(ssl_context=server_ssl_context(generator)) as origin:
        with socket.create_connection(("127.0.0.1", origin.port), timeout=3) as raw:
            with client.wrap_socket(raw, server_hostname="creative-agent.localhost") as verified:
                assert verified.version() is not None


def _tox_invocation_tokens(docker_log: Path) -> list[str]:
    """Extracts the argv tokens run_all_tests.sh hands to `tox` inside the
    tests container, from the recorded `docker compose ... run ... tox ...`
    call (the only stubbed `docker` invocation that names `tox`).
    """
    calls = [json.loads(line) for line in Path(f"{docker_log}.argv.jsonl").read_text().splitlines()]
    tox_calls = [tokens for tokens in calls if "tox" in tokens]
    assert len(tox_calls) == 1, f"expected exactly one docker invocation naming tox, got: {tox_calls!r}"
    tokens = tox_calls[0]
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


@_RUNS_THE_BASH_RUNNER
@pytest.mark.parametrize("separator", [(), ("--",)])
def test_selected_run_preserves_pytest_arguments(tmp_path, separator):
    selection = "e2e_admin and (test_admin_accounts or test_admin_workflow_step_review)"
    pytest_args = ("-k", selection, "--override-ini", "filterwarnings=error:literal $value [*]")
    proc, docker_log = _run_with_stubbed_docker(tmp_path, args=("bdd_e2e", *separator, *pytest_args))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert _tox_invocation_tokens(docker_log) == ["-p", "-e", "bdd_e2e", "--", *pytest_args]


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
