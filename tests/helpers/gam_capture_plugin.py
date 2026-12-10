"""Observe the GAM operations sent by the server while a buyer step runs."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, ExitStack, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.helpers.gam_capture import CapturedOperation, CaptureError, capture_scope, observe_sdk, read_capture

if TYPE_CHECKING:
    from pytest_bdd.parser import Step

    from tests.harness.gam import GamSellerMixin


def writer_id_for_server(server_host: str | None) -> str:
    """The identities run_all_tests assigns to the harness's actual server host."""
    if server_host == "adcp-server":
        return "primary"
    if server_host == "adcp-server-storyboard":
        return "storyboard"
    match = re.fullmatch(r"(?:[a-zA-Z0-9_-]+-)?server-(gw[0-9]+)", server_host or "")
    if match:
        return match[1]
    raise CaptureError("harness names no supported capture writer")


@dataclass
class _WriterWindow:
    report: Path
    scope: str
    writer_id: str
    role: str

    def close(self) -> list[CapturedOperation]:
        operations = read_capture(self.report, self.scope, writer_id=self.writer_id, writer=self.role)
        directory = self.report / "gam-capture/summaries"
        directory.mkdir(exist_ok=True)
        name = hashlib.sha256(self.scope.encode()).hexdigest()
        (directory / f"{name}.json").write_text(
            json.dumps(
                {
                    "scope": self.scope,
                    "writer_id": self.writer_id,
                    "operations": [asdict(operation) for operation in operations],
                },
                indent=2,
            )
            + "\n"
        )
        return operations


@dataclass
class _StepCapture:
    stack: ExitStack
    writer: _WriterWindow


@dataclass
class _ScenarioReplay:
    directory: Path
    grade: Callable[[Sequence[Sequence[CapturedOperation]]], None]
    windows: list[list[CapturedOperation]] = field(default_factory=list)
    failed: bool = False
    actions: int = 0

    def record(self, item: pytest.Item, stage: str, matched: bool) -> None:
        operations = [(op.service, op.operation) for window in self.windows for op in window]
        _record_result(item, self.directory, stage, matched, operations, self.actions)


_STEP = pytest.StashKey[_StepCapture]()
_SCENARIO = pytest.StashKey[_ScenarioReplay]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--gam-parity", action="store_true", help="Replay configured GAM scenarios against the stand-in")


def _suite_report(request: pytest.FixtureRequest) -> Path:
    report_file = request.config.getoption("json_report_file")
    if not isinstance(report_file, str) or not report_file:
        raise CaptureError("native capture requires the actual suite JSON report path")
    return Path(report_file).parent


def _application(request: pytest.FixtureRequest, scope: str) -> _WriterWindow:
    from tests.harness.transport import E2EConfig

    config = request.getfixturevalue("ctx").get("e2e_config")
    if not isinstance(config, E2EConfig):
        raise CaptureError("native capture requires the actual e2e harness context")
    return _WriterWindow(_suite_report(request), scope, writer_id_for_server(config.server_host), "application")


def _worker(application: _WriterWindow, replay: _ScenarioReplay, role: str, scope: str) -> _WriterWindow:
    directory = replay.directory / hashlib.sha256(scope.encode()).hexdigest() / role
    directory.mkdir(parents=True)
    (directory / "meta.json").write_bytes((application.report / "meta.json").read_bytes())
    return _WriterWindow(directory, scope, role, "support")


def _record_result(
    item: pytest.Item, directory: Path, stage: str, matched: bool, operations: list[tuple[str, str]], actions: int
) -> None:
    receipt = {"stage": stage, "matched": matched, "operations": operations, "actions_started": actions}
    item.user_properties.append(("gam_parity", receipt))
    (directory / "result.json").write_text(json.dumps({"scenario": item.nodeid, **receipt}) + "\n")


