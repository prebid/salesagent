"""Which storyboards the roadmap grades us on, and which need ``comply_test_controller``.

``storyboard_spec.requires_controller`` is the one rule both generators (the roadmap and the
check index) read:

* ``requires:`` is the storyboard-level runtime gate. ``requires: [controller]`` makes every
  step need ``comply_test_controller``: a runner that cannot meet it skips the whole
  storyboard as ``requirement_unmet``.
* otherwise a step needs it when it calls the tool (``task:`` or ``requires_tool:``), and a
  storyboard needs it when any of its steps does. ``required_tools`` is an any-of list, so the
  tool appearing there does not by itself make it required.
* a file with no phases is an index (``universal/governance.yaml`` at 3.2.7), not a
  storyboard the runner executes, so it is off the path."""

from __future__ import annotations

import pytest

from scripts.audit import storyboard_coverage_map, storyboard_roadmap, storyboard_spec

BLOCK = "id: x\nrequires:\n  - controller\n\nrequired_tools:\n  - get_products\n"
FLOW = "id: x\nrequires: [multi_agent]\nrequires_capability:\n  path: a.b\n  equals: true\n"
TOOL_ONLY = "id: x\nrequired_tools:\n  - comply_test_controller\n  - get_products\n"

#: Shaped as ``account_change_feed`` is at 3.2.7: the tool is in ``required_tools``, there is
#: no ``requires:`` gate, and one seeding step calls it among ordinary client steps.
SEEDED = """id: account_change_feed
required_tools:
  - list_account_changes
  - comply_test_controller
phases:
  - id: subscribe
    steps:
      - id: acquire_latest_checkpoint
        task: list_account_changes
        validations:
          - check: response_schema
  - id: external_change
    steps:
      - id: seed_connected_creative
        task: comply_test_controller
      - id: drain_after_checkpoint
        task: list_account_changes
        validations:
          - check: response_schema
"""
GATED_STEPS = BLOCK + "phases:\n  - id: p\n    steps:\n      - id: s\n        task: get_products\n"


def test_runtime_requires_reads_the_block_and_flow_forms() -> None:
    assert storyboard_spec.runtime_requires(BLOCK) == {"controller"}
    assert storyboard_spec.runtime_requires(FLOW) == {"multi_agent"}
    assert storyboard_spec.runtime_requires(TOOL_ONLY) == set()


def test_a_malformed_requires_gate_is_refused_not_read_as_no_gate() -> None:
    with pytest.raises(storyboard_spec.StoryboardAuditError):
        storyboard_spec.runtime_requires("requires:\n  controller: [\n")


def test_a_requires_controller_gate_makes_every_step_need_the_controller() -> None:
    assert storyboard_spec.requires_controller(GATED_STEPS)
    assert storyboard_spec.requires_controller(GATED_STEPS, "s")


def test_a_step_calling_the_tool_needs_the_controller_and_its_siblings_do_not() -> None:
    assert storyboard_spec.requires_controller(SEEDED, "seed_connected_creative")
    assert not storyboard_spec.requires_controller(SEEDED, "acquire_latest_checkpoint")
    assert not storyboard_spec.requires_controller(SEEDED, "drain_after_checkpoint")
    # With no step given, any step calling the tool counts.
    assert storyboard_spec.requires_controller(SEEDED)
    assert storyboard_roadmap.build_row_status_fields(stem="account_change_feed", text=SEEDED) == {
        "requires_controller": True,
        "divergence": "UNTRIAGED",
    }


def test_the_tool_list_alone_does_not_require_the_controller() -> None:
    assert not storyboard_spec.requires_controller(TOOL_ONLY)
    assert not storyboard_spec.requires_controller(FLOW)


def test_the_controller_gate_decides_ungradable_and_the_tool_list_does_not() -> None:
    assert storyboard_roadmap.build_row_status_fields(stem="x", text=BLOCK) == {
        "requires_controller": True,
        "divergence": "UNTRIAGED",
    }
    assert storyboard_roadmap.build_row_status_fields(stem="x", text=TOOL_ONLY) == {
        "requires_controller": False,
        "divergence": None,
    }


@pytest.mark.parametrize("has_phases, expected", [(True, "ON-PATH"), (False, "OFF-PATH")])
def test_a_file_with_no_phases_is_off_the_path(has_phases: bool, expected: str) -> None:
    status, reason = storyboard_coverage_map.classify_gates(
        "universal/governance.yaml",
        has_phases=has_phases,
        required_tools=set(),
        requires_capability=None,
        decl={"specialisms": set(), "protocols": set()},
        tools=set(),
    )
    assert status == expected
    if not has_phases:
        assert "no phases" in reason
