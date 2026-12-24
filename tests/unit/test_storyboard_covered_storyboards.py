"""``storyboard_coverage_map.covered_storyboards`` reads every storyboard citation a scenario carries.

A scenario claims a storyboard through a ``@storyboard-v3.1`` tag, or through any ``@source``
line naming one of its phases or steps: ``phase=``/``step=`` keys or a
``pointer=phases/<phase>[/steps/<step>]`` JSON pointer, with or without a trailing note. A
line citing a schema, or a storyboard file with no phase or step, is not a claim.
"""

from __future__ import annotations

from pathlib import Path

from scripts.audit import storyboard_coverage_map, storyboard_spec

SRC = "# @source repo=adcp ref=v3.2.7 path="

FEATURE = f"""Feature: citations

  @T-multi @sync
  Scenario: one scenario citing two storyboards by phase and step
    Given something
    {SRC}static/schemas/source/core/x.json
    {SRC}static/compliance/source/universal/billing-gate-dispatch.yaml phase=gate step=reject
    {SRC}dist/compliance/3.2.7/universal/notification-config-lifecycle.yaml phase=register

  @T-pointer @sync
  Scenario: a pointer citation with a trailing note
    Given something
    {SRC}static/compliance/source/universal/billing-gate-dispatch.yaml pointer=phases/recover (recover leg)

  @T-pointer-step @sync
  Scenario: a pointer to a step
    Given something
    {SRC}dist/compliance/3.2.7/universal/notification-config-event-scope.yaml pointer=phases/p/steps/s

  @T-file-only @sync
  Scenario: a citation naming no phase or step is not a claim
    Given something
    {SRC}static/compliance/source/universal/security.yaml
    {SRC}static/schemas/source/enums/error-code.json pointer=/enumDescriptions/AUTH_INVALID

  @sync
  Scenario: an unidentified scenario cannot be joined and claims nothing
    Given something
    {SRC}static/compliance/source/universal/schema-validation.yaml phase=p
"""


def test_every_phase_or_step_citation_is_a_claim(tmp_path: Path) -> None:
    features = tmp_path / "tests" / "bdd" / "features"
    features.mkdir(parents=True)
    (features / "citations.feature").write_text(FEATURE, encoding="utf-8")

    assert storyboard_coverage_map.covered_storyboards(tmp_path) == {
        "billing-gate-dispatch": ["T-multi", "T-pointer"],
        "notification-config-lifecycle": ["T-multi"],
        "notification-config-event-scope": ["T-pointer-step"],
    }


def test_the_citation_reader_takes_phase_and_step_from_keys_or_pointer() -> None:
    block = (
        f"{SRC}universal/a.yaml phase=p step=s\n"
        f"{SRC}universal/b.yaml pointer=/phases/q/steps/t (note)\n"
        f"{SRC}universal/c.yaml pointer=phases/r\n"
        f"{SRC}universal/f.yaml pointer=/phases/0/steps/0/validations\n"
        f"{SRC}universal/g.yaml pointer=/phases/0/steps\n"
        f"{SRC}universal/d.yaml\n"
        f"{SRC}static/schemas/source/e.json phase=p\n"
    )
    assert storyboard_spec.storyboard_citations(block) == [
        storyboard_spec.StoryboardCitation(path="universal/a.yaml", phase="p", step="s"),
        storyboard_spec.StoryboardCitation(path="universal/b.yaml", phase="q", step="t"),
        storyboard_spec.StoryboardCitation(path="universal/c.yaml", phase="r", step=None),
        storyboard_spec.StoryboardCitation(path="universal/f.yaml", phase="0", step="0"),
        storyboard_spec.StoryboardCitation(path="universal/g.yaml", phase="0", step=None),
    ]
