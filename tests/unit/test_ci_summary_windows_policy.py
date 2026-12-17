"""Summary accepts a skipped Windows unit run on pull requests, and nowhere else.

Runs the Summary job's own result-check script with the needs results filled
in, so the policy is graded by executing it rather than by string matching.
"""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest

from scripts.ci.workflow_helpers import load_ci_workflow

_NEEDS_RESULT = re.compile(r"\$\{\{ needs\.([a-z0-9-]+)\.result \}\}")


def _summary_script() -> str:
    steps = load_ci_workflow()["jobs"]["summary"]["steps"]
    (step,) = [s for s in steps if s.get("name") == "Validate job results"]
    return step["run"]


def _run_summary(event: str, windows: str) -> int:
    script = _NEEDS_RESULT.sub(
        lambda m: windows if m.group(1) == "unit-tests-windows" else "success",
        _summary_script(),
    )
    bash = shutil.which("bash")
    assert bash, "bash is required to run the Summary script"
    return subprocess.run(
        [bash, "-c", script],
        env={"EVENT_NAME": event, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        check=False,
    ).returncode


@pytest.mark.posix_only("runs the Summary job's bash script")
@pytest.mark.parametrize(
    ("event", "windows", "passes"),
    [
        ("pull_request", "success", True),
        ("pull_request", "skipped", True),
        ("pull_request", "failure", False),
        ("pull_request", "cancelled", False),
        ("push", "success", True),
        ("push", "skipped", False),
        ("push", "failure", False),
        ("push", "cancelled", False),
        ("workflow_dispatch", "success", True),
        ("workflow_dispatch", "skipped", False),
        ("workflow_dispatch", "failure", False),
        ("workflow_dispatch", "cancelled", False),
    ],
)
def test_summary_windows_result_policy(event: str, windows: str, passes: bool) -> None:
    assert (_run_summary(event, windows) == 0) is passes
