"""Expose the canonical CI static checks through the offloaded quality suite."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.slow
@pytest.mark.timeout(900)
def test_canonical_static_checks(tmp_path: Path) -> None:
    # The recipe's uv commands must not change the active tox/supervisor env.
    env = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(tmp_path / "venv"), "UV_FROZEN": "1"}
    env.pop("VIRTUAL_ENV", None)
    subprocess.run(
        ["make", "quality-ci"],
        cwd=Path(__file__).resolve().parents[2],
        check=True,
        timeout=840,
        env=env,
    )
