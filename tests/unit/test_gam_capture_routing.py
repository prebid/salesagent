"""Configured GAM scenario enrollment and selection of the actual application writer."""

import hashlib
import json
from contextlib import ExitStack
from pathlib import Path

import pytest

from tests.helpers.gam_capture import CaptureError
from tests.helpers.gam_capture_plugin import writer_id_for_server


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        ("adcp-server", "primary"),
        ("adcp-server-storyboard", "storyboard"),
        ("suite-x-server-gw7", "gw7"),
        ("server-gw0", "gw0"),
    ],
)
def test_actual_harness_server_selects_its_explicit_writer(server: str, expected: str) -> None:
    assert writer_id_for_server(server) == expected


@pytest.mark.parametrize("server", [None, "other-server", "server-gw", "suite-server-gw1-other"])
def test_unresolved_harness_server_cannot_default_to_another_writer(server: str | None) -> None:
    with pytest.raises(CaptureError, match="no supported capture writer"):
        writer_id_for_server(server)


def test_vendor_initialization_error_preserves_an_unmatched_setup_receipt(request, tmp_path: Path) -> None:
    from tests.harness.gam import GamSellerMixin
    from tests.helpers.gam_capture_plugin import _enroll, _WriterWindow

    scope = request.node.nodeid
    app = _WriterWindow(tmp_path, scope, "primary", "application")
    unavailable = tmp_path / "missing-network-key"
    with pytest.raises(FileNotFoundError) as failure:
        with _enroll(request, GamSellerMixin(), app):
            unavailable.read_bytes()
    assert failure.value.filename == str(unavailable)

    (receipt,) = [data for name, data in request.node.user_properties if name == "gam_parity"]
    assert receipt == {"stage": "setup", "matched": False, "operations": [], "actions_started": 0}
    directory = tmp_path / "gam-parity" / hashlib.sha256(scope.encode()).hexdigest()
    assert json.loads((directory / "result.json").read_bytes()) == {"scenario": scope, **receipt}


@pytest.mark.parametrize("finalizer_only", [False, True])
def test_failed_capture_is_not_regraded_without_its_writer(request, tmp_path: Path, finalizer_only: bool) -> None:
    from tests.helpers import gam_capture_plugin as plugin

    item = request.node
    graded = []
    item.stash[plugin._SCENARIO] = plugin._ScenarioReplay(tmp_path, graded.append, actions=1)
    writer = plugin._WriterWindow(tmp_path, item.nodeid, "primary", "application")
    item.stash[plugin._STEP] = plugin._StepCapture(ExitStack(), writer)
    with pytest.raises(CaptureError, match="capture has no completed unique scope"):
        if finalizer_only:
            plugin._finish(item)
        else:
            plugin.pytest_bdd_after_scenario(request)
    plugin._finish(item)
    assert graded == []
    (receipt,) = [data for name, data in item.user_properties if name == "gam_parity"]
    assert receipt == {"stage": "capture", "matched": False, "operations": [], "actions_started": 1}
    assert json.loads((tmp_path / "result.json").read_bytes()) == {"scenario": item.nodeid, **receipt}
