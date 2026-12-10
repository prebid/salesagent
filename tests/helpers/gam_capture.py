"""Test-owned native HTTP-body observation, independent of replay/parity policy.

Only Zeep's transport POST records qualify. Its create_message/egress records do
not. Raw log arguments and SOAP/HTTP headers never enter the journal or console.
"""

from __future__ import annotations

import atexit
import copy
import hashlib
import json
import logging
import os
import sys
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import Event, Thread, get_ident
from time import monotonic, sleep, time_ns
from urllib.parse import urlsplit
from uuid import uuid4

from lxml import etree

from tests.helpers.gam_wsdl import SOAP_NS, _service_schema, selected_version, validate_response_body

_POST = "HTTP Post to %s:\n%s"
_REPLY = "HTTP Response from %s (status: %d):\n%s"
_HTTP = '%s://%s:%s "%s %s %s" %s %s'
_LOGGERS = ("googleads.soap", "zeep.transports", "urllib3.connectionpool")


_FIXTURE_READING: ContextVar[bool] = ContextVar("gam_fixture_reading", default=False)


@contextmanager
def fixture_read() -> Iterator[None]:
    """The configured network's own observation is distinct from a seller-issued read."""
    token = _FIXTURE_READING.set(True)
    try:
        yield
    finally:
        _FIXTURE_READING.reset(token)


@dataclass
class _Pending:
    sequence: int
    scope: str
    service: str
    operation: str
    address: str
    statuses: list[int] = field(default_factory=list)


class CaptureError(AssertionError):
    """An incomplete/ambiguous observation cannot be used as a send witness."""


@dataclass(frozen=True)
class CapturedOperation:
    """Sequence is intent order; positions are zero-based sealed-journal ordinals.

    Cross-thread mutation order requires nonoverlapping request/response intervals.
    """

    sequence: int
    service: str
    operation: str
    request_body: str
    response_body: str
    fault: bool
    process: int
    thread: int
    writer: str
    boot: str
    scope: str
    identity: Mapping[str, object]
    writer_id: str
    http_status: int
    generation: str
    request_position: int
    response_position: int
    request_epoch_ns: int | None = None
    response_epoch_ns: int | None = None


def _writer_role(argv0: str) -> str:
    return "application" if Path(argv0).name == "run_server.py" else "support"


def _participant(directory: Path, *, writer_id: str, argv0: str, writer: str) -> tuple[Path, dict[str, object]]:
    """One intended boot per fresh report directory; never guess the newest.

    A restart invalidates captures rather than letting a healthy boot conceal a
    silent/broken predecessor, including one with no scope rows at all.
    """
    participants: list[tuple[Path, dict[str, object]]] = []
    for path in directory.glob("*.jsonl"):
        try:
            with path.open() as stream:
                installed = _object(json.loads(stream.readline()))
        except (OSError, ValueError) as exc:
            raise CaptureError("cannot establish capture participant") from exc
        if installed.get("event") != "installed" or installed.get("boot") != path.stem:
            raise CaptureError("writer journal lacks its installation receipt")
        if (installed.get("writer"), installed.get("writer_id"), installed.get("argv0")) == (writer, writer_id, argv0):
            participants.append((path, installed))
    if len(participants) != 1:
        raise CaptureError("capture has no completed unique intended writer boot")
    return participants[0]


def _atomic_json(path: Path, data: Mapping[str, object], *, exclusive: bool = False) -> None:
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
            temporary.chmod(0o644)  # The rootless app writer reads fixture controls.
            if exclusive:
                os.link(temporary, path)
            else:
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _active_control(directory: Path, writer_id: str) -> Path:
    return directory / f"active-{hashlib.sha256(_text(writer_id).encode()).hexdigest()}.json"


