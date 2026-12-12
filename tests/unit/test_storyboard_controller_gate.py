"""Which storyboards the roadmap grades us on, and which of those need ``comply_test_controller``.

Two gates the published storyboard board depends on, read from a storyboard's own YAML:

* ``requires:`` is the storyboard-level runtime gate. ``requires: [controller]`` is what
  makes a storyboard need ``comply_test_controller``: a runner that cannot meet it skips
  the whole storyboard as ``requirement_unmet``. ``required_tools`` is an any-of list, so
  the tool appearing there does not make it required (at 3.2.7 ``account_change_feed``
  lists it and is gated on capabilities instead).
* a file with no phases is an index (``universal/governance.yaml`` at 3.2.7), not a
  storyboard the runner executes, so it is off the path.
"""

from __future__ import annotations

import pytest

from scripts.audit import storyboard_coverage_map, storyboard_roadmap, storyboard_spec

BLOCK = "id: x\nrequires:\n  - controller\n\nrequired_tools:\n  - get_products\n"
FLOW = "id: x\nrequires: [multi_agent]\nrequires_capability:\n  path: a.b\n  equals: true\n"
TOOL_ONLY = "id: x\nrequired_tools:\n  - comply_test_controller\n  - get_products\n"


def test_runtime_requires_reads_the_block_and_flow_forms() -> None:
    assert storyboard_spec.runtime_requires(BLOCK) == {"controller"}
    assert storyboard_spec.runtime_requires(FLOW) == {"multi_agent"}
    assert storyboard_spec.runtime_requires(TOOL_ONLY) == set()


def test_a_malformed_requires_gate_is_refused_not_read_as_no_gate() -> None:
    with pytest.raises(storyboard_spec.StoryboardAuditError):
        storyboard_spec.runtime_requires("requires:\n  controller: [\n")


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
