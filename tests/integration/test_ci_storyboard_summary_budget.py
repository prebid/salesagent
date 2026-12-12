"""Run the Storyboard Conformance report step against stub generators of controlled size.

This process contract has no buyer wire or database. Bash executes the real ``run:`` block
from ``.github/workflows/ci.yml``; only ``uv`` (which runs each report generator) is
replaced, by a stub that prints a report of a chosen size or fails like a crashed generator.
"""

from pathlib import Path
from typing import NamedTuple

import pytest

from scripts.ci.workflow_helpers import load_ci_workflow, workflow_step
from tests.helpers.bash_stubs import run_bash_with_stubs

_JOB = "storyboard-conformance"
_STEP = "Publish storyboard reports to the job summary"
_UPLOAD_STEP = "Upload the storyboard reports"
_GITHUB_SUMMARY_CAP = 1024 * 1024
_STEMS = ("storyboard_coverage_map", "storyboard_roadmap", "storyboard_check_index")

# Called as `uv run python scripts/audit/<stem>.py --repo . --adcp ... --markdown`.
_UV_STUB = """#!/usr/bin/env bash
stem="$(basename "$3" .py)"
if [ -f "$STUB_CFG/$stem.fail" ]; then
  echo "Traceback: $stem exploded" >&2
  exit 1
fi
head -c "$(cat "$STUB_CFG/$stem.size")" /dev/zero | tr '\\0' 'x'
"""


class _Run(NamedTuple):
    summary: str
    reports: Path
    stdout: str


def _artifact_name() -> str:
    return load_ci_workflow()["jobs"][_JOB]["env"]["STORYBOARD_REPORTS"]


def _step_env() -> dict:
    return workflow_step(load_ci_workflow(), _JOB, name=_STEP)["env"]


def _run(tmp_path: Path, sizes: dict[str, int], failing: tuple[str, ...] = ()) -> _Run:
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    for stem, size in sizes.items():
        (cfg / f"{stem}.size").write_text(str(size), encoding="utf-8")
    for stem in failing:
        (cfg / f"{stem}.fail").write_text("", encoding="utf-8")
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    runner_temp = tmp_path / "runner_temp"
    runner_temp.mkdir()
    reports = runner_temp / _artifact_name()
    step = workflow_step(load_ci_workflow(), _JOB, name=_STEP)
    result = run_bash_with_stubs(
        ["--noprofile", "--norc", "-e", "-c", step["run"]],
        stub_dir=tmp_path / "bin",
        stubs={"uv": _UV_STUB},
        env={
            "GITHUB_STEP_SUMMARY": str(summary),
            "RUNNER_TEMP": str(runner_temp),
            "STORYBOARD_REPORTS": _artifact_name(),
            "REPORTS": str(reports),
            "SUMMARY_BUDGET": str(step["env"]["SUMMARY_BUDGET"]),
            "POINTER_RESERVE": str(step["env"]["POINTER_RESERVE"]),
            "ADCP_BUNDLE": str(tmp_path / "bundle"),
            "STUB_CFG": str(cfg),
        },
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    return _Run(summary.read_text(encoding="utf-8"), reports, result.stdout)


def _assert_left_out(run: _Run, artifact_only: tuple[str, ...]) -> None:
    name = _artifact_name()
    for stem in artifact_only:
        assert f"download `{stem}.md` from the `{name}` artifact" in run.summary
    assert run.stdout.count(f"is in the {name} artifact, not the job summary") == len(artifact_only)
    assert run.stdout.count("::notice::") == len(artifact_only)


def test_the_upload_step_reads_the_directory_the_publish_step_writes() -> None:
    upload = workflow_step(load_ci_workflow(), _JOB, name=_UPLOAD_STEP)["with"]

    assert _step_env()["REPORTS"] == "${{ runner.temp }}/${{ env.STORYBOARD_REPORTS }}"
    assert upload["path"].rstrip("/") == "${{ runner.temp }}/${{ env.STORYBOARD_REPORTS }}"
    assert upload["name"] == "${{ env.STORYBOARD_REPORTS }}"


def test_the_budget_is_under_github_s_cap() -> None:
    assert int(_step_env()["SUMMARY_BUDGET"]) <= _GITHUB_SUMMARY_CAP


@pytest.mark.parametrize(
    ("sizes", "in_summary", "artifact_only"),
    [
        # The December 2026 sizes: the check index alone overflows GitHub's cap.
        (
            {"storyboard_coverage_map": 9_281, "storyboard_roadmap": 46_265, "storyboard_check_index": 1_418_436},
            ("storyboard_coverage_map", "storyboard_roadmap"),
            ("storyboard_check_index",),
        ),
        (
            {"storyboard_coverage_map": 9_000, "storyboard_roadmap": 40_000, "storyboard_check_index": 500_000},
            _STEMS,
            (),
        ),
        # Each fits alone, but not all three together: the later one is left out.
        (
            {"storyboard_coverage_map": 10_000, "storyboard_roadmap": 600_000, "storyboard_check_index": 600_000},
            ("storyboard_coverage_map", "storyboard_roadmap"),
            ("storyboard_check_index",),
        ),
    ],
    ids=["check-index-overflows", "all-fit", "cumulative-overflow"],
)
def test_summary_stays_under_the_cap_and_the_artifact_keeps_every_report(
    tmp_path: Path, sizes: dict[str, int], in_summary: tuple[str, ...], artifact_only: tuple[str, ...]
) -> None:
    run = _run(tmp_path, sizes)

    assert len(run.summary.encode()) <= int(_step_env()["SUMMARY_BUDGET"])
    for stem in _STEMS:
        assert (run.reports / f"{stem}.md").stat().st_size == sizes[stem]
    for stem in in_summary:
        assert f"{stem}.md" not in run.summary
    _assert_left_out(run, artifact_only)
    assert run.summary.count("<details>") == len(in_summary)


def test_the_pointer_lines_fit_when_the_first_report_fills_the_budget(tmp_path: Path) -> None:
    """The first report just fits; the other two overflow, so both pointer lines are written."""
    env = _step_env()
    budget = int(env["SUMMARY_BUDGET"])
    first = budget - 200 - int(env["POINTER_RESERVE"])
    sizes = {"storyboard_coverage_map": first, "storyboard_roadmap": 10, "storyboard_check_index": 10}

    run = _run(tmp_path, sizes)

    assert run.summary.count("<details>") == 1
    _assert_left_out(run, ("storyboard_roadmap", "storyboard_check_index"))
    assert len(run.summary.encode()) <= budget


def test_a_failing_generator_leaves_its_stderr_in_the_report_and_the_summary(tmp_path: Path) -> None:
    sizes = dict.fromkeys(_STEMS, 1_000)
    run = _run(tmp_path, sizes, failing=("storyboard_roadmap",))

    report = (run.reports / "storyboard_roadmap.md").read_text(encoding="utf-8")
    assert "generator FAILED" in report
    assert "Traceback: storyboard_roadmap exploded" in report
    assert "Traceback: storyboard_roadmap exploded" in run.summary
    assert run.summary.count("<details>") == 3
    assert not list((run.reports).glob("*.err"))