@contextmanager
def capture_scope(
    report_dir: Path, scope: str, *, writer_id: str, argv0: str = "scripts/run_server.py", allow_empty: bool = False
) -> Iterator[None]:
    """Publish a unique window; closing requests a positive writer acknowledgement.

    This is an observation boundary, not a background-work quiescence guarantee.
    A missing acknowledgement is retained for read_capture to refuse, without
    changing the observed SDK call's own result.
    """
    directory = report_dir / "gam-capture"
    directory.mkdir(parents=True, exist_ok=True)
    closed = directory / "closed"
    closed.mkdir(exist_ok=True)
    seals = directory / "seals"
    seals.mkdir(exist_ok=True)
    seals.chmod(0o2777)  # Fixture and rootless application acknowledge through this directory.
    active = _active_control(directory, writer_id)
    # The application is already running before buyer actions. Support probes
    # deliberately start after their control and never confer app eligibility.
    boot: object = None
    if _writer_role(argv0) == "application":
        _, installed = _participant(directory, writer_id=writer_id, argv0=argv0, writer="application")
        boot = installed["boot"]
    data: dict[str, object] = {
        "scope": _text(scope),
        "argv0": _text(argv0),
        "writer_id": _text(writer_id),
        "generation": uuid4().hex,
        "state": "open",
        "boot": boot,
        "allow_empty": allow_empty,
    }
    if any(
        row.get("scope") == scope and row.get("writer_id") == writer_id
        for path in closed.glob("*.json")
        for row in [_object(json.loads(path.read_text()))]
    ):
        raise CaptureError("capture scope was already used; choose a unique scope")
    try:
        _atomic_json(active, data, exclusive=True)
    except FileExistsError as exc:
        raise CaptureError("another capture scope is active") from exc
    try:
        if allow_empty and boot is not None:
            opened = seals / f"open-{data['generation']}-{boot}.json"
            deadline = monotonic() + 3
            while not opened.is_file() and monotonic() < deadline:
                sleep(0.05)
            if not opened.is_file():
                raise CaptureError("intended application did not acknowledge opening its window")
        yield
    finally:
        if not active.exists() or json.loads(active.read_text()) != data:
            raise CaptureError("capture control ownership changed")
        closing = {**data, "state": "closing"}
        _atomic_json(active, closing)
        _atomic_json(closed / f"{data['generation']}.json", closing, exclusive=True)
        deadline = monotonic() + 3
        while monotonic() < deadline and not list(seals.glob(f"{data['generation']}-*.json")):
            sleep(0.05)
        if not active.exists() or json.loads(active.read_text()) != closing:
            raise CaptureError("capture control ownership changed")
        active.unlink()


_CHILD_OBSERVED: ContextVar[Callable[[list[CapturedOperation]], None] | None] = ContextVar(
    "gam_child_observed", default=None
)


@contextmanager
def observe_sdk(
    report_dir: Path,
    scope: str,
    *,
    writer_id: str,
    allow_empty: bool = False,
    child_observed: Callable[[list[CapturedOperation]], None] | None = None,
) -> Iterator[None]:
    """Bind the SDK loggers to the innermost action. Each HTTP POST has one observer."""
    if _writer_role(sys.argv[0]) != "support":
        raise CaptureError("readback observation requires a support process")
    parent = _CHILD_OBSERVED.get()
    token = _CHILD_OBSERVED.set(child_observed if child_observed is not None else parent)
    try:
        with capture_scope(report_dir, scope, writer_id=writer_id, argv0=sys.argv[0], allow_empty=allow_empty):
            handler = _Capture(report_dir, writer_id=writer_id)
            loggers = [logging.getLogger(name) for name in _LOGGERS]
            previous = [(logger, logger.handlers, logger.level, logger.propagate) for logger in loggers]
            try:
                _install_handler(handler)
                yield
            finally:
                try:
                    handler.finish()
                finally:
                    for logger, handlers, level, propagate in previous:
                        logger.handlers = handlers
                        logger.propagate = propagate
                        logger.setLevel(level)
                    handler.close()
    finally:
        _CHILD_OBSERVED.reset(token)
        if parent is not None:
            parent(read_capture(report_dir, scope, writer_id=writer_id, writer="support"))


def _object(value: object) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise ValueError("expected object")
    return value


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("expected text")
    return value


