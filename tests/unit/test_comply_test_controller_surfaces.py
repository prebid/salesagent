"""comply_test_controller exists on a surface only when BOTH locks are open.

AdCP ``docs/building/by-layer/L3/comply-test-controller.mdx`` (Sandbox gating): without the
controller the tool "MUST be absent from ``tools/list`` (MCP) and from the agent card's
``skills[]`` (A2A); the ``compliance_testing`` block MUST be absent from
``get_adcp_capabilities``; dispatch MUST return the transport's standard unknown-tool error
... indistinguishable from the same-transport response of a seller that does not implement
the tool."

Each case runs in a FRESH interpreter because the registry decides once, at import, and
every transport derives from that one answer -- an in-process toggle would test a state no
deployment can be in. The probe reads every surface the spec names and prints them as JSON.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_TOOL = "comply_test_controller"

_PROBE = r"""
import asyncio, json, sys
if "--strip" in sys.argv:
    # The default image: the package is not on disk, so its import fails.
    sys.modules["src.compliance_testing"] = None
import src.core.main as main
from src.a2a_server.adcp_a2a_server import AdCPRequestHandler, _derived_skills
from src.core.tools.capabilities import _compliance_testing_block
from src.core.tools.registry import TOOLS

def error_of(call):
    try:
        asyncio.run(call)
    except Exception as exc:
        return [type(exc).__module__ + "." + type(exc).__name__, str(exc)]
    return None

handler = AdCPRequestHandler()
block = _compliance_testing_block()
print(json.dumps({
    "registry": "comply_test_controller" in TOOLS,
    "mcp_tools": [t.name for t in asyncio.run(main.mcp.list_tools())],
    "a2a_skills": [s.id for s in _derived_skills()],
    "capabilities_block": None if block is None else list(block.scenarios),
    "mcp_call": error_of(main.mcp.call_tool("comply_test_controller", {})),
    "mcp_call_unknown": error_of(main.mcp.call_tool("no_such_tool", {})),
    "a2a_call": error_of(handler._dispatch_skill("comply_test_controller", {}, {})),
    "a2a_call_unknown": error_of(handler._dispatch_skill("no_such_tool", {}, {})),
}))
"""


def _probe(*, enabled: bool, strip: bool = False, production: bool = False) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in {"ADCP_COMPLY_TEST_CONTROLLER", "ENVIRONMENT", "PRODUCTION"}}
    env.pop("FLY_APP_NAME", None)
    if enabled:
        env["ADCP_COMPLY_TEST_CONTROLLER"] = "true"
    if production:
        env["ENVIRONMENT"] = "production"
    args = [sys.executable, "-c", _PROBE] + (["--strip"] if strip else [])
    return subprocess.run(args, cwd=_REPO, env=env, capture_output=True, text=True, timeout=300)  # noqa: S603


def _surfaces(**kwargs: bool) -> dict:
    result = _probe(**kwargs)
    assert result.returncode == 0, result.stderr[-3000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def _same_error_as_unknown(observed: list[str] | None, unknown: list[str] | None) -> bool:
    """The error for the controller is the error for any unknown name, with the name swapped."""
    assert observed is not None and unknown is not None
    return observed[0] == unknown[0] and observed[1].replace(_TOOL, "no_such_tool") == unknown[1]


@pytest.mark.parametrize(
    "lock",
    [
        pytest.param({"enabled": False}, id="setting-off"),
        pytest.param({"enabled": True, "strip": True}, id="setting-on-but-package-not-in-image"),
    ],
)
def test_controller_is_on_no_surface_unless_both_locks_open(lock: dict) -> None:
    surfaces = _surfaces(**lock)
    assert surfaces["registry"] is False
    assert _TOOL not in surfaces["mcp_tools"]
    assert _TOOL not in surfaces["a2a_skills"]
    assert surfaces["capabilities_block"] is None
    # Dispatch answers exactly as for a name this seller never had.
    assert _same_error_as_unknown(surfaces["mcp_call"], surfaces["mcp_call_unknown"])
    assert _same_error_as_unknown(surfaces["a2a_call"], surfaces["a2a_call_unknown"])


def test_controller_is_on_every_surface_when_both_locks_open() -> None:
    surfaces = _surfaces(enabled=True)
    assert surfaces["registry"] is True
    assert _TOOL in surfaces["mcp_tools"]
    assert _TOOL in surfaces["a2a_skills"]
    assert surfaces["capabilities_block"] == [
        "force_media_buy_purge",
        "seed_product",
        "seed_pricing_option",
        "seed_creative",
        "seed_media_buy",
        "seed_account",
    ]


def test_setting_on_a_production_deployment_refuses_to_start() -> None:
    result = _probe(enabled=True, production=True)
    assert result.returncode != 0
    assert "MUST NOT be exposed on production" in result.stderr
