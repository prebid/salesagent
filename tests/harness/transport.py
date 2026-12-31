"""Transport enum and TransportResult for multi-transport behavioral tests.

Defines the six dispatch transports (A2A, REST, MCP + E2E variants)
and a frozen result container that separates transport-specific envelope from
shared payload.

Usage::

    result = env.call_via(Transport.REST, creatives=[...])
    assert result.is_success
    assert result.payload.creatives[0].action == CreativeAction.created
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from src.core.resolved_identity import TransportProtocol


class WireError(Exception):
    """A transport failure carrying the envelope the buyer received, VERBATIM.

    Deliberately NOT an ``AdCPSalesAgentError`` subclass. The harness used to rebuild the
    matching production exception from wire bytes so a test could write
    ``pytest.raises(AdCPNotFoundError)`` through a transport; that map covered 20 of
    43 classes, was silent about the other 23, and its own docstring conceded the
    reconstruction was lossy. Grading OUR class hierarchy through a lossy copy of
    production's constructor is not the same as grading the buyer's contract.

    This type carries no code-to-class knowledge at all. It exists so a failed wire
    dispatch can still raise -- callers up the stack expect an exception -- while the
    thing being asserted stays the envelope, reachable as ``.envelope`` and published
    by the dispatchers as ``TransportResult.wire_error_envelope``.

    *response* is the raw HTTP response this envelope arrived on, when it arrived on
    one. An envelope is not always the whole refusal: ``WWW-Authenticate: Signature
    error="<code>"`` lives in the HEADERS, so a leg that raised the envelope alone
    left ``assert_signature_challenge`` with nothing to read and it refused to grade
    (correctly -- tests/CLAUDE.md, assert on the wire, never on a reconstruction).
    ``None`` on the in-process legs, which have no response to carry.
    """

    def __init__(self, envelope: dict, response: Any = None) -> None:
        self.envelope = envelope
        self.response = response
        errors = envelope.get("errors")
        first_error = errors[0] if isinstance(errors, list) and errors else None
        code = first_error.get("code") if isinstance(first_error, dict) else None
        super().__init__(f"wire error {code or '(no code)'}")


class WireRefusal(AssertionError):
    """An HTTP refusal that arrived with NO body to read an envelope out of.

    Carries the response, because the evidence of WHICH refusal happened can live
    outside the body: a signature refusal's sole extra signal is
    ``WWW-Authenticate: Signature error="<code>"``. Raising a bare
    ``AssertionError`` here discarded that header, so an unsigned refusal on the
    ``/a2a`` and ``/mcp`` legs could be observed only as "some 4xx" — the exact
    status-shaped vacuity ``assert_signature_challenge`` exists to remove
    (salesagent-n78j0.1.2), and the reason the REST leg already had
    ``_non_json_error_result``.

    A 4XX IS NOT ITSELF A REASON TO RAISE THIS, and used to be: ``_jsonrpc_body``
    raised on ``status_code >= 400`` outright, on the rationale that a signature
    refusal is bodyless. That was true of #1291's ASGI verifier, which sent its own
    401 from above the application. It is false on #1721's design, where the refusal
    is raised inside the resolver and rendered by ``AuthChallengeResponder``, which
    DERIVES the 401 by reading an AdCP code out of a finished JSON body — so the
    body always exists, and discarding it left the ``code``, the ``message`` and
    above all the ``recovery`` of the whole 28-code request-signature family
    ungraded on both JSON-RPC legs (salesagent-hmq0l).
    """

    def __init__(self, message: str, response: Any) -> None:
        super().__init__(message)
        self.response = response


def _wire_envelope(envelope: Any, *, transport_only: bool = False) -> dict | None:
    """Recognize either error layer permitted by AdCP 3.2.7 L3, unchanged.

    Reader recognition accepts an envelope-only peer as well as payload errors;
    *transport_only* restricts it to the ``adcp_error`` transport layer. A layer
    counts only when its error carries a code of 1-64 characters and the error
    is at most 4096 compact UTF-8 bytes. Seller emission assertions separately
    require both mirrored layers; this function fills neither and never
    reconstructs a body from an exception.
    """
    import json

    if not isinstance(envelope, dict):
        return None
    payload_errors = envelope.get("errors")
    errors = [envelope.get("adcp_error")]
    if not transport_only and isinstance(payload_errors, list) and payload_errors:
        errors.append(payload_errors[0])
    for error in errors:
        if isinstance(error, dict):
            code = error.get("code")
            if (
                isinstance(code, str)
                and 0 < len(code) <= 64
                and len(json.dumps(error, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= 4096
            ):
                return envelope
    return None


def _jsonrpc_body(response: Any, *, surface: str) -> dict[str, Any]:
    """One JSON-RPC envelope out of an HTTP response, SSE-framed or not.

    MCP's streamable HTTP answers a POST with ``text/event-stream`` (FastMCP's
    ``http_app`` does not enable JSON responses), so the envelope arrives as an
    SSE ``data:`` line; ``/a2a`` answers with plain JSON. One reader for both,
    because the CALLER only ever wants the envelope and a per-leg copy of this
    framing would be two ways to mis-read the same wire.

    THE STATUS IS NOT CONSULTED. A refused request answers with an envelope like any
    other outcome — that is what ``AuthChallengeResponder`` reads to decide the 401 in
    the first place — so reading the body is what the status says to do, not something
    the status can forbid. Only an EMPTY body is a refusal this function cannot parse,
    and that is the one case it raises on. The same order REST has had all along
    (``unwrap_rest_response`` parses, then classifies) and the one the E2E A2A leg was
    corrected to (``tests/harness/test_client.py`` §
    ``test_http_error_status_still_surfaces_the_wire_error_envelope``): parse first,
    classify second. Classifying first throws away the only evidence of what was
    classified.

    A body that is not JSON at all is still a ``WireRefusal`` — a Starlette 404 page
    or a proxy's error HTML carries no envelope to read, and letting a decode error
    escape would report a real refusal as a harness crash.
    """
    import json as _json

    if not response.content:
        raise WireRefusal(f"{surface} returned HTTP {response.status_code} with no body", response)

    if "text/event-stream" not in response.headers.get("content-type", ""):
        try:
            return response.json()
        except ValueError as exc:
            raise WireRefusal(
                f"{surface} returned HTTP {response.status_code} with a non-JSON body: {response.text[:800]!r}",
                response,
            ) from exc

    for line in response.text.splitlines():
        if not line.startswith("data:"):
            continue
        envelope = _json.loads(line[len("data:") :].strip())
        if isinstance(envelope, dict) and ("result" in envelope or "error" in envelope):
            return envelope
    raise AssertionError(f"{surface} SSE response carried no JSON-RPC envelope: {response.text[:800]!r}")


def is_pinned_error_code(code: str | None) -> bool:
    """Whether ``code`` is a canonical AdCP error code in the pinned enum.

    The guard an outcome-dispatch step needs BEFORE calling
    :meth:`TransportResult.assert_wire_error`: that method hard-fails on a code
    production cannot emit (a scenario-only code like ``DOMAIN_INVALID_FORMAT``),
    so a step whose scenarios can carry one must route those through a
    reconstructed-exception branch instead of the wire assertion.

    EMITTABILITY, not spec membership. The question is CODE_TABLE membership —
    "can production put this code on the wire at all" — not "is this code in the
    pinned spec enum". Those diverged when the code rewriters were deleted: the
    AdCP error vocabulary is OPEN (core/error.json: ``error.code`` is a wire-typed
    string, published codes are documentary, senders MAY emit codes outside the
    set), so a platform code like ``MEDIA_BUY_REJECTED`` now reaches the buyer
    unrewritten and IS assertable on the wire. Keeping the pinned-enum question
    here would silently route every platform-coded wire error to the lossy
    reconstruction branch. Same source as ``assert_wire_error``, so the two never
    disagree on what "emittable" means.
    """
    from src.core.errors.codes import CODE_TABLE

    return code is not None and code in CODE_TABLE


def extract_wire_suggestion(envelope: dict | None) -> str | None:
    """The buyer-facing ``suggestion`` from a two-layer AdCP wire error envelope.

    STRICT error.json conformance: ``suggestion`` is a top-level sibling of
    code/message/field/retry_after/recovery on the error object (in either the
    ``errors[0]`` or the envelope-level ``adcp_error`` layer). A suggestion
    buried in the free-form ``details`` dict is NOT at the protocol position
    and deliberately does not satisfy this lookup — emitters that bury it are
    conformance bugs the harness must surface, not mask (#1417).
    Single source of truth for both ``TransportResult.assert_wire_error`` and
    the BDD ``_wire_suggestion`` step (#1417). Returns ``None`` when
    there is no envelope (IMPL / no-wire).
    """
    if not envelope:
        return None
    errors = envelope.get("errors") or [{}]
    adcp_error = envelope.get("adcp_error") or {}
    return errors[0].get("suggestion") or adcp_error.get("suggestion")


def _wire_envelope_from_exception(exc: Exception) -> dict[str, Any] | None:
    """The REAL wire envelope stashed by the harness, or None. NEVER synthesized.

    When a wire dispatch fails, ``tests.harness._base`` raises ``WireError``
    carrying the envelope the buyer received VERBATIM, reachable as
    ``.envelope`` (A2A's failed-Task artifact DataPart, REST's >=400 body).
    Those real bytes are the only thing this helper will hand out. It used to
    read a ``_wire_error_envelope`` attribute stashed by
    ``_base._envelope_to_adcp_error``; that helper rebuilt a production
    exception class from wire bytes and is deleted, so the attribute has no
    producer left and reading it returns ``None`` on every real A2A and MCP
    error.

    It used to fall back to a synthesizing builder — the same one production calls —
    and return the result under ``wire_error_envelope``, the field named for what
    actually crossed the wire. A scenario asserting on that field then graded the
    harness rebuilding an envelope from the exception it had just caught, which
    passes whether or not production emitted anything at all. Making the synthesized
    field private did not close that channel: the laundered copy arrives under the
    name of the thing it is impersonating. Both the builder and the field are gone.

    ``None`` is the honest answer when nothing crossed the wire. Every ``Transport``
    member dispatches over a real one, so there is no transport left that could offer
    a synthesized envelope under any name. Do not reintroduce the fallback here;
    pinned by ``tests/unit/test_harness_mcp_never_synthesizes.py``.
    """
    real_wire = getattr(exc, "envelope", None)
    return real_wire if isinstance(real_wire, dict) else None


class Transport(StrEnum):
    """Dispatch transports for behavioral tests.

    The three PROTOCOL members take their values from ``TransportProtocol`` in ``src`` rather
    than restating them, so what a transport is spelled as is declared once. A python enum
    with members cannot be subclassed, which is why this is a separate class and not an
    extension: the ``E2E_*`` members are test dispatch PATHS -- the same three protocols over
    a real socket -- not protocols a buyer can speak, so they have no counterpart in ``src``.
    """

    A2A = TransportProtocol.A2A.value  # the A2A handler
    REST = TransportProtocol.REST.value  # FastAPI TestClient → route → invoke_tool() → _impl()
    MCP = TransportProtocol.MCP.value  # Mock Context → MCP wrapper → _impl()
    E2E_REST = "e2e_rest"  # Real HTTP via httpx → nginx → server
    E2E_MCP = "e2e_mcp"  # Real MCP via httpx → nginx → server (placeholder)
    E2E_A2A = "e2e_a2a"  # Real A2A via httpx → nginx → server (placeholder)


# Maps Transport → the TransportProtocol label the boundary records (the identity carries none)
TRANSPORT_PROTOCOL: dict[Transport, str] = {
    Transport.A2A: "a2a",
    Transport.REST: "rest",
    Transport.MCP: "mcp",
    Transport.E2E_REST: "rest",
    Transport.E2E_MCP: "mcp",
    Transport.E2E_A2A: "a2a",
}

# The transports a BDD scenario runs on with no server: the parametrize list in
# tests/bdd/conftest.py, and the projection tests/bdd/scenario_liveness.py grades.
BDD_IN_PROCESS_TRANSPORTS = (Transport.A2A, Transport.MCP, Transport.REST)


# The ONE credential-argument omission sentinel for the whole dispatch core
# (tests/harness/client.py, dispatchers.py, raw_wire.py, _base.py, _mixins.py).
# Distinguishes "the caller did not pass credential=" (fall back to whatever
# default THAT call site uses — env.credential(), self.identity for a direct
# impl call, delegate-by-omission, ...) from an EXPLICIT credential={}
# (deliberately no headers at all). The name is kept from the days the
# argument was an identity: it is the same omission distinction, and the
# structural guard (tests/unit/test_architecture_harness_identity_sentinel.py)
# keys on it. Previously reimplemented as a private object() in seven
# different function bodies — this is the one shared object identity every
# comparison uses; each call site keeps its OWN fallback logic when it detects
# the sentinel, never folded into this constant. Other object()-as-sentinel
# uses in tests/harness/ for unrelated fields (e.g. media_buy_create.py's
# OMIT_IDEMPOTENCY_KEY) are a different sentinel family and are not
# consolidated here.
NO_IDENTITY_OVERRIDE = object()


class MissingToolNameError(NotImplementedError):
    """A legacy ``env.call_via(transport, **kwargs)`` E2E dispatch had no way to
    derive the tool/skill name (no ``tool_name=`` kwarg, no per-env attribute
    to introspect it from).

    The ONE exception type for this failure mode, replacing what used to be a
    per-dispatcher fork (``TypeError`` in one, ``NotImplementedError`` in the
    other). Subclasses ``NotImplementedError`` deliberately: that is the one
    exception ``AdCPTestClient.call()`` re-raises as a hard wiring failure
    instead of downgrading into an error ``TransportResult`` — a missing tool
    name is a harness bug, not a simulated AdCP rejection.
    """


@dataclass(frozen=True)
class E2EConfig:
    """Configuration for E2E transport dispatch.

    Attributes:
        base_url: Docker stack URL (e.g., ``http://localhost:8092``). Stays
            PLAINTEXT — 487 bdd_e2e and 95 e2e tests target it and do not move.
        postgres_url: Docker PostgreSQL URL for factory data writes.
        tls_base_url: The SECOND origin the same stack serves, over real TLS at a
            dotted host (e.g. ``https://proxy.adcp.test:8443``). ``None`` when the
            stack publishes no TLS listener. Additive: only scenarios that need a
            real handshake read it (#1291).
        ca_bundle: ABSOLUTE path to the CA that signed the stack's leaf. Absolute
            because pytest does not always run from the repo root. ``None`` when
            there is no TLS listener to verify.
        server_host: The container that serves ``base_url``'s requests and dials
            outbound, by its network name -- what a test publisher's origin keys the
            files it serves by (tests/harness/publisher_authorization.py). ``None`` when
            the stack does not say.
    """

    base_url: str
    postgres_url: str
    tls_base_url: str | None = None
    ca_bundle: str | None = None
    server_host: str | None = None

    @classmethod
    def from_environment(cls, *, per_worker: bool = False) -> E2EConfig | None:
        """Read one stack configuration, refusing a configured stack that fails health."""
        import os
        import re
        import ssl
        from pathlib import Path

        import httpx

        base_url = os.environ.get("E2E_BASE_URL")
        postgres_url = os.environ.get("E2E_POSTGRES_URL")
        if not base_url:
            return None
        if not postgres_url:
            raise RuntimeError("The configured E2E stack requires E2E_POSTGRES_URL")
        ca_bundle = os.environ.get("E2E_CA_BUNDLE")
        tls_base_url = os.environ.get("E2E_TLS_BASE_URL")
        server_host = os.environ.get("E2E_SERVER_HOST")
        worker = os.environ.get("PYTEST_XDIST_WORKER", "")
        if per_worker and os.environ.get("E2E_PER_WORKER") == "1" and worker.startswith("gw"):
            project = os.environ.get("COMPOSE_PROJECT_NAME", "")
            prefix = f"{project}-" if project else ""
            server_host = f"{prefix}server-{worker}"
            base_url = f"http://{server_host}:8080"
            postgres_url = re.sub(r"/[^/?]+(\?|$)", rf"/adcp_{worker}\1", postgres_url, count=1)
            if tls_base_url:
                tls_base_url = f"https://{prefix}tls-{worker}.adcp.test:8443"
        verify = {}
        if base_url.startswith("https://") and ca_bundle and Path(ca_bundle).is_file():
            verify["verify"] = ssl.create_default_context(cafile=ca_bundle)
        try:
            httpx.get(f"{base_url}/health", timeout=5, **verify).raise_for_status()
        except (httpx.TransportError, ssl.SSLError) as exc:
            raise RuntimeError(
                f"The configured E2E stack is unreachable at {base_url}/health (E2E_CA_BUNDLE={ca_bundle!r})"
            ) from exc
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(f"The configured E2E stack failed health at {base_url}/health") from exc
        return cls(base_url, postgres_url, tls_base_url, ca_bundle, server_host)


# The two values TransportResult.envelope["status"] may take. A DERIVED enum,
# never a synthesized HTTP status_code: fabricating an integer for MCP/A2A would
# turn today's silent no-op into a loud tautology — the harness asserting != 500
# against a number the harness itself invented.
DERIVED_STATUS_ADCP_ERROR = "adcp_error"
DERIVED_STATUS_TRANSPORT_FAULT = "transport_fault"


def derive_error_status(wire_error_envelope: dict[str, Any] | None) -> str:
    """Did the seller answer with a structured AdCP envelope, or fault?

    Reads each transport's OWN authentic evidence, because that is exactly what
    ``wire_error_envelope`` is built from — REST's real HTTP body, A2A's failed
    Task artifact DataPart, MCP's ToolError JSON. Recovering an envelope from any
    of them means the seller produced a structured AdCP rejection; recovering
    none means the request died as a transport fault before any envelope existed.

    This is the signal the storyboard Then actually means by "not a 500 or
    non-AdCP error shape", expressed so it grades on all three transports instead
    of only the one that happens to carry an HTTP status.
    """
    return DERIVED_STATUS_ADCP_ERROR if wire_error_envelope else DERIVED_STATUS_TRANSPORT_FAULT


@dataclass(frozen=True)
class DeliverResult:
    """What one transport delivery produced: the parsed payload AND its wire bytes.

    The harness used to carry these on two different channels — the payload came
    back as the return value of ``env.call_mcp``/``call_a2a``, while the wire was
    stashed on ``env._last_wire_response`` and read back ACROSS the object
    boundary by the dispatchers. Two channels for one delivery is what let a
    second writer appear (six sites on BaseTestEnv, three more in client.py) and
    what let the wire silently go stale, since nothing tied a stash to the call
    that produced it.

    One return value closes that structurally: there is no attribute for a second
    writer to write. ``wire_response`` is None where no wire exists (IMPL) or
    where the dispatch path does not observe one (the legacy
    ``_run_mcp_wrapper``).

    The #1858 round-2 remediation;
    pinned by ``test_architecture_harness_single_dispatch``.
    """

    payload: Any
    wire_response: dict[str, Any] | None = None


@dataclass(frozen=True)
class TransportResult:
    """Normalized result from any transport dispatch.

    Attributes:
        payload: Pydantic response model (shared assertions target this).
        envelope: Transport-specific metadata (HTTP status, ToolResult, etc.).
        error: Exception raised during dispatch, if any.
        raw_response: Unprocessed transport response (httpx.Response, ToolResult, etc.).
        wire_response: Captured response body (REST JSON, MCP structured_content,
            or A2A artifact DataPart). A2A retains this body on domain and typed
            parser failures too. Direct native delivery retains the converted
            Task in envelope["task"] with has_wire=False; HTTP delivery additionally
            retains raw_response and has_wire=True. Parsers receive deep copies.
        wire_error_envelope: Raw two-layer error envelope dict captured from
            the actual wire bytes (REST HTTP body, MCP ToolError content text,
            A2A artifact DataPart with adcp_error or native FAILED state).
            ``None`` on success or when no error envelope was captured. This is the canonical field
            for error verification — see ``tests/CLAUDE.md`` § Error
            Verification Policy.
        has_wire: Whether these bytes crossed a REAL wire, declared by the
            dispatcher AT CONSTRUCTION. Positive and required — never inferred
            at a read site from which transport enum happens to be in play,
            because that inference breaks (or, worse, silently reclassifies)
            the day ``Transport.IMPL`` is removed.

            REQUIRED and keyword-only, deliberately: a default would make
            omission mean "no wire", so a forgetful new dispatcher would send
            readers down the re-serialize path and a wire-shape assertion would
            pass green against a ``model_dump`` — the silent tautology the wire
            readers exist to raise on. Omitting it is a ``TypeError`` instead.

            Declared PER SITE, not per transport class: it is True only where
            the construction is downstream of an actual send/receive. A wire
            dispatcher's "missing config" guard constructs a result for a request
            that never left. Its catch-all ``except`` branch is a STRADDLE — it may
            fire before OR after bytes moved, and cannot tell which — so it
            declares False, because claiming a wire that may not exist is the
            failure mode that matters here: it would send a reader looking for a
            capture nothing produced.

            ``has_wire=True`` with ``wire_response is None`` on a success path
            means the env failed to STASH the wire. That is a harness bug to
            raise on loudly; it must never fall back to serializing the typed
            payload, which would assert nothing about the wire.

            SCOPE — this predicate governs the SUCCESS path only, and
            deliberately does NOT feed ``assert_wire_error``'s no-envelope
            diagnostic (which the lane in #1802 originally specified).
            The reason is concrete: a dispatcher's catch-all branch declares
            ``has_wire=False`` because it may fire before anything was sent, yet
            it can still derive a ``wire_error_envelope`` from the exception —
            ``A2ADispatcher``'s does exactly that. Wiring ``has_wire`` into that
            diagnostic would therefore report a genuine wire rejection as "no
            wire", which is worse than the message it replaces. Error-path
            wire-presence needs its own per-site declaration; that is not this
            lane's, and inventing one here would be the same identity-inference
            mistake in a new spelling.
    """

    payload: BaseModel | None = None
    envelope: dict[str, Any] = field(default_factory=dict)
    error: Exception | None = None
    raw_response: Any = None
    wire_response: dict[str, Any] | None = None
    wire_error_envelope: dict[str, Any] | None = None
    has_wire: bool = field(kw_only=True)

    @property
    def is_success(self) -> bool:
        return self.error is None and self.payload is not None

    @property
    def is_error(self) -> bool:
        return self.error is not None

    def wire_error_object(self) -> dict[str, Any] | None:
        """The payload-layer error object (``errors[0]``) from the captured wire.

        The sanctioned READER for the error region. It exists because the harness
        previously published only assertions plus a raw envelope dict, leaving a
        step that needed the code, message or details with nothing to call — so
        every module hand-rolled ``(envelope.get("errors") or [{}])[0]`` its own
        way. Resolves through the single locator in
        ``tests/helpers/envelope_assertions.py``, so reader and assertion can
        never disagree about where the spec puts a field.

        Tolerant: ``None`` when no wire envelope was captured. Callers that must
        NOT tolerate that use :meth:`assert_wire_error` or
        :meth:`wire_error_details`.
        """
        from tests.helpers import locate_envelope_error

        return locate_envelope_error(self.wire_error_envelope)

    def wire_error_objects(self) -> list[dict[str, Any]]:
        """Every payload-layer error object from the captured wire, in order.

        The plural of :meth:`wire_error_object`, for the steps whose obligation covers
        ALL entries rather than the first. Same locator, so the two cannot disagree.

        Tolerant: an empty list when no wire envelope was captured.
        """
        from tests.helpers import locate_envelope_errors

        return locate_envelope_errors(self.wire_error_envelope)

    def error_code(self) -> str | None:
        """The error code for THIS result, whatever transport produced it.

        The wire envelope when there is one; otherwise the in-process exception's own
        ``error_code``. Both are legitimate: on a wire transport the envelope is what
        the buyer received, and on IMPL there is no wire at all -- the raised
        ``AdCPSalesAgentError`` IS the product, and its code comes from CODE_TABLE.

        What this deliberately does NOT do is rebuild a production error class from
        wire bytes to make the two look alike; that reconstruction is gone
        (salesagent-3dawm.15). Use this where a test is parametrized ACROSS
        transports including IMPL; use ``assert_wire_error`` where the scenario is
        specifically about the buyer-facing envelope.
        """
        wire = self.wire_error_code()
        if wire is not None:
            return wire
        code = getattr(self.error, "error_code", None)
        return str(code) if code is not None else None

    def wire_error_code(self) -> str | None:
        """``errors[0].code`` from the captured wire, or ``None`` with no wire."""
        error = self.wire_error_object()
        return error.get("code") if error else None

    def wire_error_details(self, code: str, *, recovery: str | None = None) -> Mapping[str, Any]:
        """The ``errors[0].details`` block, AFTER asserting the envelope carries ``code``.

        The escape hatch for oracles that cannot be expressed as an equality
        subset (non-empty array; every entry matches a regex; membership) — and
        it is deliberately STRONGER than the ``details=`` kwarg, not a way around
        it: taking the expected ``code`` means a details block from the wrong
        error is unreadable. Without that, an oracle grades the details of
        whatever envelope happened to be captured.

        Required-not-optional: raises if there is no wire envelope or no details
        block, so a caller never has to ``None``-check what the spec guarantees.
        """
        self.assert_wire_error(code, recovery=recovery)
        error = self.wire_error_object() or {}
        details = error.get("details")
        assert isinstance(details, dict), (
            f"expected a details object at errors[0].details for {code}, got {details!r}: {self.wire_error_envelope}"
        )
        return details

    def wire_error_issues(self, code: str, *, recovery: str | None = None) -> list[Mapping[str, Any]]:
        """The ``errors[0].issues`` array, AFTER asserting the envelope carries ``code``.

        Sibling of :meth:`wire_error_details`, for the channel the pin defines for
        field-level rejection: "``field`` (singular) cannot carry the full pointer
        map" (v3.1.1 core/error.json). Takes the expected ``code`` for the same
        reason -- an issues array from the wrong error is unreadable.

        Required-not-optional: raises when the array is absent, so a caller never
        None-checks a channel the scenario says must be there.
        """
        self.assert_wire_error(code, recovery=recovery)
        error = self.wire_error_object() or {}
        issues = error.get("issues")
        assert isinstance(issues, list) and issues, (
            f"expected a non-empty issues array at errors[0].issues for {code}, "
            f"got {issues!r}: {self.wire_error_envelope}"
        )
        return issues

    def error_envelope(self) -> dict[str, Any]:
        """The two-layer error envelope this dispatch produced. Raises if there is none.

        Three branches, spelled out because getting them wrong is this lane's
        whole subject:

        1. a captured wire envelope is present -> return it;
        2. no wire was captured AND the dispatcher declared no wire AND a
           synthesized envelope exists -> return the synthesized one;
        3. otherwise -> RAISE.

        Branch 2 is reachable only on IMPL, and NOT because ``has_wire`` says
        so. ``has_wire`` is ``False`` on every A2A, MCP and IMPL error — a
        catch-all may fire before anything was sent — so keying on it alone
        would hand back a rebuilt envelope on transports that HAVE a wire, and
        on A2A and MCP it would discard a real captured one. What actually
        isolates IMPL is that IMPL is the only dispatcher that populates the
        synthesized field at all. That single-producer invariant is the load
        bearing one, and it is pinned by
        ``tests/unit/test_harness_mcp_never_synthesizes.py``.

        Branch 3 covers the case every operand is ``None`` — an A2A catch-all
        that derived nothing. Falling back to re-serializing the typed payload
        there would assert nothing about the wire while looking green, which is
        the tautology this reader exists to prevent.
        """
        envelope = self.error_envelope_or_none()
        assert envelope is not None, (
            "Expected an error envelope, but none was captured "
            f"(is_error={self.is_error}, payload={self.payload!r}). The operation either "
            "succeeded or errored before reaching a transport."
        )
        return envelope

    def error_envelope_or_none(self) -> dict[str, Any] | None:
        """:meth:`error_envelope`, returning ``None`` instead of raising.

        For the callers that branch on envelope-presence as CONTROL FLOW rather
        than reading it — an MCP dispatch can fail with a ``ToolError`` that is
        genuinely not an AdCP envelope, and collapsing that branch would turn a
        correct assertion into an error. The success path already ships this
        same pair: ``_wire_or_none`` returns ``None`` for a declared no-wire
        while ``wire_field``/``wire_dict`` raise. Prefer the raising one.
        """
        if isinstance(self.wire_error_envelope, dict):
            return self.wire_error_envelope
        return None

    def require_wire(self) -> dict[str, Any]:
        """The success-path body the buyer actually received, or a loud failure.

        The success-side counterpart of :meth:`assert_wire_error`, and for the same
        reason: the guarded read belongs on the object that HOLDS the wire, so every
        caller gets the same guard instead of re-deriving it. Three copies of this
        check had grown across the suite, and a fourth partial one — each free to
        drift, and each a place where a missing ``wire_response`` could fall through
        to a harness-side reconstruction and assert nothing.

        Two failures are distinguished because they mean different things: an error
        result was never going to have a success body, while a success result with no
        stashed body means the dispatch bypassed the real pipeline — the silent
        tautology this guard exists to make loud.
        """
        assert self.is_success, f"expected a success wire body, got error {self.error!r}"
        assert self.wire_response is not None, (
            "wire_response is None on a successful call — no wire body was stashed, so the "
            "dispatch bypassed the real pipeline and any assertion on it would grade a "
            "harness reconstruction rather than what the buyer received"
        )
        return self.wire_response

    def assert_wire_error_is_schema_conformant(self) -> None:
        """Assert this result's wire rejection conforms to pinned ``core/error.json``.

        The SHAPE half of an error assertion, where :meth:`assert_wire_error` is
        the CODE half. A scenario that pins a code should use that one; this
        exists for the general obligation every refusal carries regardless of
        which code it names — required ``code`` and ``message``, ``code`` a
        string, on every entry.

        It lives HERE rather than in a step definition for the reason
        ``test_no_hand_rolled_envelope_parsing`` enforces: ``TransportResult``
        owns the normalized envelope, and a step reaching for
        ``ctx["wire_error_envelope"]`` itself is a second parser free to drift
        from this one. The guard caught exactly that in
        ``then_schema.then_error_compliant``, which had reimplemented this
        access; the fix is to move the parsing here, not to allowlist the step.

        Reads ``errors[]``, falling back to the envelope-level ``adcp_error``
        mirror, because ``AdcpErrorResponse`` carries both and an emitter is
        free to carry only one.
        """
        from tests.helpers import locate_envelope_errors
        from tests.helpers.pinned_schema import validator_for

        envelope = self.wire_error_envelope
        assert envelope is not None, (
            f"expected a wire rejection to grade, but no wire_error_envelope was captured "
            f"(is_error={self.is_error}, error="
            f"{type(self.error).__name__ if self.error else None}). The call either succeeded "
            f"or failed before reaching a transport, so there is no envelope to check."
        )
        # The payload-layer entries come through THE locator, never a local read of
        # envelope["errors"]: a second parser here is free to drift from the one every
        # other reader resolves through. The fallback below is not a duplicate of it --
        # the pinned core/protocol-envelope.json declares ``adcp_error`` (singular, at the
        # envelope level) and no ``errors`` at all, so a refusal carrying only the
        # envelope-level object is pin-conformant and still has one entry to grade.
        entries = locate_envelope_errors(envelope) or ([envelope["adcp_error"]] if "adcp_error" in envelope else [])
        assert entries, f"the error envelope carries neither errors[] nor adcp_error: {sorted(envelope)}"

        validator = validator_for("core/error.json")
        for index, entry in enumerate(entries):
            failures = sorted(validator.iter_errors(entry), key=lambda e: list(e.absolute_path))
            if failures:
                detail = "\n".join(
                    f"  at {'.'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message}" for e in failures
                )
                raise AssertionError(f"errors[{index}] does not comply with core/error.json:\n{detail}")

    def assert_wire_error(
        self,
        code: str,
        *,
        recovery: str | None = None,
        require_suggestion: bool = False,
        field: str | None = None,
        details: Mapping[str, Any] | None = None,
        issues: Sequence[Mapping[str, Any]] | None = None,
        retry_after: int | None = None,
    ) -> None:
        """Assert this result carries the AdCP two-layer wire error ``code``.

        Transport-independent: reads the normalized ``wire_error_envelope`` the
        dispatcher captured for whatever transport produced this result, so the
        same call holds on a2a/mcp/rest. Recovery defaults to the PINNED AdCP
        enum's classification for ``code`` (pin-wins), making the assertion
        non-vacuous without per-scenario duplication. This is the SANCTIONED way
        to verify an error on the wire, and new step definitions must not
        hand-roll envelope parsing. It is not yet the ONLY way — call sites that
        still read the envelope by hand are pre-existing debt being routed here
        as they are touched (``uc010_capabilities`` was one, S1.2), so read this
        as the target state plus a migration, not as a claim about today's tree.

        ``field`` pins ``errors[0].field``, the error.json pointer naming WHICH
        request field was rejected, ``details`` subset-checks
        ``errors[0].details``, and ``issues`` does the same per ENTRY of
        ``errors[0].issues`` -- the pin's field-level rejection map, which
        ``field`` (singular) cannot carry. They are kwargs here rather than
        separate wire_error_field()/wire_error_details()/wire_error_issues()
        assertions on purpose: one sanctioned error surface means a step never
        has to decide which mechanism to reach for. All three forward to
        ``assert_envelope_shape``; this method adds only the CODE_TABLE recovery
        default and the no-envelope diagnosis, never a second shape check.

        There is deliberately NO ``message_substr``. The buyer-facing sentence is
        a function of the code through ``CODE_TABLE``, so pinning both grades the
        table against itself; the request data a message used to be the only
        carrier for now travels in ``details``/``field``/``issues``, which is what
        these kwargs exist to grade (#1880).
        """
        from src.core.errors.codes import CODE_TABLE
        from tests.helpers import assert_envelope_shape

        entry = CODE_TABLE.get(code)
        assert entry is not None, (
            f"{code!r} is not an emittable error code (absent from CODE_TABLE, so no raise site "
            "can put it on the wire). Reconcile the feature to a code production can emit."
        )
        # CODE_TABLE, not the pinned spec enum: the vocabulary is OPEN and platform codes reach
        # the buyer unrewritten, so the default must come from the one table that classifies
        # every emittable code rather than from the spec subset.
        expected_recovery = recovery if recovery is not None else entry.recovery.value

        envelope = self.wire_error_envelope
        assert envelope is not None, (
            f"Expected a wire rejection with {code}, but no wire_error_envelope was captured "
            f"(is_error={self.is_error}, payload={self.payload!r}, "
            f"error={type(self.error).__name__ if self.error else None}: {self.error!r}). "
            "The operation either succeeded or errored before reaching a transport. "
            "When `error` is set but the envelope is not, the transport swallowed a typed "
            "error instead of framing it — name THAT, not the missing envelope."
        )
        assert_envelope_shape(
            envelope,
            code,
            recovery=expected_recovery,
            field=field,
            details=details,
            issues=issues,
            retry_after=retry_after,
        )
        if require_suggestion:
            # Presence, not equality: error.json defines `suggestion` as free-form
            # remediation text with no enumMetadata tie — unlike its sibling
            # `recovery`, whose enum relationship the schema does spell out. The
            # spec's own worked examples emit site-specific wording that differs
            # from the enum default, so pinning the text would grade the emitter's
            # prose rather than the contract.
            #
            # BOTH mirrored layers by name (#1547 item 3): an either-layer check
            # (`errors[0].get(...) or adcp_error.get(...)`) lets an emitter that
            # populates one layer satisfy every call site in the suite, making the
            # only defect this assertion exists to catch — the mirror breaking —
            # invisible.
            for layer, error in (("adcp_error", envelope["adcp_error"]), ("errors[0]", envelope["errors"][0])):
                assert error.get("suggestion"), (
                    f"{layer} carries no buyer-facing suggestion for {code}; the spec places the "
                    f"hint at the top level of the error object: {envelope}"
                )

    def _challenge_response(self, code: str) -> Any:
        """Require a refused dispatch and the HTTP response that carries its challenge."""
        assert self.is_error, f"Expected {code}, but the request succeeded"
        response = self.raw_response
        assert response is not None and hasattr(response, "status_code") and hasattr(response, "headers"), (
            f"No raw HTTP response carries the {code} challenge"
        )
        return response

    def assert_auth_challenge(self, code: str) -> None:
        """Grade the real HTTP bearer refusal, including its supported scheme.

        AdCP security storyboard probe_unauth requires a challenge on 401.
        """
        assert code == "AUTH_MISSING", f"Unsupported bearer refusal code: {code!r}"
        response = self._challenge_response(code)
        assert response.status_code == 401, f"Expected HTTP 401 for {code}, got {response.status_code}"
        challenge = response.headers.get("WWW-Authenticate")
        assert challenge == "Bearer", f"Expected 'Bearer', got {challenge!r}"

    def assert_signature_challenge(self, code: str, *, recovery: str) -> None:
        """Assert the VERIFIER refused this dispatch with ``WWW-Authenticate: Signature error="<code>"``.

        The signing counterpart of :meth:`assert_wire_error`, and the single
        harness-provided way to grade a request-signature refusal — a step or test
        must not read the challenge header itself, for the same reason it must not
        hand-roll an error envelope.

        WHAT IS GRADED, and what deliberately is NOT. Two renderings of the one
        refusal: the challenge header here, and the response BODY in
        :meth:`_assert_challenge_envelope`, which this calls last and which is where
        ``recovery`` is graded. The claim on the header is that it is BYTE-EXACT,
        read with :func:`tests.helpers.signing.rejection_code`
        (reused, never re-parsed here: a reader that mishandles the label escaping
        reports "no rejection", which looks exactly like the mechanism not running).
        ``status_code == 401`` is NOT the assertion and never can be — a bare 401 is
        equally produced by the auth middleware rejecting first, by a 404 wearing a
        401, and by the malformed-header precheck
        (``tests/e2e/test_request_signature_required_e2e.py``). The evidence that
        this distinction is load-bearing is first-hand: in salesagent-n78j0.1.1 an
        e2e leg was forced to dispatch UNSIGNED and ``is_success`` still passed, so
        every status-shaped oracle on this path is vacuous by construction.

        NON-VACUITY, the same contract ``assert_wire_error`` carries:

        * an unknown ``code`` is refused up front against the request-family
          vocabulary production itself reads
          (:func:`tests.helpers.signing.request_signature_codes`, derived from
          ``SignatureErrorCode`` — the merged 28), so a typo or
          an invented code fails loudly instead of comparing equal to a ``None``
          that never arrives. That vocabulary is WIDER than a prefix scan of
          ``adcp.signing.errors``: the verifier also emits
          ``request_target_uri_malformed``, which carries no
          ``REQUEST_SIGNATURE_`` prefix, and a scan-derived veto made that refusal
          ungradeable. The SDK table does not carry that row at ``adcp==6.6.0``
          either — ``src/core/errors/signature_codes.py`` merges it in to reach the
          28 :class:`~src.core.errors.signature_codes.SignatureErrorCode` members,
          and that merged set is what this veto must resolve through;
        * a result with NO raw HTTP response FAILS, naming the two things that
          produce one — the env never called ``enable_request_signing()`` (so the
          leg dispatched in-process, where there is no wire and no verifier), or a
          dispatcher dropped the response. It never passes for want of evidence.
        """
        from tests.helpers.signing import rejection_code, request_signature_codes

        canonical = request_signature_codes()
        assert code in canonical, (
            f"{code!r} is not a request-signature rejection code the verifier can emit "
            f"(the request-family vocabulary, src.core.errors.signature_codes.SignatureErrorCode). "
            f"Did you mean one of: "
            f"{', '.join(sorted(c for c in canonical if code.split('_')[-1] in c)) or 'see tests.helpers.signing.request_signature_codes'}?"
        )

        response = self._challenge_response(code)

        actual = rejection_code(response)
        assert actual == code, (
            f"expected WWW-Authenticate: Signature error={code!r}, got {actual!r} "
            f"(HTTP {response.status_code}, WWW-Authenticate="
            f"{response.headers.get('WWW-Authenticate')!r}). None means the verifier did not refuse this "
            "request at all: a non-401, or a 401 from somewhere else in the stack (auth middleware, a 404 "
            "wearing a 401). A 2xx here usually means the operation never landed in a graded posture "
            "bucket, so the request was waved through unverified."
        )

        self._assert_challenge_envelope(code, recovery)

    def _assert_challenge_envelope(self, code: str, recovery: str) -> None:
        """The BODY of the refusal whose challenge :meth:`assert_signature_challenge` just graded.

        REQUIRED, not best-effort, and that is the whole change (salesagent-hmq0l).
        The 401 is not a bodyless refusal from above the application: it is DERIVED
        from a finished JSON body by ``AuthChallengeResponder``, which reads the AdCP
        code out of the envelope to decide the status and the challenge in the first
        place. So an envelope always exists by the time a challenge exists, and a
        missing one is a finding about the harness or the renderer rather than a case
        to skip. It was skipped for a long time by accident — ``_jsonrpc_body``
        discarded the body on every 4xx — and the whole 28-code request-signature
        family went ungraded below its header on both JSON-RPC legs.

        TWO RENDERINGS, ONE REFUSAL. The challenge and the envelope are separate
        paths out of the same failure, so asserting either alone cannot catch them
        disagreeing, and a buyer that reads the body while an operator reads the
        header would see two different stories.

        *recovery* IS THE CALLER'S, NEVER THIS SELLER'S. The first version of this
        looked the expected class up in ``CODE_TABLE`` — production's own declaration
        — and was measured VACUOUS on the field that matters: flipping
        ``request_signature_required`` to ``terminal`` in
        ``src/core/errors/signature_codes.py`` moved the wire and the expectation
        together and every test stayed green. A classification can only be graded
        against a source outside the thing being graded, so the value arrives from
        the scenario that names it (``local-request-signing-enforcement.feature``),
        authored from security.mdx @ v3.1.1 — L1373, and the discovery table at
        L1119-1127. Same mutation against this version: red.
        """
        envelope = self.wire_error_envelope
        assert envelope is not None, (
            f"the {code!r} challenge arrived but the refusal's ENVELOPE did not "
            f"(wire_error_envelope=None). The 401 carrying that challenge is derived from a JSON "
            f"body, so the body existed on the wire and something between there and here dropped "
            f"it. Every field in it — code, message, recovery — is ungraded until it stops."
        )

        error = envelope.get("adcp_error") or {}
        assert error.get("code") == code, (
            f"the challenge says Signature error={code!r} and the envelope says {error.get('code')!r}. "
            f"One refusal reaching the buyer as two different codes is the defect that grading either "
            f"rendering alone cannot see."
        )

        assert error.get("recovery") == recovery, (
            f"expected recovery={recovery!r} for {code!r}, got {error.get('recovery')!r}. recovery is "
            f"the one CLOSED field in the envelope — error.code is an open string per core/error.json, "
            f"so it is what a receiver meeting an unknown code decodes the failure by. The expectation "
            f"is the SCENARIO's, read from the spec; if this seller's table "
            f"(src/core/errors/signature_codes.py) disagrees, the table is what moves."
        )


def parse_response_result(result: TransportResult, parser: Callable[[dict[str, Any]], Any]) -> TransportResult:
    """Parse a copy once, retaining the original parser exception and evidence."""
    if result.error is not None:
        return result
    try:
        return replace(result, payload=parser(copy.deepcopy(result.wire_response)))
    except Exception as exc:
        return replace(result, payload=None, error=exc)
