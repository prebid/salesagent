"""A transport tag disables parametrization, so the When must select that transport (#1798)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from pytest_bdd.feature import get_feature

from tests.helpers.bdd_transport import TRANSPORT_SPECIFIC_TAGS

_FEATURES = Path(__file__).resolve().parents[1] / "bdd" / "features"
# Match dispatch phrases, not mentions of a protocol in request data.
_PIN = re.compile(r"\bvia\s+(a2a|mcp|rest)\b|\b(a2a|mcp|rest)\s+(?:task|request|tool|endpoint)\b", re.I)


def _when_transports(step: str) -> set[str]:
    text = re.sub(r'"[^"]*"', "", step)
    return {(via or noun).lower() for via, noun in _PIN.findall(text)}


def _transport_errors(directory: Path) -> list[str]:
    errors = []
    for path in sorted(directory.glob("*.feature")):
        feature = get_feature(str(directory), path.name)
        for scenario in feature.scenarios.values():
            tags = feature.tags | scenario.tags
            if scenario.rule:
                tags |= scenario.rule.tags
            declared = tags & TRANSPORT_SPECIFIC_TAGS
            if not declared:
                continue
            pinned = {pin for step in scenario.steps if step.type == "when" for pin in _when_transports(step.name)}
            if declared != pinned:
                errors.append(
                    f"{path.name}:{scenario.line_number} {scenario.name}: "
                    f"transport tags {sorted(declared)} but When pins {sorted(pinned)}"
                )

    return errors


@pytest.mark.arch_guard
def test_transport_tags_match_when_steps() -> None:
    """Check even features without a scenarios() binding. A second tag cannot add a run."""
    assert _FEATURES.is_dir()
    errors = _transport_errors(_FEATURES)
    assert not errors, "Match the transport tags to the When or remove both for parametrization:\n" + "\n".join(errors)


@pytest.mark.parametrize(
    ("tags", "step", "valid"),
    [
        ("@rest", "sends a build_creative request via A2A", False),
        ("@rest", "calls the get_signals MCP tool", False),
        ("@mcp", "posts to the REST endpoint", False),
        ("@rest", "sends a tasks_list A2A request", False),
        ("@rest @a2a", "sends an activate_signal A2A task request", False),
        ("@rest", "sends a request", False),
        ("@rest", 'sends a request via REST with message "route via A2A"', True),
        ("@a2a", "sends a request via A2A", True),
        ("@mcp", "calls the get_signals MCP tool", True),
        ("@main-flow", "sends a request", True),
    ],
)
def test_transport_tag_guard(tmp_path: Path, tags: str, step: str, valid: bool) -> None:
    (tmp_path / "example.feature").write_text(
        f"Feature: Example\n  {tags}\n  Scenario: Dispatch\n    When the buyer {step}\n",
        encoding="utf-8",
    )
    errors = _transport_errors(tmp_path)
    if valid:
        assert errors == []
    else:
        assert len(errors) == 1
        assert "example.feature:3 Dispatch" in errors[0]
