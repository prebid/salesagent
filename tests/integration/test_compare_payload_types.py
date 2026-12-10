"""The artifact CLI must report a type change as DIRTY, using its real files.

This is an audit-file contract, not buyer behavior; BDD cannot reach the CLI's
filesystem input. Pure nested comparison cases live in the unit suite.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.audit.compare_payloads import PAYLOAD_SUBDIR, main

pytestmark = pytest.mark.integration


def test_artifact_type_change_is_dirty(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    for side, value in (("before", False), ("after", 0)):
        directory = tmp_path / side / PAYLOAD_SUBDIR
        directory.mkdir(parents=True)
        artifact = {"run": {"collected": 1}, "nodes": {"t::example[rest]": [{"enabled": value}]}}
        (directory / "bdd_inprocess.json").write_text(json.dumps(artifact), encoding="utf-8")

    assert main([str(tmp_path / "before"), str(tmp_path / "after")]) == 1
    output = capsys.readouterr().out
    assert "DIRTY" in output
    assert "dispatch[0] enabled: False -> 0" in output
