"""Importability needs fresh processes, with no database or buyer-wire fixture."""

import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "imports",
    [
        "from src.adapters.gam.connection_config import GAMConnectionConfig; "
        "from src.adapters.google_ad_manager import GoogleAdManager",
        "from src.adapters.google_ad_manager import GoogleAdManager; "
        "from src.adapters.gam.connection_config import GAMConnectionConfig",
        "from src.core.helpers import get_adapter; "
        "from src.core.helpers.adapter_helpers import get_adapter as implementation; "
        "assert get_adapter is implementation",
        "from tests.factories.adapter import GAMBuyToPlaceFactory; from src.adapters.sandbox import SandboxAdapter",
        "from src.adapters.sandbox import SandboxAdapter; from tests.factories.adapter import GAMBuyToPlaceFactory",
    ],
    ids=["config-first", "adapter-first", "legacy-factory-export", "factory-before-sandbox", "sandbox-before-factory"],
)
def test_gam_public_imports_work_in_a_cold_process(imports):
    result = subprocess.run(
        [sys.executable, "-B", "-c", imports],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, result.stdout + result.stderr
