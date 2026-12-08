"""Shared harness for the real host and in-network shell runners.

Only external commands are replaced; reporting and identity code runs unchanged.
"""

import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from tests.helpers.bash_stubs import run_bash_with_stubs
from tests.unit._run_all_tests_helpers import REPO_ROOT, RUNNER

_OBSERVE_ROSTER = r"""
if [ -n "${RUNNER_TEST_ROSTER_OBSERVATION:-}" ]; then
  find test-results -name .suites -type f -exec cat {} \; > "$RUNNER_TEST_ROSTER_OBSERVATION"
fi
"""

_UV_STUB = (
    """#!/usr/bin/env bash
[ "$1" = run ] || { echo "unexpected uv command: $*" >&2; exit 97; }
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
"""
    + _OBSERVE_ROSTER
    + """
    if [ -n "${RUNNER_TEST_META_OBSERVATION:-}" ]; then
      find test-results -mindepth 2 -name meta.json -type f -print > "$RUNNER_TEST_META_OBSERVATION"
    fi
    for arg in "$@"; do
      case "$arg" in --json-report-file=*) report="${arg#*=}" ;; esac
    done
    [ -n "${report:-}" ] || { echo "pytest report path missing" >&2; exit 97; }
    [ "${RUNNER_TEST_DEAD_SUITE:-}" = targeted ] && exit 0
    printf '%s' '{"summary":{"collected":1,"total":1,"passed":1},"exitcode":0}' > "$report"
    ;;
  *) echo "unexpected uv command: $*" >&2; exit 97 ;;
esac
"""
)


_TOX_STUB = (
    """#!/usr/bin/env bash
"""
    + _OBSERVE_ROSTER
    + r"""
case "$*" in
  "-e coverage") exit 0 ;;
  "-p -o --skip-env ^collection$")
    _suites="$(sed -n 's/^_REPORT_SUITES="\(.*\)"/\1/p' run_all_tests_host.sh)"
    ;;
  "-e unit,integration -p") _suites="${2//,/ }" ;;
  *) echo "unexpected tox command: $*" >&2; exit 97 ;;
esac
mkdir -p .tox
for suite in $_suites; do
  [ "${RUNNER_TEST_DEAD_SUITE:-}" = "$suite" ] && continue
  printf '%s' "$HOST_STUB_REPORT" > ".tox/$suite.json"
done
"""
)


_DOCKER_STUB = """#!/usr/bin/env bash
# Records external Docker invocations and accepts only known runner operations.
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
if [ "$1" = image ] && [ "$2" = inspect ] && [[ "$*" == *'{{.Id}}'* ]]; then
    printf 'sha256:%064d\\n' 1
fi
if [ "$1" = port ]; then
    printf '127.0.0.1:49153\\n'
    exit 0
fi
if [ "$1" = container ] || { [ "$1" = network ] && [[ "$*" == *creative.owner* ]]; }; then
    case "$*" in
        *creative.owner*) printf '%064d %s\\n' 1 "$PWD" ;;
        *'{{.Image}}'*) printf 'sha256:%064d\\n' 1 ;;
        *'{{.State.Health.Status}}'*) printf 'healthy\\n' ;;
        *) echo "unexpected container metadata query: $*" >&2; exit 97 ;;
    esac
    exit 0
fi
case "$1" in
  info|ps|rm|tag|exec|logs|build|pull|push|run|manifest|start) ;;
  image|network|volume)
    case "$2" in inspect|build|tag|ls|rm|create) ;; *) echo "unexpected docker command: $*" >&2; exit 97 ;; esac ;;
  compose|-f)
    _compose_args=("$@")
    [ "$1" = compose ] && shift
    while [ "$#" -gt 0 ]; do
      case "$1" in
        -f|-p|--profile) shift 2 ;;
        *) break ;;
      esac
    done
    case "${1:-}" in build|run|up|down|logs|exec|port|ps) ;; *) echo "unexpected compose command: $*" >&2; exit 97 ;; esac
    if [ "${1:-}" = down ] && [ -n "${DOCKER_STUB_DOWN_EXIT:-}" ]; then
      echo "injected Docker teardown failure" >&2
      exit "$DOCKER_STUB_DOWN_EXIT"
    fi
    set -- "${_compose_args[@]}"
    ;;
  *) echo "unexpected docker command: $*" >&2; exit 97 ;;
esac
case "$*" in
  *"python -m scripts.audit.run_identity --adcp") exec "$RUNNER_TEST_PYTHON" -m scripts.audit.run_identity --adcp ;;
  *build*) printf "Building external image\\n"; exit "${DOCKER_STUB_BUILD_EXIT:-0}" ;;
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
    exit "${DOCKER_STUB_TOX_EXIT:-0}"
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
    "scripts/runner-reporting.sh",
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
    tmp_path: Path,
    *,
    args: tuple[str, ...] = (),
    runner: str = "run_all_tests.sh",
    initial_stack_project: str | None = None,
    **extra_env: str,
) -> tuple[subprocess.CompletedProcess, Path]:
    """Runs the real run_all_tests.sh default invocation with `docker` stubbed.

    Returns the completed process and the path to the log of every command the
    script attempted to hand to `docker`.
    """
    workdir = tmp_path / "workdir"
    workdir.mkdir(parents=True)
    _provision_runner_dependencies(workdir)
    if initial_stack_project is not None:
        (workdir / ".test-stack.env").write_text(
            f'export COMPOSE_PROJECT_NAME="{initial_stack_project}"\n' if initial_stack_project else ""
        )

    docker_log = tmp_path / "docker_calls.log"
    docker_log.touch()

    proc = run_bash_with_stubs(
        [runner, *args],
        stub_dir=tmp_path / "stub_bin",
        stubs={
            "docker": _DOCKER_STUB,
            "docker-compose": _DOCKER_STUB,
            "curl": '#!/usr/bin/env bash\ncase "$*" in */health*) exit 0 ;; *) echo "unexpected curl command: $*" >&2; exit 97 ;; esac\n',
            "uv": _UV_STUB,
            "tox": _TOX_STUB,
            "uvx": '#!/usr/bin/env bash\n[ "$1" = uv-secure ] || { echo "unexpected uvx command: $*" >&2; exit 97; }\nprintf "audit stdout\\n"\nprintf "audit stderr\\n" >&2\nexit "${AUDIT_STUB_EXIT:-0}"\n',
        },
        env={
            "DOCKER_STUB_LOG": str(docker_log),
            "RUNNER_TEST_PYTHON": sys.executable,
            "HOST_STUB_REPORT": '{"summary":{"collected":1,"total":1,"passed":1},"exitcode":0}',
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
