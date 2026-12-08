"""Run the Storyboard Conformance report step against stub generators of controlled size.

This process contract has no buyer wire or database. Bash executes the real ``run:`` block
from ``.github/workflows/ci.yml``; only ``uv`` (which runs each report generator) is
replaced, by a stub that prints a report of a chosen size or fails like a crashed generator.
"""

from pathlib import Path

import pytest
import yaml

from tests.helpers.bash_stubs import run_bash_with_stubs

_STEP = "Publish storyboard reports to the job summary"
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


def _step() -> dict:
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/ci.yml"
    steps = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]["storyboard-conformance"]["steps"]
    (step,) = [step for step in steps if step.get("name") == _STEP]
    return step


def _run(tmp_path: Path, sizes: dict[str, int], failing: tuple[str, ...] = ()) -> tuple[str, Path]:
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    for stem, size in sizes.items():
        (cfg / f"{stem}.size").write_text(str(size), encoding="utf-8")
    for stem in failing:
        (cfg / f"{stem}.fail").write_text("", encoding="utf-8")
    summary = tmp_path / "summary.md"
    summary.write_text("", encoding="utf-8")
    reports = tmp_path / "reports"
    step = _step()
    result = run_bash_with_stubs(
        ["--noprofile", "--norc", "-e", "-c", step["run"]],
        stub_dir=tmp_path / "bin",
        stubs={"uv": _UV_STUB},
        env={
            "GITHUB_STEP_SUMMARY": str(summary),
            "REPORTS": str(reports),
            "SUMMARY_BUDGET": str(step["env"]["SUMMARY_BUDGET"]),
            "ADCP_BUNDLE": str(tmp_path / "bundle"),
            "STUB_CFG": str(cfg),
        },
        cwd=tmp_path,
    )
    assert result.returncode == 0, result.stderr
    return summary.read_text(encoding="utf-8"), reports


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
    summary, reports = _run(tmp_path, sizes)

    assert len(summary.encode()) < _GITHUB_SUMMARY_CAP
    for stem in _STEMS:
        assert (reports / f"{stem}.md").stat().st_size == sizes[stem]
    for stem in in_summary:
        assert f"{stem}.md" not in summary
    for stem in artifact_only:
        assert f"download `{stem}.md` from the `storyboard-reports` artifact" in summary
    assert summary.count("<details>") == len(in_summary)


def test_a_failing_generator_leaves_its_stderr_in_the_report_and_the_summary(tmp_path: Path) -> None:
    sizes = dict.fromkeys(_STEMS, 1_000)
    summary, reports = _run(tmp_path, sizes, failing=("storyboard_roadmap",))

    report = (reports / "storyboard_roadmap.md").read_text(encoding="utf-8")
    assert "generator FAILED" in report
    assert "Traceback: storyboard_roadmap exploded" in report
    assert "Traceback: storyboard_roadmap exploded" in summary
    assert summary.count("<details>") == 3