@contextmanager
def _enroll(request: pytest.FixtureRequest, env: GamSellerMixin, app: _WriterWindow) -> Iterator[None]:
    """Record selection before GAM itself resolves the suite's user and network."""
    from tests.helpers.gam_parity import prepare_scenario

    if _SCENARIO in request.node.stash:
        raise CaptureError("scenario realized a second GAM network")
    scope = request.node.nodeid
    directory = app.report / "gam-parity" / hashlib.sha256(scope.encode()).hexdigest()
    directory.mkdir(parents=True, exist_ok=True)
    try:
        yield
        parity = prepare_scenario(env, directory)
    except Exception:
        _record_result(request.node, directory, "setup", False, [], 0)
        raise
    replay = _ScenarioReplay(directory, parity)
    worker = _worker(app, replay, "seller", scope)

    def fixture_window() -> AbstractContextManager[None]:
        child = _worker(app, replay, "fixture", f"{scope}::fixture:{len(replay.windows)}")
        return observe_sdk(child.report, child.scope, writer_id=child.writer_id)

    with ExitStack() as stack:
        # Keep the application attached over Givens and Thens too. Some scenarios
        # issue a buyer request while arranging a later read or in an And step.
        stack.enter_context(capture_scope(app.report, scope, writer_id=app.writer_id, allow_empty=True))
        stack.callback(lambda: replay.windows.append(worker.close()))
        stack.enter_context(
            observe_sdk(
                worker.report, scope, writer_id=worker.writer_id, allow_empty=True, child_observed=replay.windows.append
            )
        )
        env._configured_network().observe_fixture_write = fixture_window
        request.node.stash[_SCENARIO] = replay
        request.node.stash[_STEP] = _StepCapture(stack.pop_all(), app)
    request.addfinalizer(lambda: _finish(request.node))


def pytest_bdd_before_step(request: pytest.FixtureRequest, step: Step) -> None:
    if not request.config.getoption("--gam-parity"):
        if step.type == "when":
            app = _application(request, f"{request.node.nodeid}::when:{step.line_number}")
            with ExitStack() as stack:
                stack.enter_context(capture_scope(app.report, app.scope, writer_id=app.writer_id))
                request.node.stash[_STEP] = _StepCapture(stack.pop_all(), app)
        return
    from tests.harness.gam import GamSellerMixin
    from tests.helpers.bdd_transport import transport_of

    if transport_of(request.node.nodeid) != "e2e_rest":
        return
    replay = request.node.stash.get(_SCENARIO, None)
    if replay is None:
        env = request.getfixturevalue("ctx").get("env")
        if isinstance(env, GamSellerMixin):

            def enroll() -> AbstractContextManager[None]:
                return _enroll(request, env, _application(request, request.node.nodeid))

            if env._gam_network is not None:
                with enroll():
                    pass
            else:
                env.on_configured_gam = enroll
    replay = request.node.stash.get(_SCENARIO, None)
    if replay is not None and step.type == "when":
        replay.actions += 1


def _close(item: pytest.Item) -> None:
    capture = item.stash.get(_STEP, None)
    if capture is None:
        return
    del item.stash[_STEP]
    replay = item.stash.get(_SCENARIO, None)
    try:
        capture.stack.close()
        operations = capture.writer.close()
    except BaseException:
        if replay is not None:
            # The finalizer must never grade the remaining writers as a complete history.
            del item.stash[_SCENARIO]
            replay.record(item, "capture", False)
        raise
    if replay is not None:
        replay.windows.append(operations)


def _finish(item: pytest.Item) -> None:
    _close(item)
    replay = item.stash.get(_SCENARIO, None)
    if replay is None:
        return
    del item.stash[_SCENARIO]
    matched = False
    try:
        replay.grade(replay.windows)
        matched = not replay.failed
    finally:
        # A vendor refusal or a field mismatch remains a failing pytest phase.
        # Keep the actual operation roster even when the comparison raises.
        replay.record(item, "replay", matched)


def pytest_bdd_after_step(request: pytest.FixtureRequest) -> None:
    if _SCENARIO not in request.node.stash:
        _close(request.node)


def pytest_bdd_step_error(request: pytest.FixtureRequest, exception: BaseException) -> None:
    replay = request.node.stash.get(_SCENARIO, None)
    if replay is not None:
        replay.failed = True
        return
    try:
        _close(request.node)
    except BaseException as capture_failure:
        raise BaseExceptionGroup("step and capture failed", [exception, capture_failure]) from None


def pytest_bdd_after_scenario(request: pytest.FixtureRequest) -> None:
    replay = request.node.stash.get(_SCENARIO, None)
    # A failed buyer assertion keeps its call-phase failure. The registered finalizer
    # still grades the captured history independently, before the env archives its objects.
    if replay is not None:
        if sys.exception() is not None:
            replay.failed = True
        _close(request.node)
        if not replay.failed:
            _finish(request.node)