def _body(value: object) -> etree._Element:
    if not isinstance(value, (str, bytes)):
        raise ValueError("expected XML")
    source = value.encode() if isinstance(value, str) else value
    envelope = etree.fromstring(source, etree.XMLParser(resolve_entities=False, no_network=True))
    if envelope.tag != f"{{{SOAP_NS}}}Envelope" or envelope.getroottree().docinfo.doctype:
        raise ValueError("expected SOAP envelope")
    bodies = envelope.findall(f"{{{SOAP_NS}}}Body")
    if len(bodies) != 1 or len(bodies[0]) != 1:
        raise ValueError("expected one SOAP body operation")
    return bodies[0]


class _Capture(logging.Handler):
    def __init__(self, report_dir: Path, *, writer_id: str | None = None) -> None:
        super().__init__()
        self.directory = report_dir / "gam-capture"
        self.boot = uuid4().hex
        self.path = self.directory / f"{self.boot}.jsonl"
        self.role = _writer_role(sys.argv[0])
        self.writer_id = os.environ.get("GAM_CAPTURE_WRITER_ID", "unassigned") if writer_id is None else writer_id
        self.active: str | None = None
        self.sequence = 0
        self.generation: str | None = None
        self.completed = 0
        self.empty_attested = False
        self.sealed: set[str] = set()
        self.stop = Event()
        self.watcher: Thread | None = None
        self.pending: dict[int, _Pending] = {}
        self.broken = False
        identity: object = {"source": "unknown"}
        try:
            if (report_dir / "meta.json").exists():
                identity = json.loads((report_dir / "meta.json").read_text())
            self.directory.mkdir(parents=True, exist_ok=True)
            self._write(
                {
                    "event": "installed",
                    "writer": self.role,
                    "argv0": sys.argv[0],
                    "identity": identity,
                    "sdk": {name: version(name) for name in ("googleads", "zeep", "requests", "urllib3")},
                }
            )
        except Exception:
            self._fail("bootstrap_io")

    def _write(self, event: dict[str, object]) -> None:
        # A distinct boot UUID prevents PID collisions between server containers.
        event = {
            "boot": self.boot,
            "process": os.getpid(),
            "thread": get_ident(),
            "writer_id": self.writer_id,
            "generation": self.generation,
            **event,
        }
        try:
            with self.path.open("a") as stream:
                stream.write(json.dumps(event) + "\n")
        except Exception:
            self.broken = True
            # logging.handleError(record) prints raw args: never use it here.
            try:
                if sys.__stderr__ is not None:
                    sys.__stderr__.write("GAM_CAPTURE_FAILED: journal_io\n")
            except Exception:
                pass  # The reader still refuses a missing/incomplete journal.

    def _fail(self, reason: str) -> None:
        self.broken = True
        self._write({"event": "failure", "scope": self.active, "reason": reason})

    def _seal(self) -> None:
        if (
            self.generation is None
            or self.generation in self.sealed
            or self.broken
            or self.pending
            or (not self.completed and not self.empty_attested)
        ):
            return
        # Bounded test journals: hashing the prefix is O(bytes so far) per scope.
        # Segment journals if captures grow beyond this test-only ceiling.
        prefix = self.path.read_bytes()
        _atomic_json(
            self.directory / "seals" / f"{self.generation}-{self.boot}.json",
            {
                "generation": self.generation,
                "scope": self.active,
                "writer_id": self.writer_id,
                "boot": self.boot,
                "process": os.getpid(),
                "completed": self.completed,
                "prefix_size": len(prefix),
                "prefix_sha256": hashlib.sha256(prefix).hexdigest(),
            },
            exclusive=True,
        )
        self.sealed.add(self.generation)

    def _watch(self) -> None:
        # The real app may be idle when the test closes its window; no endpoint
        # or extra vendor call is needed to acknowledge the test-owned control.
        while not self.stop.wait(0.05):
            self.acquire()
            try:
                self._refresh()
            except Exception:
                self._fail("scope_control_failure")
            finally:
                self.release()

    def _refresh(self) -> None:
        control = _active_control(self.directory, self.writer_id)
        data: dict[str, object] = {}
        try:
            contents = control.read_text()
        except FileNotFoundError:
            contents = None  # The fixture normally removes the acknowledged control.
        if contents is not None:
            candidate = _object(json.loads(contents))
            if (
                candidate.get("argv0") == sys.argv[0]
                and candidate.get("writer_id") == self.writer_id
                and (self.role == "support" or candidate.get("boot") == self.boot)
            ):
                data = candidate
        generation = _text(data.get("generation")) if data else None
        if generation != self.generation:
            if self.generation is not None and self.generation not in self.sealed:
                self._fail("scope_changed_without_completion")
            self.generation = generation
            self.active = _text(data.get("scope")) if data else None
            self.completed = 0
            self.empty_attested = data.get("allow_empty") is True and data.get("state") == "open"
            if self.empty_attested:
                self._write({"event": "opened", "scope": self.active})
                if self.role == "application":
                    _atomic_json(
                        self.directory / "seals" / f"open-{generation}-{self.boot}.json",
                        {"generation": generation, "boot": self.boot},
                        exclusive=True,
                    )
        if data.get("state") == "closing":
            if self.pending:
                self._fail("scope_closed_with_pending_request")
            self._seal()
        elif data and data.get("state") != "open":
            raise ValueError("unexpected scope state")
        enabled = bool(data) and data.get("state") == "open"
        for name in ("zeep.transports", "urllib3.connectionpool"):
            logger = logging.getLogger(name)
            if self in logger.handlers:
                logger.setLevel(logging.DEBUG if enabled else logging.INFO)
        if (data or self.role == "application") and self.watcher is None:
            self.watcher = Thread(target=self._watch, daemon=True, name="gam-capture-close")
            self.watcher.start()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.name == "googleads.soap":
                if record.levelno == logging.INFO:
                    self._refresh()
                if record.levelno >= logging.INFO:
                    safe = copy.copy(record)
                    if record.levelno >= logging.WARNING:
                        # SDK ingress merges SOAP Header children into warn_data.
                        # Retain the native warning, never those header-derived args.
                        safe.msg = "Error summary: GAM SOAP fault observed (header fields omitted)"
                        safe.args = ()
                        safe.exc_info = None
                        safe.exc_text = None
                    logging.getLogger().handle(safe)
                return
            if record.levelno >= logging.INFO:
                logging.getLogger().handle(record)
                return
            if not self.active or self.broken or (self.writer_id == "seller" and _FIXTURE_READING.get()):
                return
            args = record.args
            if not isinstance(args, tuple):
                raise ValueError("expected native log tuple")
            if record.name == "zeep.transports" and record.msg == _POST:
                self._request(args)
            elif record.name == "zeep.transports" and record.msg == _REPLY:
                self._response(args)
            elif record.name == "urllib3.connectionpool" and record.msg == _HTTP:
                self._http(args)
        except Exception:
            # Deliberately omit the exception and record: either may hold secrets.
            self._fail("invalid_capture_record")

    def _request(self, args: tuple[object, ...]) -> None:
        if get_ident() in self.pending or len(args) != 2:
            raise ValueError("overlapping or malformed request")
        address = _text(args[0])
        parts = urlsplit(address)
        path = parts.path.strip("/").split("/")
        if len(path) != 5 or path[:3] != ["apis", "ads", "publisher"] or path[3] != selected_version():
            raise ValueError("unexpected SDK endpoint")
        service = path[4]
        body = _body(args[1])
        operation = etree.QName(body[0]).localname
        _, schema = _service_schema(service, selected_version())
        schema.assertValid(body[0])
        self.sequence += 1
        pending = _Pending(self.sequence, _text(self.active), service, operation, address)
        self.pending[get_ident()] = pending
        self._write(
            {
                "event": "request",
                "epoch_ns": time_ns(),
                "scope": pending.scope,
                "sequence": pending.sequence,
                "service": service,
                "operation": operation,
                "api": selected_version(),
                "body": etree.tostring(body).decode(),
            }
        )

    def _http(self, args: tuple[object, ...]) -> None:
        pending = self.pending.get(get_ident())
        if pending is None:
            return  # WSDL GETs and unrelated clients are not operation witnesses.
        if len(args) != 8 or not isinstance(args[6], int):
            raise ValueError("malformed HTTP receipt")
        address = urlsplit(pending.address)
        if (args[0], args[1], args[2], args[3], args[4]) != (
            address.scheme,
            address.hostname,
            address.port or (443 if address.scheme == "https" else 80),
            "POST",
            address.path,
        ):
            raise ValueError("HTTP receipt does not match pending operation")
        pending.statuses.append(args[6])
        self._write(
            {"event": "http", "scope": pending.scope, "sequence": pending.sequence, "status": args[6], "method": "POST"}
        )

    def _response(self, args: tuple[object, ...]) -> None:
        pending = self.pending.get(get_ident())
        if pending is None or len(args) != 3 or args[0] != pending.address or not isinstance(args[1], int):
            raise ValueError("unmatched response")
        body = _body(args[2])
        fault = validate_response_body(pending.service, pending.operation, body)
        if args[1] != 200 and not fault:
            raise ValueError("HTTP error cannot be SOAP success")
        self._write(
            {
                "event": "response",
                "epoch_ns": time_ns(),
                "scope": pending.scope,
                "sequence": pending.sequence,
                "status": args[1],
                "http_attempts": len(pending.statuses),
                "fault": fault,
                "body": etree.tostring(body).decode(),
            }
        )
        del self.pending[get_ident()]
        if pending.statuses != [args[1]]:
            self._fail("http_multiplicity_or_missing_receipt")
        else:
            self.completed += 1

    def finish(self) -> None:
        self.stop.set()
        if self.watcher is not None:
            self.watcher.join(timeout=1)
        self.acquire()
        try:
            if self.pending:
                self._fail("missing_response")
            # A stopped support probe has an observable end. A persistent app
            # must acknowledge the explicit close control, never just exit.
            if self.role == "support":
                self._seal()
            else:
                self._refresh()
        except Exception:
            self._fail("scope_close_failure")
        finally:
            self.release()


def _install_handler(handler: _Capture) -> None:
    for name in _LOGGERS:
        logger = logging.getLogger(name)
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.INFO)
    handler._refresh()


def install_from_environment() -> None:
    """Called only by the test-owned Python startup hook, never production src."""
    report = os.environ.get("SUITE_REPORT_DIR")
    if not report:
        return
    handler = _Capture(Path(report))
    _install_handler(handler)
    atexit.register(handler.finish)


def _epoch_ns(event: Mapping[str, object]) -> int | None:
    if "epoch_ns" not in event:
        return None  # Older journals still support replay that does not need a write clock.
    value = event["epoch_ns"]
    if type(value) is not int or value <= 0:
        raise CaptureError("capture has an invalid native event time")
    return value


def read_capture(
    report_dir: Path, scope: str, *, writer_id: str, writer: str = "application"
) -> list[CapturedOperation]:
    """Read only complete unique pairs; silence, faults in capture or ambiguity fail."""
    directory = report_dir / "gam-capture"
    controls = [
        row
        for path in (directory / "closed").glob("*.json")
        for row in [_object(json.loads(path.read_text()))]
        if row.get("scope") == scope and row.get("writer_id") == writer_id
    ]
    if len(controls) != 1:
        raise CaptureError("capture has no completed unique scope")
    generation = _text(controls[0].get("generation"))
    participant_path, installed = _participant(
        directory, writer_id=writer_id, argv0=_text(controls[0].get("argv0")), writer=writer
    )
    if writer == "application" and controls[0].get("boot") != installed.get("boot"):
        raise CaptureError("application boot differs from its pre-action binding")
    seals = [_object(json.loads(path.read_text())) for path in (directory / "seals").glob(f"{generation}-*.json")]
    if len(seals) != 1:
        raise CaptureError("capture has no completed unique writer seal")
    seal = seals[0]
    if seal.get("generation") != generation or seal.get("scope") != scope or seal.get("writer_id") != writer_id:
        raise CaptureError("capture completion identity differs")
    boot = _text(seal.get("boot"))
    if Path(boot).name != boot:
        raise CaptureError("capture completion has invalid boot")
    size = seal.get("prefix_size")
    if not isinstance(size, int) or size <= 0:
        raise CaptureError("capture completion has invalid prefix size")
    if boot != installed.get("boot"):
        raise CaptureError("capture completion differs from the intended boot")
    with participant_path.open("rb") as stream:
        prefix = stream.read(size)
    if len(prefix) != size or hashlib.sha256(prefix).hexdigest() != seal.get("prefix_sha256"):
        raise CaptureError("capture completion prefix differs")
    operations: list[CapturedOperation] = []
    records = [_object(json.loads(line)) for line in prefix.splitlines()]
    if (
        not records
        or records[0].get("event") != "installed"
        or records[0].get("writer") != writer
        or records[0].get("writer_id") != writer_id
        or records[0].get("boot") != boot
        or records[0].get("process") != seal.get("process")
        or records[0].get("argv0") != controls[0].get("argv0")
    ):
        raise CaptureError("capture has no completed operations for the intended writer")
    relevant = [row for row in records if row.get("scope") == scope and row.get("generation") == generation]
    if not relevant:
        raise CaptureError("capture has no completed operations for the intended scope")
    if any(row.get("event") == "failure" for row in relevant):
        raise CaptureError("capture failed; inspect sanitized journal status")
    requests = [row for row in relevant if row.get("event") == "request"]
    responses = [row for row in relevant if row.get("event") == "response"]
    if len(requests) != len(responses):
        raise CaptureError("capture has missing response")
    if len(responses) != seal.get("completed") or any(
        row.get("boot") != boot or row.get("process") != seal.get("process") or row.get("writer_id") != writer_id
        for row in relevant
    ):
        raise CaptureError("capture completion count or writer differs")
    identity = _object(records[0].get("identity"))
    if writer == "application":
        if not identity.get("commit") or identity.get("tree") not in ("clean", "dirty"):
            raise CaptureError("application capture has no attributable source")
    positions = {id(row): index for index, row in enumerate(records)}
    replies = {(row.get("sequence"), row.get("thread")): row for row in responses}
    request_keys = {(row.get("sequence"), row.get("thread")) for row in requests}
    if len(replies) != len(responses) or len(request_keys) != len(requests) or request_keys != replies.keys():
        raise CaptureError("capture contains duplicate or unmatched records")
    for request in requests:
        response = replies.get((request.get("sequence"), request.get("thread")))
        if response is None or response.get("process") != request.get("process"):
            raise CaptureError("capture pairing is ambiguous")
        witnesses = [
            row
            for row in relevant
            if row.get("event") == "http"
            and row.get("sequence") == request.get("sequence")
            and row.get("thread") == request.get("thread")
            and row.get("process") == request.get("process")
        ]
        if (
            len(witnesses) != 1
            or response.get("http_attempts") != 1
            or response.get("status") != witnesses[0].get("status")
            or witnesses[0].get("method") != "POST"
        ):
            raise CaptureError("capture lacks one unambiguous HTTP receipt")
        if not isinstance(response.get("fault"), bool) or (response.get("status") != 200 and not response["fault"]):
            raise CaptureError("capture has incompatible HTTP/SOAP outcome")
        status = response.get("status")
        if not isinstance(status, int) or not 200 <= status <= 599:
            raise CaptureError("capture has invalid HTTP status")
        sequence, process, thread = (request.get(key) for key in ("sequence", "process", "thread"))
        if not isinstance(sequence, int) or not isinstance(process, int) or not isinstance(thread, int):
            raise CaptureError("capture has malformed identity")
        start, end = _epoch_ns(request), _epoch_ns(response)
        if (start is None) != (end is None) or (start is not None and end is not None and end < start):
            raise CaptureError("capture has an incomplete or reversed native write window")
        operations.append(
            CapturedOperation(
                sequence,
                _text(request.get("service")),
                _text(request.get("operation")),
                _text(request.get("body")),
                _text(response.get("body")),
                response.get("fault") is True,
                process,
                thread,
                writer,
                _text(request.get("boot")),
                scope,
                identity,
                writer_id,
                status,
                generation,
                positions[id(request)],
                positions[id(response)],
                start,
                end,
            )
        )
    if not operations:
        if controls[0].get("allow_empty") is True and [row.get("event") for row in relevant] == ["opened"]:
            return []
        raise CaptureError("capture has no completed operations")
    if len({operation.boot for operation in operations}) != 1:
        raise CaptureError("capture has multiple writer processes")
    return operations
