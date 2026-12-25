"""Shared helpers for the signing test modules (#1291).

Three groups:

* **A2 key provisioning** (``salesagent-z6nr.8``) — build the tenant-scoped
  repository off the harness session, provision a key through production, and
  resolve a provider through production.
* **The B1 verifier seams** (``salesagent-z6nr.14`` step 2, review finding LOW-1)
  — the DECLARATION substitute, the counterparty-key seed, the verifier spy, the
  wire rejection-code reader and the Prometheus counter readers. These were
  defined inside ``tests/integration/test_request_signature_middleware.py`` and
  imported ACROSS test modules by two siblings (and now a third, the B3
  conformance run) — the duplication class the DRY invariant and
  ``check_code_duplication.py`` exist to stop. One definition, here.
* **The verifier kill switch** (:func:`verifier_disabled` and its monkeypatch-scoped
  wrapper :func:`inbound_verifier_disabled`), which exists because the verifier's
  DEFAULT is on. A seller that runs the verifier is a seller that "supports request
  signing", and security.mdx @ v3.1.1 :1465 then makes a 9421 signature MANDATORY on
  any request carrying webhook credentials — ``push_notification_config.authentication``
  or ``accounts[].notification_configs[].authentication`` — regardless of
  ``required_for`` membership. That is a real production obligation with its own tests.

  It is not, however, the obligation a test about SERIALIZATION or FORWARDING is
  grading, and such a test that happens to carry an ``authentication`` block would
  otherwise be refused before its subject ran. Those tests say so explicitly, by
  entering the kill switch, rather than quietly dropping the block their assertions
  are about.

Deliberately thin: these forward to production entry points and add nothing.
Anything that decides or asserts belongs in the test, not here.
"""

from __future__ import annotations

import dataclasses
import json
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, Literal
from unittest.mock import patch

from adcp import get_adcp_spec_version

from tests.helpers.credentials import credential_headers
from tests.helpers.webhook_wire import CapturedWebhook

# An RFC 9421 signature base: the canonicalized component list joined by LF with
# ``"@signature-params"`` last. A SigningProvider signs this as a RAW MESSAGE —
# never as a pre-hashed digest — so passing it verbatim is what the profile means.
SIGNATURE_BASE = (
    b'"@method": POST\n'
    b'"@target-uri": https://seller.example/mcp/\n'
    b'"@signature-params": ("@method" "@target-uri");created=1767225600;'
    b'keyid="adcp-key";alg="ed25519"'
)

REQUEST_SIGNING = "request-signing"

# ---------------------------------------------------------------------------
# The counterparty, the tenant and the surfaces the signing suites share
# (promoted from tests/integration/test_request_signature_middleware.py —
# salesagent-z6nr.14 step 2)
# ---------------------------------------------------------------------------
#
# These were module constants of the B1 middleware suite that the B4 operations,
# A5 revocation and B3 conformance suites then imported ACROSS test modules (or
# re-declared verbatim). Both shapes are the same defect: a name whose home is a
# ``test_*.py`` module has no importable home at all. One definition, here.

#: The counterparty as the Principal row carries it. ``agent_url`` is the ONLY
#: legitimate source for a counterparty's identity (security.mdx forbids taking
#: it from a header, a body field or any other self-assertion), and the
#: verifier keys :data:`AGENT_RESOLUTION_CACHE` on exactly this value.
COUNTERPARTY_AGENT_URL = "https://buyer.example.com/a2a"

#: The ``keyid`` the counterparty signs under.
COUNTERPARTY_KID = "buyer-request-signing-1"

#: An ``agent_url`` whose capabilities hop CANNOT BE REACHED, deterministically.
#:
#: The SDK resolves and validates the host SYNCHRONOUSLY before any socket is opened
#: (``adcp/signing/ip_pinned_transport.py`` ``resolve_and_validate_host`` via
#: ``build_async_ip_pinned_transport``), so ``resolve_agent`` raises
#: ``AgentResolverError("capabilities_unreachable")`` off a DNS miss, in single-digit
#: milliseconds. ``.invalid`` is RFC 2606 2 reserved and guaranteed never to resolve,
#: so the miss costs one NXDOMAIN and cannot become a real destination. That is a REAL
#: failure of the real walk -- not a patched resolver -- which is what a test grading
#: "the walk failed" needs if it is not to be a mock asserting on itself.
#:
#: UNREACHABLE, NOT REFUSED, and the distinction is the whole choice of value. A DNS
#: failure is the capabilities hop's own transient row -- "Capabilities fetch failed
#: (DNS, TCP, TLS, timeout, non-2xx)" in the 3.2.1 discovery-chain table (:1376) -- so the
#: walk carries no ``signature_code`` and the wire code is
#: ``request_signature_capabilities_unreachable``, which is what this constant is named
#: for. The two banned-destination URLs that preceded it both answer
#: ``request_signature_jwks_untrusted`` instead, for two different reasons, and neither
#: grades an unreachable counterparty:
#:
#: * ``http://127.0.0.1:1/a2a`` -- step 1 of the pinned chain is HTTPS-only
#:   (``security.mdx`` :1358), and 9.x enforces that at canonicalization BEFORE the
#:   reserved-range check, so the URL short-circuits to ``invalid_agent_url`` and the hop
#:   is never attempted. Measured: 6.6.0 answered ``capabilities_unreachable`` here, which
#:   is why this value read correctly for as long as it did.
#: * ``https://127.0.0.1:1/a2a`` -- reaches the reserved-range check and is refused by it,
#:   which is a TERMINAL trust-boundary rejection: the resolver attaches
#:   ``signature_code=request_signature_jwks_untrusted`` (the pinned enum scopes that code
#:   to a "resolved network destination" failing SSRF and trust-boundary validation). It
#:   answers ``capabilities_unreachable`` only on a verifier that drops ``signature_code``
#:   -- so a test pinned to this value grades that bug, not the walk.
#:
#: Measured against adcp 9.0.0b1+prs1435.1415 -- ``code`` / ``signature_code`` / what the
#: current map returns:
#:
#:   https://unreachable.invalid/a2a  capabilities_unreachable  None            -> capabilities_unreachable
#:   https://127.0.0.1:1/a2a          capabilities_unreachable  jwks_untrusted  -> capabilities_unreachable
#:   https://10.0.0.1/a2a             capabilities_unreachable  jwks_untrusted  -> capabilities_unreachable
#:   http://127.0.0.1:1/a2a           invalid_agent_url         None            -> jwks_untrusted
#:
#: Only the first row carries no ``signature_code``, so only the first is stable under
#: both the current map and a map that reads ``signature_code``.
UNRESOLVABLE_AGENT_URL = "https://unreachable.invalid/a2a"


def wire_origin(url: str) -> str:
    """The scheme+authority of *url* — what a signature's ``@target-uri`` covers.

    The PORT is the whole reason this is a function and not a slice: ``_target_uri``
    (``src/core/signing/capture.py``) rebuilds the authority from
    the ``Host`` header the proxy forwards verbatim, so a caller that signs against a
    portless origin covers a different ``@target-uri`` than the verifier reconstructs
    and is refused as ``request_signature_invalid``. One definition — shared by the
    e2e suite (``tests/e2e/_signing_e2e.origin``) and the harness's e2e_rest dispatch
    — because a second copy that drops the port looks exactly like a verifier bug.
    """
    import httpx

    parsed = httpx.URL(url)
    return f"{parsed.scheme}://{parsed.netloc.decode()}"


def tenant_origin(origin: str, virtual_host: str) -> str:
    """*origin* with its host replaced by the tenant's, keeping the scheme and the port.

    A signed request names its tenant by the ``Host`` alone, so it dials the tenant's own
    host. The scheme and port stay the dialed origin's because they say how the deployment
    is reached (the e2e front's port, say), not which seller it is; the tenant lookup
    matches the host name with the port aside (``tenant_lookup._same_host``).
    """
    import httpx

    dialed = httpx.URL(origin)
    host = httpx.URL(f"//{virtual_host}").host
    return wire_origin(str(dialed.copy_with(host=host)))


#: The seller tenant and the buyer's principal within it. Shared so the three
#: in-process suites address the same rows. An env that SIGNS no longer takes its
#: identity from here — it signs as its OWN tenant/principal
#: (``tests.harness.signing_capability.attach_agent_url``, owner decision D3), and a
#: suite that wants these ids constructs its env with them.
SIGNING_TENANT_ID = "sig_tenant"
SIGNING_PRINCIPAL_ID = "sig_principal"

#: The seller's own host, DOTTED so ``canonical_agent_url`` derives ``https://`` for it.
#:
#: Load-bearing since #1291 D1: a stored ``request_signing`` declaration with any
#: non-empty bucket fires the pinned ``identity.brand_json_url`` ``required_when``, and
#: the pin fixes that pointer to ``^https://``. ``_get_protocol_for_domain``
#: deliberately derives ``http`` for localhost and single-label hosts, so on the default
#: integration host every declaration :func:`declared_posture` writes would be REFUSED —
#: and the suites would grade the refusal path while reading like they graded the
#: declared one. It is also how a request reaches this tenant: :func:`request_headers`
#: sends it as the ``Host``, because a signed request names its tenant by the ``Host``
#: alone (``resolved_identity._detect_tenant``).
SIGNING_AGENT_HOST = "seller-signing.example.com"

#: The origin the in-process suites sign for and dial: :data:`SIGNING_AGENT_HOST` over the
#: ASGI client's plain http. The signature covers ``@target-uri`` and ``@authority``, and
#: the capture rebuilds both from the ``Host`` the request carries, so the ``Host`` sent
#: is this origin's authority (:func:`request_headers`) rather than the client's default
#: ``testserver``, which names no tenant.
WIRE_ORIGIN = f"http://{SIGNING_AGENT_HOST}"

#: The origin the in-process ASGI client dials when a request sets no ``Host`` of its own.
#: ``httpx``'s ASGI transport defaults to it, and no tenant is served at it.
ASGI_CLIENT_ORIGIN = "http://testserver"

#: The ``get_adcp_capabilities`` AdCP surface. Auth-optional, so any 401 seen on it came
#: from the verifier and not from the route's own auth dependency — which is why the
#: header-presence and header-shape cases are graded here.
#:
#: IT TAKES A BODY, like every AdCP surface does. This was ``CAPABILITIES_ADCP_PATH`` and its
#: docstring called it "an AdCP surface path with no request body", which was true only
#: while ``GET /api/v1/capabilities`` existed; #1721 deleted that route (6b51acca8) and
#: every surface is now a POST tool whose DTO requires a body. The name outlived the thing
#: it named, and it cost something real: it told an author there was a cheap bodiless way
#: to probe the header branches, and the probe that followed carried TWO independent faults
#: — a malformed signature AND a missing body — so it could grade neither. A request with
#: no body is refused at ``validated_request`` before any credential is read, which is the
#: correct and deliberate ordering (``src/core/tools/_boundary.py``): structural validation
#: is the cheapest check and a structurally invalid request should not buy crypto or a
#: three-hop discovery walk. That is the same defect class this project filed upstream as
#: adcontextprotocol/adcp#7567 — a probe carrying two faults grades neither — written into
#: our own suite.
CAPABILITIES_ADCP_PATH = "/api/v1/capabilities"

#: A SECOND body-carrying AdCP surface, distinct from :data:`CAPABILITIES_ADCP_PATH` only
#: in being a different operation. Needed by any case whose realization is a
#: ``content-digest`` mismatch: :func:`tampered_signing_body` refuses an empty body,
#: because signing and sending identical zero bytes is ACCEPTED.
#:
#: This was named for a collision that no longer exists. On the old architecture it
#: was "the body-rewriter collision site (R-H2)": ``normalize_request_params``
#: translated the deprecated ``account_id`` → ``account`` (``src/core/request_compat.py``)
#: and ``RestCompatMiddleware`` (``src/routes/rest_compat_middleware.py``) then rewrote
#: the body downstream of the verifier, so the route graded "the verifier saw the WIRE
#: bytes, not the rewrite". BOTH modules are deleted on this architecture — nothing
#: rewrites a request body between the socket and the signature subject
#: (``src/core/signing/capture.py`` captures the bytes as read) — so the collision is
#: structurally absent rather than untested. What remains, and what callers use, is a
#: real body-carrying route.
REWRITTEN_ADCP_PATH = "/api/v1/media-buys"

#: Metric names from B1 plan step 6. ``code`` collapses to ``"other"`` outside the
#: 27 spec strings; ``keyid`` is the real value only after step-7 resolution.
VERIFIED_METRIC = "adcp_request_signature_verified_total"
FAILED_METRIC = "adcp_request_signature_failed_total"

#: The third counter of the same family: ``reason="absent"`` (no signature headers)
#: or ``reason="ignored"`` (headers present, the posture buckets the operation as
#: ``none``, nothing verified). Named here beside its two siblings because the
#: ``ignored`` arm is the one observable that distinguishes "the verifier passed
#: this request through and counted it" from "the verifier stopped counting" —
#: the two look identical on the wire.
UNSIGNED_METRIC = "adcp_request_unsigned_total"

#: The AdCP operations the B1 shadow-mode ladder invokes, and which the A5
#: revocation suite declares alongside it so both bucket the same two names.
#:
#: Two names rather than one, because the ladder runs on two routes:
#: ``/api/v1/capabilities`` (both verbs) is ``get_adcp_capabilities`` and POST
#: ``/api/v1/media-buys`` is ``create_media_buy``. Each test exercises exactly one
#: of them and :func:`bucketed_declaration` puts BOTH in the bucket under test, so
#: every assertion grades the same thing against real operation names rather than
#: the empty string the pre-B2 resolver returned.
LADDER_OPERATIONS = ("get_adcp_capabilities", "create_media_buy")


def signing_key_repo(env: Any, tenant_id: str) -> Any:
    """Commit pending factory data and build a tenant-scoped SigningKeyRepository."""
    from src.core.database.repositories.signing_key import SigningKeyRepository

    return SigningKeyRepository(env.get_session(), tenant_id)


def provision_key(
    repo: Any,
    tenant_id: str,
    kid: str,
    *,
    alg: str = "ed25519",
    purpose: str = REQUEST_SIGNING,
) -> Any:
    """Mint a keypair through production and return the persisted SigningKey row.

    ``provision_signing_key`` returns only the ``kid`` since salesagent-9misv — a
    ``str`` cannot carry private key material, and it hands out no ORM row whose
    lifetime the caller then has to reason about. This helper re-reads the row
    through the repository, which is a STRONGER read than the old pass-through:
    what callers assert on is what the database holds, not the instance the mint
    happened to construct.
    """
    from src.core.signing.keys import provision_signing_key

    minted_kid = provision_signing_key(
        repo,
        tenant_id=tenant_id,
        alg=alg,
        kid=kid,
        purpose=purpose,
    )
    row = repo.get_by_kid(minted_kid)
    assert row is not None, (
        f"provision_signing_key reported kid {minted_kid!r} but the repository cannot read it back -- "
        "a mint that reports a key the database does not hold is the failure this helper must not hide"
    )
    return row


#: The test deployment's KEK, and the ONE spelling of it. ``SigningKeyFactory``
#: encrypts the PEM it stores under this same value, so a factory-built row and a
#: production-minted row open under the same configured passphrase — a second copy
#: of this literal is how those two drift into "resolvable" and "not".
TEST_KEK_VARIABLE = "SALESAGENT_TEST_SIGNING_KEK"
TEST_KEK_PASSPHRASE = b"correct-horse-battery-staple"


#: The setting that NAMES the environment variable holding the deployment KEK. Pinned as a
#: literal because it is ``SigningSettings.key_passphrase_env``'s env name and so is not
#: compose's or ``.env.template``'s to rename: the variable it POINTS AT is read out of those
#: files instead, so a deliberate consistent rename stays green while a broken pointer
#: goes red.
KEK_POINTER_SETTING = "ADCP_SIGNING_KEY_PASSPHRASE_ENV"


def drop_cached_settings(monkeypatch: Any) -> None:
    """Make the next ``get_settings()`` rebuild from the environment.

    ``Settings`` is composed once and cached in ``src.core.config._settings``, so a test
    that changes ``ADCP_SIGNING_*`` after the first read sees nothing until the cached
    object is dropped. The ONE spelling of that reset.

    ``raising`` is left at its default: this attribute is named as a STRING, so a
    rename in ``src.core.config`` is invisible to every checker, and a tolerant
    setattr here would leave the cache undropped and the caller silently doing
    nothing. That is exactly how the pre-merge spelling (``_config``) survived the
    rename to ``_settings``.
    """
    monkeypatch.setattr("src.core.config._settings", None)


def install_kek(monkeypatch: Any, pointer: str, value: str) -> None:
    """Make this process hold *value* as the deployment KEK, read from variable *pointer*.

    The ONE spelling of the three changes that takes: the pointer setting, the variable
    it names, and the cached settings. ``key_passphrase`` is resolved from the
    environment on every use (``SigningSettings.secret_from_env``, deliberately
    uncached), but the ``Settings`` object carrying ``key_passphrase_env`` is a process
    global, so it is dropped (:func:`drop_cached_settings`) and the next
    ``get_settings()`` rebuilds off the environment set here. :func:`remove_kek` is the
    inverse.

    Every change goes through *monkeypatch*, so its owner decides when they are
    undone: a test's own fixture at test teardown, or a harness env's registry.
    """
    monkeypatch.setenv(KEK_POINTER_SETTING, pointer)
    monkeypatch.setenv(pointer, value)
    drop_cached_settings(monkeypatch)


def remove_kek(monkeypatch: Any, pointer: str) -> None:
    """Make this process hold NO deployment KEK: the inverse of :func:`install_kek`.

    Deletes the pointer setting and the variable *pointer* it would name, each with
    ``raising=False`` so it does not matter which of them was set, and drops the cached
    settings the same way :func:`install_kek` does, so ``key_passphrase`` resolves to
    ``None`` on the next read.
    """
    monkeypatch.delenv(KEK_POINTER_SETTING, raising=False)
    monkeypatch.delenv(pointer, raising=False)
    drop_cached_settings(monkeypatch)


@contextmanager
def deployment_kek(monkeypatch: Any, name: str = TEST_KEK_VARIABLE) -> Iterator[None]:
    """Configure the one deployment-wide KEK for the duration of a test.

    Minting REFUSES without it — there is no plaintext fallback — so every
    suite that provisions a key through production needs this. The changes are
    :func:`install_kek`'s, undone by the test's *monkeypatch* at teardown.
    """
    install_kek(monkeypatch, name, TEST_KEK_PASSPHRASE.decode())
    yield


#: docker-compose.e2e.yml's app service, whose environment names the ONE KEK the live
#: server container holds.
_STACK_SERVICE = "adcp-server"


def hold_stack_kek(guard: Any) -> bytes:
    """Make this process hold the KEK docker-compose.e2e.yml gives the live server; return it.

    In-process transports resolve a key in THIS process, the e2e ones in the live server
    container, which only ever holds compose's value. With both holding the same KEK, a
    key encrypted under it opens on every transport, and one encrypted under anything
    else opens on none. The value is read out of compose rather than written here, so the
    two cannot drift (salesagent-dn4i).

    The changes are :func:`install_kek`'s, made through a ``MonkeyPatch`` of this env's
    own whose undo is registered with *guard* (``BaseTestEnv._guard``) before anything
    is changed, so they are undone on both release paths.
    """
    from pathlib import Path

    import pytest
    import yaml

    compose_path = Path(__file__).resolve().parents[2] / "docker-compose.e2e.yml"
    service_env = yaml.safe_load(compose_path.read_text(encoding="utf-8"))["services"][_STACK_SERVICE]["environment"]
    kek_pointer = service_env[KEK_POINTER_SETTING]
    kek_value = str(service_env[kek_pointer])

    monkeypatch = pytest.MonkeyPatch()
    guard("patch:signing_kek", monkeypatch.undo)
    install_kek(monkeypatch, kek_pointer, kek_value)
    return kek_value.encode()


@contextmanager
def verifier_disabled() -> Iterator[None]:
    """Run the block with inbound signature verification off, as the kill switch does.

    Patches the live settings object rather than the environment, because the settings are
    read once and cached: an env var set inside a test is read only if something drops the
    cache first, and a helper that depends on that ordering breaks silently when a caller
    resolves the settings earlier than it expected.

    THE one expression of "flip the lever"; :func:`inbound_verifier_disabled` is this plus
    the environment, for the callers that have a ``monkeypatch``.
    """
    # BaseTestEnv's first entry composes src.app and replaces settings.
    # Patch the object requests will read after that startup step.
    import src.app  # noqa: F401
    from src.core.config import get_settings

    signing = get_settings().signing
    previous = signing.verifier_enabled
    signing.verifier_enabled = False
    try:
        yield
    finally:
        signing.verifier_enabled = previous


@contextmanager
def inbound_verifier_disabled(monkeypatch: Any) -> Iterator[None]:
    """Run the agent as one that does NOT verify inbound RFC 9421 signatures.

    For suites whose subject is NOT the verifier but which register webhook
    credentials: security.mdx @ v3.1.1 :1462-1465 makes an unsigned request carrying
    ``push_notification_config.authentication`` a bodyless 401 on any seller that CAN
    verify (``src/core/signing/webhook_credentials.py``, read at the boundary by
    ``src/core/tools/_boundary.py``), so the request never reaches the ingest gate
    those suites exist to grade.

    ``SigningSettings.verifier_enabled`` is the honest lever, and the ONLY one. The
    rejected alternative — declaring ``request_signing {supported: false}`` on the
    tenant — under-declares an AGENT-level fact: the pin defines
    ``request_signing.supported`` as "whether this agent VERIFIES RFC 9421 signatures
    on incoming requests" and :func:`~src.core.signing.verifier.verify_inbound_signature`
    runs on every resolved identity (``src/core/resolved_identity.py``), so with the
    switch left on that declaration is false. Flipping the switch makes it true:
    ``verifier.py`` :225 returns ``None`` before any posture is read, and
    ``agent_level_posture`` / ``posture_from_declarations`` then report
    ``supported=False`` because the agent really does not verify.

    Both halves are needed and they are not redundant. The environment is what a
    REBUILD of the settings reads (any ``load_settings()`` during the test), and
    :func:`verifier_disabled` is what the ALREADY-RESOLVED object carries — a caller
    that resolved the settings before this helper ran sees only the latter.

    Nothing stops being graded — the verifier keeps its own suites
    (``tests/integration/test_request_signature_operations.py``, the compliance
    vectors) where the switch stays on.

    IN-PROCESS ONLY. This patches THIS process's settings, so it does nothing for a
    transport that talks to a separately-launched server (``e2e_rest``); such a leg
    must sign instead.
    """
    monkeypatch.setenv("ADCP_SIGNING_VERIFIER_ENABLED", "false")
    drop_cached_settings(monkeypatch)
    with verifier_disabled():
        yield


def get_trust_root_document(client: Any, path: str, tenant: Any, *, expect_status: int = 200) -> dict[str, Any]:
    """GET a trust-root document for *tenant*'s host, failing loudly on the wrong status.

    One home for the Host-scoped fetch so a missing route reports itself as a
    missing route rather than as a ``KeyError`` or a schema violation three
    assertions later — and so the A3 publication suite and the A-provisioning
    suite cannot drift into two fetches. It lives here rather than in either
    module because a module whose job is to BE a test must not also be a helper
    library (``tests/unit/test_architecture_no_cross_test_module_imports.py``).

    *expect_status* exists for the one document whose ABSENCE is a graded
    invariant: the revocation list is unpublishable while the tenant holds no
    active request-signing key, and that 404 is the fail-closed behavior a test
    must assert (``salesagent-z6nr.27`` step 8). It is a parameter rather than a
    second ad hoc fetch beside this one precisely because the whole reason this
    helper exists is that the suites must not drift into two fetches. The body is
    still returned decoded when there is one; a 404 body is ``{"detail": ...}``.
    """
    response = client.get(path, headers={"Host": tenant.virtual_host})
    assert response.status_code == expect_status, (
        f"GET {path} with Host {tenant.virtual_host!r} must return {expect_status}; got "
        f"{response.status_code} {response.text[:200]!r}"
    )
    return response.json()


def published_kids(entries: list[dict[str, Any]]) -> set[str]:
    """The ``kid`` set of a published JWK/signing-key list."""
    return {entry["kid"] for entry in entries}


def b64url_json(segment: str) -> dict[str, Any]:
    """Decode one base64url JWS segment as JSON.

    Uses the SDK's own ``b64url_decode`` (padding-tolerant) rather than a second
    repadding implementation — the same primitive production's
    ``sign_revocation_list`` uses on the encode side. Promoted from
    ``tests/integration/test_revocation_list_publication.py`` (#1291 mp53.6) so
    the e2e suite reads the same served JWS through the ONE decoder rather than a
    second hand-rolled one.
    """
    from adcp.signing.crypto import b64url_decode

    decoded = json.loads(b64url_decode(segment))
    assert isinstance(decoded, dict), f"JWS segment must decode to a JSON object; got {type(decoded).__name__}"
    return decoded


def jws_parts(document: dict[str, Any]) -> tuple[str, str, bytes]:
    """Assert the general-JSON JWS envelope and return (protected, payload, signature).

    Production emits GENERAL JSON serialization, which is what
    ``adcp.signing.jws.parse_general_json_jws`` — and therefore
    ``CachingRevocationChecker`` — reads. The envelope is checked here by
    EQUALITY on its member sets so a compact-JWS string, a multi-signature
    document, or an extra top-level member is a named failure rather than a
    ``KeyError`` further down. Promoted alongside :func:`b64url_json` (#1291
    mp53.6) — one envelope check, not one per suite.
    """
    from adcp.signing.crypto import b64url_decode

    assert set(document) == {"payload", "signatures"}, (
        "the served revocation list must be a JWS general JSON serialization with exactly "
        f"'payload' and 'signatures'; got {sorted(document)}"
    )
    signatures = document["signatures"]
    assert isinstance(signatures, list) and len(signatures) == 1, (
        "this profile is signed by ONE operator key, so signatures[] must hold exactly one "
        f"entry (parse_general_json_jws rejects more); got {signatures!r}"
    )
    entry = signatures[0]
    assert set(entry) == {"protected", "signature"}, (
        f"the signature entry carries exactly 'protected' and 'signature'; got {sorted(entry)}"
    )
    signature = b64url_decode(entry["signature"])
    return entry["protected"], document["payload"], signature


def resolve_provider(
    repo: Any,
    tenant_id: str,
    *,
    now: datetime,
    kid: str | None = None,
    purpose: str = REQUEST_SIGNING,
) -> Any:
    """Resolve a SigningProvider through production (row -> ref -> PEM -> tripwire)."""
    from src.core.signing.provider import _resolve_signing_provider

    return _resolve_signing_provider(repo, tenant_id=tenant_id, purpose=purpose, now=now, kid=kid)


# ---------------------------------------------------------------------------
# B1 verifier seams (promoted from tests/integration/test_request_signature_middleware.py)
# ---------------------------------------------------------------------------


@contextmanager
def declared_posture(*, tenant_id: str = SIGNING_TENANT_ID, **declaration: Any) -> Iterator[None]:
    """Store *declaration* as *tenant_id*'s REAL ``request_signing`` declaration.

    Takes the schema's own property names (``supported``,
    ``covers_content_digest``, ``required_for``, ``supported_for``) and writes them
    onto ``tenants.capability_declarations``
    through the repository, exactly as an operator would. Production then does all
    the rest for real: ``CapabilityDeclarations.from_tenant`` parses and
    relation-checks the document, ``posture_for_tenant`` reads it,
    ``bucket_for`` applies precedence, and ``to_verifier_capability`` projects it.

    #1291 D1 is what made this possible: ``request_signing`` left
    ``_UNBACKED_BLOCKS``, so ``request_signing_is_declarable()`` is True on its own
    and there is a DB path for the declaration to travel. Until then this helper
    substituted BOTH ``posture_for_tenant`` and that predicate, and B3's green
    therefore said only "GIVEN a posture, the checklist behaves" — nothing about
    where the posture came from, which is B3 design step 12's obligation 1 and is
    what this rewrite discharges. There is no ``patch`` left in it.

    ``identity.brand_json_url`` is written alongside the posture and is DERIVED from
    ``src.core.agent_identity``, never a literal: any non-empty bucket fires the
    pinned ``required_when`` trigger, and the capabilities read path additionally
    cross-checks a declared pointer against the served one. That is why
    :func:`tests.harness.signing_capability.attach_agent_url` gives the tenant a
    DOTTED ``virtual_host`` — on ``localhost`` the derived pointer is ``http://``
    and the pin's ``^https://`` would (correctly) refuse the whole declaration.

    Restores the previous stored value on exit, so a suite that declares different
    postures across tests does not inherit the last one.
    """
    previous = _declare(tenant_id, declaration)
    try:
        yield
    finally:
        _restore_declarations(tenant_id, previous)


def posture_declaration_document(tenant: Any, declaration: dict[str, Any]) -> dict[str, Any]:
    """The whole ``capability_declarations`` document a declared posture needs.

    ``identity.brand_json_url`` travels WITH the posture and is DERIVED from
    ``src.core.agent_identity``, never a literal: any non-empty bucket fires the
    pinned ``required_when`` trigger, and the capabilities read path cross-checks a
    declared pointer against the served one, so a posture written without it is
    refused whole — and the suite then grades the refusal path while reading like it
    graded the declared one.

    Stated here rather than inside :func:`_declare` because the e2e path cannot use
    that writer: a ``TenantConfigUoW`` write from the runner opens its own engine
    against the runner's ``DATABASE_URL`` and is empirically NOT visible to the live
    server's read (measured in ``test_request_signature_required_e2e``), so an e2e
    caller writes the same document through its live-DB session. One document shape,
    two writers — never two shapes.
    """
    from src.core.agent_identity import brand_json_url

    return {
        "request_signing": declaration,
        "identity": {"brand_json_url": brand_json_url(tenant)},
    }


def _declare(tenant_id: str, declaration: dict[str, Any]) -> dict[str, Any] | None:
    """Write the posture + derived identity onto the tenant; return what was there."""
    from src.core.database.repositories.uow import TenantConfigUoW

    with TenantConfigUoW(tenant_id) as uow:
        assert uow.tenant_config is not None
        tenant = uow.tenant_config.get_tenant()
        assert tenant is not None, (
            f"declared_posture needs tenant {tenant_id!r} to exist before a declaration can be stored "
            "on it — seed it (env.setup_default_data() / TenantFactory) first"
        )
        previous = tenant.capability_declarations
        tenant.capability_declarations = posture_declaration_document(tenant, declaration)
        return previous


def _restore_declarations(tenant_id: str, previous: dict[str, Any] | None) -> None:
    """Put the tenant's declaration document back the way the test found it."""
    from src.core.database.repositories.uow import TenantConfigUoW

    with TenantConfigUoW(tenant_id) as uow:
        assert uow.tenant_config is not None
        tenant = uow.tenant_config.get_tenant()
        if tenant is not None:
            tenant.capability_declarations = previous


# ---------------------------------------------------------------------------
# Tier-3 brand authorization (#1291 hksr) — NO PRODUCTION SEAM ON THIS ARCHITECTURE
# ---------------------------------------------------------------------------
#
# These four build the SDK's brand-authorization objects and reach nothing in ``src``.
# On the old architecture they were seeded into the verifier middleware's
# ``_BRAND_AUTHZ_RESOLVER_CACHE``, which made them a substitute for a production
# decision. That cache does not exist here: ``_resolution_for``
# (``src/core/signing/verifier.py``) delegates the whole counterparty walk to the SDK's
# ``resolve_agent`` and holds no authorization seam, so NOTHING IN ``src`` CONSULTS A
# RESOLVER A TEST CAN SUPPLY.
#
# They are kept because they are usable on their own terms — a test may drive the SDK's
# real ``BrandJsonAuthorizationResolver`` over a seeded transport and grade ITS binding
# logic. They must not be presented as configuring production: a caller that seeds one
# and then asserts on a request outcome is asserting on a resolver nothing read.


class _AlwaysAuthorizedBrandResolver:
    """A Tier-3 double that authorizes any agent unconditionally (#1291 hksr).

    For suites that repoint a counterparty's ``brand_json_url`` at a host chosen
    for an UNRELATED reason — e.g. A5 revocation-issuer testing, which reuses the
    field to steer where the revocation list is fetched from, sometimes to a
    deliberately SSRF-blocked or unresolvable host that is not a real registrable
    domain. The real :func:`brand_authz_resolver` would refuse those via the SDK's
    own ``registrable_domain`` validation regardless of mocking the fetch, which
    is not what those suites grade. Reserved for suites that are not themselves
    testing Tier-3 binding logic; use :func:`brand_authz_resolver` for those.
    """

    async def check(
        self,
        *,
        agent_url: str,
        brand_domain: str,
        agent_type: Any = None,
        brand_id: str | None = None,
    ) -> Any:
        from adcp.signing.brand_authz import BrandAuthorizationResult

        return BrandAuthorizationResult(True, reason="etld1_match", matched_agent_url=agent_url)


def always_authorized_brand_resolver() -> Any:
    """Build a Tier-3 double that authorizes unconditionally. See :class:`_AlwaysAuthorizedBrandResolver`."""
    return _AlwaysAuthorizedBrandResolver()


def brand_authz_resolver(brand_json_url: str, brand_json: dict[str, Any]) -> Any:
    """The SDK's REAL ``BrandJsonAuthorizationResolver`` over an in-process fetch.

    Real in every way that decides the outcome (#1291 hksr, Tier 3): the resolver
    does its own fetch, body cap, parse, ``agents[]`` walk, byte-equal URL match,
    eTLD+1 binding and ``authorized_operators[]`` delegation. Only the socket is
    replaced, by the SDK's OWN documented ``_client_factory`` seam — the same seam
    ``tests/e2e/_signing_e2e.py``'s ``seeded_capabilities_factory`` uses for hop 1.
    Substituting the resolver itself would make an assertion against it a mock
    asserting on itself; substituting the transport leaves every line of the
    binding logic under test.
    """
    from adcp.signing.brand_authz import BrandJsonAuthorizationResolver

    return BrandJsonAuthorizationResolver(brand_json_url, _client_factory=json_seeded_client_factory(brand_json))


async def walk_discovery_to_jwks(client: Any, identity: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """The buyer's discovery chain, walked from the SERVED documents only.

    ``identity`` (from the served capabilities) -> ``brand_json_url`` -> brand.json
    -> the ``agents[]`` entry whose url BYTE-EQUALS the agent card's interface url
    -> ``jwks_uri`` -> JWKS. Every hop reads its next address out of the previous
    document; the JWKS URL is never written down by the caller, which is the whole
    point — a test that names it proves nothing about discovery.

    Step 7 runs through the SDK's own ``check_key_origin_consistency`` rather than
    being re-implemented: it is the check a real verifier performs, and its absence
    is what "delete the key_origins emission -> red" bites on.

    Returns ``(jwks, resolved_jwks_uri)``. Callers keep their OWN assertions about
    what the JWKS should contain — the two original copies differed there (one
    demands exactly one key, the other grades the document member by member), and
    fusing those would be the mistake DRY is invoked to prevent. What is shared is
    the WALK (salesagent-z6nr.36).
    """
    from adcp.signing import check_key_origin_consistency
    from adcp.signing.errors import SignatureVerificationError

    advertised_origin = (identity.get("key_origins") or {}).get("request_signing")
    assert advertised_origin, (
        "once the tenant owns a publishable key, the served document must advertise "
        f"identity.key_origins.request_signing, or no counterparty can locate our keys. Served: {identity!r}"
    )

    brand_response = await client.get(identity["brand_json_url"])
    assert brand_response.status_code == 200, (
        f"the trust root the served document points at must resolve over TLS at "
        f"{identity['brand_json_url']!r}; got HTTP {brand_response.status_code}"
    )
    brand = brand_response.json()

    card = (await client.get("/.well-known/agent-card.json")).json()
    agent_url = card["supportedInterfaces"][0]["url"]
    matching = [entry for entry in brand["agents"] if entry.get("type") == "sales" and entry["url"] == agent_url]
    assert len(matching) == 1, (
        "the served brand.json must carry exactly one sales agents[] entry whose url byte-equals the agent "
        f"card's interface URL {agent_url!r} — that is the match the discovery algorithm performs; served "
        f"{[entry['url'] for entry in brand['agents']]}"
    )
    resolved_jwks_uri = matching[0]["jwks_uri"]

    try:
        check_key_origin_consistency(
            jwks_uri=resolved_jwks_uri, key_origins=identity.get("key_origins"), purpose="request_signing"
        )
    except SignatureVerificationError as exc:
        raise AssertionError(
            "the JWKS the served trust root resolves to must satisfy the verifier's key-origin consistency "
            f"check against the served identity.key_origins; declared {advertised_origin!r}, resolved "
            f"{resolved_jwks_uri!r} — {exc}"
        ) from exc

    jwks_response = await client.get(resolved_jwks_uri)
    assert jwks_response.status_code == 200, (
        f"the advertised JWKS must resolve over TLS at {resolved_jwks_uri!r}; got HTTP {jwks_response.status_code}"
    )
    return jwks_response.json(), resolved_jwks_uri


def json_seeded_client_factory(body: dict[str, Any]):
    """An ``httpx.AsyncClient`` factory that serves *body* for EVERY request.

    The SDK resolvers take a ``_client_factory``/``factory`` seam and use the
    result as an async context manager, so a ``MockTransport`` client is a drop-in
    with no monkeypatching of the resolver itself — which matters, because
    substituting the resolver would make an assertion against it a mock asserting
    on itself, while substituting the TRANSPORT leaves every line of the binding
    logic under test.

    One implementation for both the integration and e2e sides: these were
    byte-identical closures in two files (salesagent-og9k.10).

    A POST is answered over MCP rather than with the bare document. The two
    resolvers this seeds read their hop differently: ``BrandJsonAuthorizationResolver``
    fetches brand.json with a ``GET``, while ``async_resolve_agent``'s hop 1 opens
    an MCP ``ClientSession`` and calls ``get_adcp_capabilities`` (AdCP 3.1.1
    ``L1/security.mdx``:1142 — the declared transport, never a raw ``GET``). Handing
    the capabilities document straight back to the JSON-RPC parser fails it with
    ``Failed to parse JSON response`` and the walk reports
    ``capabilities_unreachable`` — a transport verdict for a seed that arrived
    intact. ``mcp_capabilities_post`` answers the handshake and wraps *body* as the
    tool result; the GET branch is unchanged, so the brand.json seam is untouched.
    """
    import httpx

    # Backwards from the usual direction, deliberately: the other caller of this
    # framing is the ``counterparty-origin`` compose service, which runs on a bare
    # python image and CANNOT import ``tests.helpers``. So the shared code lives on
    # the stdlib-only side of that wall and this side reaches across.
    from tests.e2e._stdlib_json_http import mcp_capabilities_post

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method != "POST":
            return httpx.Response(200, json=body)
        status, payload = mcp_capabilities_post(request.content, {"get_adcp_capabilities": body})
        if payload is None:
            return httpx.Response(status)
        return httpx.Response(status, json=payload)

    def factory(_url: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(respond))

    return factory


def authorizing_brand_json(agent_url: str) -> dict[str, Any]:
    """A minimal brand.json listing *agent_url* as a buying agent — the ordinary case.

    What :func:`counterparty_key` seeds by default: a legitimate counterparty whose
    brand actually lists it, so every signing suite that predates Tier 3 (#1291
    hksr) and does not care about brand authorization keeps passing without
    learning about it. Tests that DO grade Tier 3 override the same cache entry
    (see ``tests/integration/test_request_signature_discovery.py``'s
    ``_brand_authorization``).
    """
    return {
        # DERIVED from the pin, not the literal "v1" this carried (#1757): production
        # serves .../schemas/3.1.1/brand.json, so a v1 literal here meant the fixture and
        # the deployment DISAGREED ABOUT THE SPEC VERSION ON THE WIRE — invisible to the
        # key-set pin, which only grades that "$schema" is present.
        "$schema": f"https://adcontextprotocol.org/schemas/{get_adcp_spec_version()}/brand.json",
        "name": "Test Brand",
        "agents": [{"type": "buying", "url": agent_url}],
    }


@contextmanager
def seeded_cache_entry(cache: dict[str, Any], key: str, value: Any) -> Iterator[None]:
    """Set ``cache[key] = value``, restoring whatever was there before on exit.

    The one shape behind every Tier-3 (#1291 hksr) resolver-cache seed across the
    signing suites — save what was there, overwrite, restore-or-pop on the way
    out — used by :func:`counterparty_key` here, ``_counterparty_at``
    (``tests/integration/test_request_signature_revocation.py``) and
    ``_brand_authorization`` (``tests/integration/test_request_signature_discovery.py``).
    """
    previous = cache.get(key)
    cache[key] = value
    try:
        yield
    finally:
        if previous is None:
            cache.pop(key, None)
        else:
            cache[key] = previous


@contextmanager
def counterparty_key(
    jwks: dict[str, Any],
    *,
    agent_url: str = COUNTERPARTY_AGENT_URL,
) -> Iterator[None]:
    """Seed the whole ``AgentResolution`` for *agent_url* into the verifier's cache.

    The keyword argument defaults to the shared counterparty
    (:data:`COUNTERPARTY_AGENT_URL`) that every signing suite signs as; pass it only
    when a test needs a SECOND counterparty, which is the thing the default makes
    visible at the call site.

    The verifier keys its resolution cache on the counterparty's ``agent_url``
    (read from the Principal row — security.mdx forbids taking it from a header, a
    body field or any self-assertion), and the cached object carries the ``jwks``
    the checklist resolves keys from. Seeding the resolution is what lets these tests
    run the REAL verifier against real keys without a live counterparty — nothing
    about the outcome is faked.

    Built via ``build_pinned_resolution`` — the SAME production constructor a
    test counterparty's accepted JWKS uses — rather than a second inline
    ``AgentResolution(...)`` here, so this fixture and the pinned path can never
    drift into two different resolution shapes.

    A resolution seeded here lands in the SAME ``AGENT_RESOLUTION_CACHE`` a real
    brand.json walk populates, so ``_resolution_for`` tags it ``source="walk"``
    and the verifier runs against it exactly as it would in production.

    NO TIER-3 RESOLVER IS SEEDED. This used to also populate a
    ``_BRAND_AUTHZ_RESOLVER_CACHE`` so that brand-authorization (#1291 hksr) ran over
    a seeded counterparty. That cache does not exist on this architecture:
    :func:`~src.core.signing.verifier._resolution_for` delegates the whole walk to the
    SDK's ``resolve_agent`` and holds no authorization seam of its own, so there is no
    production object to seed. Seeding a name that no longer exists is what this
    resolution refuses to do — a helper that pokes a cache nothing reads makes every
    caller LOOK like it configured Tier 3 while configuring nothing.
    """
    from src.core.signing.verifier import AGENT_RESOLUTION_CACHE, build_pinned_resolution

    resolution = build_pinned_resolution(agent_url, jwks)
    with seeded_cache_entry(AGENT_RESOLUTION_CACHE, agent_url, resolution):
        yield


@contextmanager
def signing_config(**overrides: Any) -> Iterator[Any]:
    """Substitute the agent-level ``SigningSettings``, keeping every other field.

    :func:`~src.core.signing.verifier.verify_inbound_signature` reads
    ``get_settings().signing`` fresh on every request, so replacing what that call
    returns is what reaches ``_run_verifier``. Built by CONSTRUCTION rather than
    ``model_copy``, so an override naming a field that does not exist fails loudly
    instead of attaching a stray attribute — which is also what makes a red test for a
    not-yet-existing field fail for its own reason.

    Swapped at the module GLOBAL (``src.core.config._settings``) rather than by
    assigning ``settings.signing``. ``Settings`` is a FROZEN dataclass on this
    architecture: ``patch.object(settings, "signing", ...)`` raises
    ``FrozenInstanceError`` on the way in — and, worse, again on the way out while
    unwinding, so the original exception is masked. ``dataclasses.replace`` builds the
    whole settings object with one field substituted, which is the supported way to do
    this and keeps every other field identical by construction.

    The name check is EXPLICIT rather than left to Pydantic. ``SigningSettings`` is a
    ``BaseSettings`` declaring ``extra="ignore"`` (it has to: the process environment
    carries names no model owns), so construction SILENTLY DROPS an unknown keyword.
    Without this, ``signing_config(verifer_enabled=False)`` would yield the unmodified
    settings and every assertion under it would grade the default posture while
    reading as though it graded an overridden one.
    """
    from src.core.config import SigningSettings, get_settings

    unknown = set(overrides) - set(SigningSettings.model_fields)
    if unknown:
        raise ValueError(
            f"signing_config() got {sorted(unknown)}, which SigningSettings does not declare. "
            f"Known fields: {sorted(SigningSettings.model_fields)}. Refusing rather than "
            "ignoring them (extra='ignore'), which would silently yield the default settings."
        )

    settings = get_settings()
    replaced = SigningSettings(**{**settings.signing.model_dump(), **overrides})
    with patch("src.core.config._settings", dataclasses.replace(settings, signing=replaced)):
        yield replaced


#: Reserved key under which :func:`verifier_spy` records what the real verifier
#: RETURNED. Not a kwarg name — chosen so it cannot collide with one.
VERIFIER_RESULT = "__verifier_result__"

#: The negative-path twin of :data:`VERIFIER_RESULT`: the ``SignatureVerificationError``
#: the real verifier RAISED, recorded and then re-raised unchanged.
#:
#: Needed because ``(code, step)`` is a PAIR and only the code reaches the metric.
#: ``request_signature_header_malformed`` is raised at five different checklist steps
#: (``adcp/signing/verifier.py`` :197/:203/:213/:390 at step 1, :245/:251/:407/:414 at
#: step 2, :230 at 5, :317 at 6, :325 at 8), and the whole malformed-signature rule
#: turns on step 1 versus the rest. A test that reads only
#: ``tests.helpers.metrics.samples_with(FAILED_METRIC, code=...)`` therefore cannot tell the step-1 pre-check
#: family from a step-2 checklist failure on a well-formed header, and a row claiming
#: to grade one of them would silently be graded by the other.
VERIFIER_ERROR = "__verifier_error__"


@contextmanager
def verifier_spy() -> Iterator[list[dict[str, Any]]]:
    """Record every ``verify_request_signature`` call, delegating to the real one.

    Pure observation: the SDK verifier still runs and still decides. Recording the
    kwargs is what proves WHICH bytes were verified — and what makes a positive
    conformance vector non-vacuous, since "non-4xx" is equally true of a verifier
    that skipped the path entirely.

    The patched attribute is called inside a worker thread (the boundary runs
    ``_resolve_identity`` — and therefore ``verify_inbound_signature`` — off the loop);
    ``list.append`` is atomic under the GIL, so the recording list is safe as-is.

    Patched on ``src.core.signing.verifier``, which imports the SDK entry point by NAME
    at module scope (``verifier.py`` :100) and calls it through that module global in
    ``_run_verifier``. Patching ``adcp.signing.verifier`` instead would not be seen.
    """
    from src.core.signing import verifier as mw

    calls: list[dict[str, Any]] = []
    real = mw.verify_request_signature

    def _recording(**kwargs: Any) -> Any:
        record = dict(kwargs)
        calls.append(record)
        try:
            result = real(**kwargs)
        except BaseException as exc:  # noqa: BLE001 - recorded and re-raised unchanged
            # The RAISED exception under a reserved key. Recorded for EVERY exception
            # type, not just ``SignatureVerificationError``: narrowing here would make
            # a wrong-exception-type regression look like "the verifier never raised".
            record[VERIFIER_ERROR] = exc
            raise
        # The RESULT under a reserved key, so a caller can assert the returned
        # ``VerifiedSigner.key_id`` — the only positive-path observable that
        # distinguishes "the verifier accepted this signature" from "the boundary
        # never looked". Absent when the verifier raised, which is itself the signal.
        record[VERIFIER_RESULT] = result
        return result

    with patch.object(mw, "verify_request_signature", _recording):
        yield calls


def rejection_code(response: Any) -> str | None:
    """The verifier's error code OFF THE WIRE, or None if it did not reject.

    The 401 carries ``WWW-Authenticate: Signature error="<code>"`` — the SDK's
    ``unauthorized_response_headers`` and the only wire signal that distinguishes a
    verifier rejection from a route-level 401. Asserting ``status_code == 401``
    alone is satisfied by auth middleware rejecting first, which is why every
    negative case reads this instead.

    Accepts anything with ``.status_code`` and ``.headers`` — an httpx response or
    a :class:`tests.helpers.asgi_wire.WireResponse`.
    """
    if response.status_code != 401:
        return None
    challenge = response.headers.get("WWW-Authenticate") or response.headers.get("www-authenticate") or ""
    if not challenge.startswith("Signature "):
        return None
    _, _, remainder = challenge.partition('error="')
    return remainder.rstrip('"') or None


@lru_cache(maxsize=1)
def request_signature_codes() -> frozenset[str]:
    """Every request-family code the verifier can name in a challenge.

    Read off the SAME source production reads — ``SignatureErrorCode``
    (``src/core/errors/signature_codes.py``), the enum whose 28 members ARE the
    taxonomy the boundary resolves a refusal through — never re-listed here: a local
    copy of the vocabulary cannot fail when the vocabulary changes, and a grader
    holding its own copy of the thing under test is the defect this epic already
    found once. This grader needs the request-family vocabulary because a
    signature challenge names one of those codes specifically; nothing in ``src`` does,
    because production treats every code alike and reads the family off
    ``CodeEntry.group`` where it matters.

    That module is the merge-correct source, and it is STRICTLY better than the
    ``REQUEST_TO_WEBHOOK_CODE`` re-export this read before: production builds its
    ``_TAXONOMY`` as the SDK's 27 rows PLUS the ``request_target_uri_malformed`` row
    the SDK omits at ``adcp==6.6.0``, so the one-row correction below is no longer
    something this helper has to know about separately. The members are ``StrEnum``,
    so the returned set compares equal to the wire strings.

    A PREFIX SCAN OF ``adcp.signing.errors`` IS SUCH A COPY, and it was what stood
    here. It is a SECOND derivation of the same vocabulary, and it returns a
    SMALLER answer: the verifier also emits ``request_target_uri_malformed``
    through ``reject_malformed_target`` (``src/core/signing/canonical.py``, called
    from ``src/core/signing/verifier.py``), and that name carries no
    ``REQUEST_SIGNATURE_`` prefix, so the scan cannot see it. Measured, the enum's
    member set is EXACTLY the scan's 27 codes plus that one. The consequence was not
    cosmetic: ``TransportResult.assert_signature_challenge``
    (``tests/harness/transport.py``) refuses an unknown code UP FRONT, before it
    reads the wire at all, so the harness vetoed a code production sends and no
    scenario could grade that refusal.

    The webhook family (``webhook_signature_*``) is still deliberately excluded —
    it is the same shape on a different surface, and a request-signature assertion
    passing for a webhook code would grade the wrong direction. The enum's MEMBERS
    are the request family; the webhook translations are the taxonomy's values and
    are not returned.
    """
    from src.core.errors.signature_codes import SignatureErrorCode

    return frozenset(SignatureErrorCode)


#: One Prometheus text-format sample line: ``name{a="1",b="2"} 3.0`` (labels optional).
_SCRAPED_SAMPLE_RE = re.compile(
    r"^(?P<name>[a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(?P<labels>[^}]*)\})?[ \t]+(?P<value>[^ \t]+)[ \t]*$"
)

#: One ``name="value"`` pair inside a sample's label set, with backslash escapes intact.
_SCRAPED_LABEL_RE = re.compile(r'(?P<name>[a-zA-Z_][a-zA-Z0-9_]*)="(?P<value>(?:[^"\\]|\\.)*)"')

#: The three escapes the Prometheus text exposition format defines for a label value.
_SCRAPED_UNESCAPES = (("\\\\", "\\"), ('\\"', '"'), ("\\n", "\n"))


def scraped_counter_samples(text: str, sample_name: str, **labels: str) -> dict[tuple[tuple[str, str], ...], float]:
    """Samples named *sample_name* in SCRAPED Prometheus text, filtered to a label superset.

    The cross-container analogue of :func:`tests.helpers.metrics.samples_with`, and deliberately NOT folded
    into it. :func:`tests.helpers.metrics.counter_samples` collects ``prometheus_client.REGISTRY`` inside THIS
    process; this parses the ``text/plain`` exposition a test scraped over TLS from
    another container's ``GET /metrics``. Same vocabulary, genuinely different operation
    — the CLAUDE.md DRY carve-out — and an e2e module cannot reach the in-process
    registry at all: the counter it needs was incremented in the server container.

    One definition rather than a parse open-coded in the e2e module, for the same reason
    :func:`rejection_code` exists: a reader that mis-handles the label escaping or the
    ``# HELP``/``# TYPE`` lines reports a delta of zero, which looks exactly like "the
    mechanism did not run" — the failure this whole grading exists to tell apart.

    Returns the same shape as :func:`tests.helpers.metrics.counter_samples` (label tuple -> value) so a caller
    can sum, compare or diff two scrape windows without learning a second vocabulary.
    """
    wanted = labels.items()
    out: dict[tuple[tuple[str, str], ...], float] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = _SCRAPED_SAMPLE_RE.match(line)
        if match is None or match.group("name") != sample_name:
            continue
        sample_labels = {
            pair.group("name"): _unescape_label_value(pair.group("value"))
            for pair in _SCRAPED_LABEL_RE.finditer(match.group("labels") or "")
        }
        if not wanted <= sample_labels.items():
            continue
        out[tuple(sorted(sample_labels.items()))] = float(match.group("value"))
    return out


#: Flask's admin app is mounted at ``/`` as well as ``/admin`` (``src/app.py``), in the
#: same process as the app under test, and the route carries no ``@require_auth``.
METRICS_PATH = "/metrics"


def scraped_verified_count(base_url: str, key_id: str, *, when: str = "now") -> float:
    """This key's ``adcp_request_signature_verified_total`` total, scraped off a LIVE stack.

    The out-of-process oracle for "the verifier ran and ACCEPTED this signature", and
    the only one available across a container boundary: the in-process legs read this
    same counter off the registry they share with production, which the live
    server's verifier — running in another container — does not touch.
    ``record_signature_verified`` has ONE call site in ``src/``
    (``src/core/signing/verifier.py`` :391), on the branch reached only after the
    verifier returns a ``VerifiedSigner``, so a non-zero total for a per-capability ``keyid``
    (``signing_capability.unique_run_id``) is a claim about THIS env's requests rather
    than about the server's cumulative session.

    The two guards live in :func:`assert_metrics_scrape` and the fetch in
    :func:`scraped_metrics_text`: an unreachable endpoint and an empty exposition both FAIL
    there rather than reaching this sum as a vacuous 0.

    One definition of the SCRAPE GUARDS, shared with the e2e accepted-leg reader through
    :func:`assert_metrics_scrape`. The fetch and the label filter are deliberately NOT
    shared: that reader goes through a TLS front with an async client, and it sums the
    ``{operation, keyid}`` series rather than this function's ``{keyid}``. Stating which
    half is shared matters — an earlier version of this docstring claimed the whole
    function had one definition while a second one existed.
    """
    return sum(
        scraped_counter_samples(scraped_metrics_text(base_url, when=when), VERIFIED_METRIC, keyid=key_id).values()
    )


def assert_metrics_scrape(*, status_code: int, text: str, when: str) -> str:
    """*text* is a real Prometheus scrape, or a loud failure naming *when*.

    THE ONE DEFINITION of what makes a scrape valid. Both guards are load-bearing rather
    than defensive: a non-200 and an empty exposition each yield "no samples", which reads
    exactly like "the mechanism did not run" — the one thing this grading exists to tell
    apart. They FAIL, naming when the scrape was taken, instead of returning a vacuous 0.

    Callers differ in HOW they fetch — sync ``httpx.get`` from the runner, async through a
    TLS front inside the compose network — and that difference is real. What they must not
    differ on is what counts as a scrape, so the predicate lives here and the fetch does
    not. Keyword-only because ``(200, text)`` and ``(text, 200)`` are both plausible at a
    call site and nothing type-checks this file: ``make quality-ci`` runs mypy over ``src/``
    alone. There is no ``path`` parameter for the same reason — both fetchers append
    :data:`METRICS_PATH`, so a caller that could NAME a path would be able to name one
    nothing fetched, and the message would describe a request that never happened.
    """
    assert status_code == 200, (
        f"the {when} metrics scrape must reach the Prometheus endpoint; GET {METRICS_PATH} returned HTTP "
        f"{status_code}. A 404 means the route is shadowed or a tenant virtual_host swallowed it. "
        f"STOP and fix the scrape rather than falling back to the other assertions — they do not "
        f"grade the same thing. Body: {text[:300]!r}"
    )
    assert "# HELP" in text, (
        f"the {when} metrics scrape returned HTTP 200 but no Prometheus exposition text, so a zero "
        f"count would mean nothing. Body: {text[:300]!r}"
    )
    return text


def scraped_metrics_text(base_url: str, *, when: str = "now") -> str:
    """The live stack's Prometheus exposition text, fetched from the runner.

    The sync fetch. :func:`scraped_metrics_text_async` is the sibling for callers already
    holding an ``httpx.AsyncClient`` wired through the TLS front; both delegate their
    validity check to :func:`assert_metrics_scrape`, which is the one thing they must agree
    on.
    """
    import httpx

    response = httpx.get(f"{base_url}{METRICS_PATH}", timeout=30)
    return assert_metrics_scrape(status_code=response.status_code, text=response.text, when=when)


async def scraped_metrics_text_async(client: Any, *, when: str = "now") -> str:
    """The same text, fetched through a caller's already-wired async client.

    Exists because the e2e accepted-leg test must reach ``/metrics`` through the TLS front
    with a ``Host`` matching a tenant ``virtual_host`` — a route that is not proven until
    it runs, and one the sync fetch above cannot take.
    """
    response = await client.get(METRICS_PATH)
    return assert_metrics_scrape(status_code=response.status_code, text=response.text, when=when)


def _unescape_label_value(value: str) -> str:
    """Undo the Prometheus text format's label-value escaping."""
    for escaped, literal in _SCRAPED_UNESCAPES:
        value = value.replace(escaped, literal)
    return value


# ---------------------------------------------------------------------------
# Declaration and request construction (promoted alongside the constants above)
# ---------------------------------------------------------------------------


def unsupported() -> dict[str, Any]:
    """The default posture: the ``none`` bucket for every operation.

    Promoted out of ``tests/integration/test_request_signature_middleware.py``
    (salesagent-nx8jp.9) so ``BaseTestEnv.declare_request_signing(bucket=...)``
    can reach it: ``tests/unit/test_architecture_no_cross_test_module_imports.py``
    makes a ``test_*.py`` module unimportable, so a realization stranded in one is
    reachable only by copying it — which is how ``_NARROWED_NONE`` came to exist
    twice. Same promotion :func:`signed_probe` went through, for the same reason.
    """
    return {"supported": False}


def narrowed_none() -> dict[str, Any]:
    """``supported: true``, narrowed so the surface under test lands in ``none``.

    The OTHER half of the ``none`` bucket, and the one every caller exists to
    separate from :func:`unsupported`. Both bucket the operation under test as
    ``none``, and ``bucket_for`` cannot tell them apart afterwards — but the
    declarations differ on ``supported``, which is the field the spec's pre-check
    obligation is scoped by: the signed-requests storyboard gates all 28 negative
    vectors on ``request_signing.supported: true`` alone, so a seller advertising
    ``supported: false`` is outside the rule while a seller advertising
    ``supported: true`` is inside it however narrowly it declared its buckets.

    Naming ``create_media_buy`` (a real operation on another route) rather than
    leaving ``supported_for`` absent is what does the narrowing: a NULL
    ``supported_for`` means "verify wherever signatures appear"
    (``src/core/signing/posture.py`` ``_bucket_for``), i.e. ``supported``, not
    ``none``. Callers whose surface under test IS ``create_media_buy`` must narrow
    to some other real operation instead of reusing this one.
    """
    return bucketed_declaration("supported", "create_media_buy")


def bucketed_declaration(bucket: str, *operations: str) -> dict[str, Any]:
    """A ``request_signing`` declaration putting *operations* in exactly one bucket.

    ``required_for`` entries must also appear in ``supported_for``
    (``get-adcp-capabilities-response.json`` x-adcp-validation: "an operation
    can't be required without being supported"), so the required declaration lists
    both — which is also what makes the precedence rule
    ``required_for > supported_for`` load-bearing rather than decorative.

    Naming the operations EXPLICITLY (rather than leaving a bucket unnarrowed) is
    what puts every other operation in the ``none`` bucket, and so what keeps the
    controls in the suites that use this meaningful.
    """
    declaration: dict[str, Any] = {"supported": True, "supported_for": list(operations)}
    if bucket == "required":
        declaration["required_for"] = list(operations)
    elif bucket != "supported":
        raise ValueError(f"unknown bucket {bucket!r}")
    return declaration


def keypair_for(kid: str) -> tuple[Any, dict[str, Any]]:
    """Fresh Ed25519 request-signing material for *kid*: (private_key, public JWKS)."""
    from adcp.signing import generate_signing_keypair, load_private_key_pem

    pem, public_jwk = generate_signing_keypair(alg="ed25519", kid=kid, purpose=REQUEST_SIGNING)
    return load_private_key_pem(pem), {"keys": [public_jwk]}


def seed_principal(env: Any, *, agent_url: str | None = COUNTERPARTY_AGENT_URL) -> str:
    """Create the shared tenant + a Principal carrying *agent_url*; return its token.

    ``Principal.agent_url`` (nullable ``String(500)``) is the onboarding record,
    and the only legitimate source for the counterparty's agent URL. Pass
    ``agent_url=None`` to grade what the verifier does when onboarding never
    recorded one.

    *env* is the live :class:`~tests.harness._base.BareIntegrationEnv`: it is not
    read here, but the factories below write through the session that entering the
    env bound to them, so taking it as an argument is what pins the ordering.

    Distinct from :func:`tests.harness.signing_capability.attach_agent_url`, and
    both are needed. That one is for an env that SIGNS: it reuses the env's OWN
    tenant/principal (owner decision D3) so the signer's identity is the env's.
    This one seeds the shared unsigned-suite rows named by
    :data:`SIGNING_TENANT_ID` / :data:`SIGNING_PRINCIPAL_ID`, which the four
    ``tests/integration/test_request_signature_*`` / ``test_signing_conformance_*``
    modules address directly and which no env creates for them.
    """
    from tests.factories import PrincipalFactory, TenantFactory
    from tests.factories.principal import plaintext_token_for

    tenant = TenantFactory(tenant_id=SIGNING_TENANT_ID, virtual_host=SIGNING_AGENT_HOST)
    PrincipalFactory(
        tenant=tenant,
        principal_id=SIGNING_PRINCIPAL_ID,
        agent_url=agent_url,
    )
    # The PLAINTEXT token, from the one producer that mints it. #1721 replaced the
    # ``access_token`` column with ``token_hash``, so the row no longer carries a readable
    # credential to hand back -- ``PrincipalFactory`` hashes exactly this value, which is
    # what makes the token returned here the one that authenticates as this principal.
    return plaintext_token_for(SIGNING_PRINCIPAL_ID)


#: Both signature headers present, neither parseable — the malformed-signature
#: shape. security.mdx :1226/:1271 make this the case that blocks the bearer
#: fallback regardless of bucket, and it is checklist STEP 1, which is what makes
#: it the right probe for any test asserting that an EARLIER step outranks a later
#: one. ``_strict_header_precheck`` deliberately does not pre-empt an unparseable
#: ``Signature-Input`` (``negative/011``/``024`` are the SDK's to code), so this
#: shape reaches the SDK and is refused there.
MALFORMED_SIGNATURE_HEADERS = {
    "Signature-Input": "sig1=this-is-not-an-rfc8941-inner-list",
    "Signature": "sig1=:AAAA:",
}

#: What a harness leg can put on the wire in place of a correct signature.
#:
#: ``False`` sends no signature headers at all and ``True`` sends a real RFC 9421
#: signature over the exact bytes sent. The two strings are FAILURE realizations, and
#: they are two rather than one because the verifier's own phase boundary is drawn
#: between them (``_handle_rejection``, ``src/core/signing/verifier.py``):
#:
#: * ``"malformed"`` — :data:`MALFORMED_SIGNATURE_HEADERS`, a step-1 PRE-CHECK failure
#:   that rejects in EVERY bucket, the narrowed ``none`` included (security.mdx
#:   :1226/:1271);
#: * ``"tampered"`` — a cryptographically real signature over a DIFFERENT rendering of
#:   the same request, so the verifier reaches ``request_signature_digest_mismatch`` on
#:   its merits inside the checklist, which the narrowed ``none`` bucket waves through.
#:
#: Collapsing the two would make the (code, step) predicate lane .1 turns on
#: unrepresentable from a scenario.
#:
#: * ``"unknown_key"`` — a real signature over the exact bytes sent, under a ``keyid`` the
#:   counterparty's trust root does not publish, so the verifier answers
#:   ``request_signature_key_unknown`` at its key lookup;
#: * ``"wrong_key"`` — a signature over the exact bytes sent, under the published ``keyid``, by a
#:   private key other than the published one: ``request_signature_invalid``.
#:
#: ``"extra_label"`` is a CORRECT signature with one more label in front of it: the
#: ``True`` realization, then :func:`prepend_unverified_label`. security.mdx L1209 makes
#: the verifier process exactly one label and ignore the rest, so the extra label must
#: change nothing — including which counterparty the keyid selects.
SIGNATURE_REALIZATIONS: tuple[Any, ...] = (
    False,
    True,
    "malformed",
    "tampered",
    "unknown_key",
    "wrong_key",
    "extra_label",
)

#: The type every seam that carries a realization is annotated with.
SignatureRealization = bool | Literal["malformed", "tampered", "unknown_key", "wrong_key", "extra_label"]

#: The keyid of the label :func:`prepend_unverified_label` adds. No Given onboards it and
#: no JWKS publishes it, so a verifier that took the counterparty from this label would
#: resolve no key.
UNONBOARDED_KID = "unonboarded-request-signing-key"


def prepend_unverified_label(headers: dict[str, str]) -> dict[str, str]:
    """*headers* with a second label, ``sig2``, ahead of ``sig1`` in both signature headers.

    Shaped after ``positive/004-multiple-signature-labels``: its own ``created``,
    ``expires``, nonce, ``alg`` and ``tag``, and a well-formed ``sf-binary`` signature that
    verifies nothing. Its keyid is :data:`UNONBOARDED_KID`. It goes FIRST, so a verifier
    reading the first label in header order reads this one; the label the checklist
    verifies is still ``sig1``, unchanged.
    """
    from uuid import uuid4

    from adcp.signing import DEFAULT_TAG

    signature_input = next(name for name in headers if name.lower() == "signature-input")
    signature = next(name for name in headers if name.lower() == "signature")
    created = int(time.time())
    label = (
        f'sig2=("@method" "@target-uri");created={created};expires={created + 300};'
        f'nonce="{uuid4().hex}";keyid="{UNONBOARDED_KID}";alg="ed25519";tag="{DEFAULT_TAG}"'
    )
    return {
        **headers,
        signature_input: f"{label}, {headers[signature_input]}",
        signature: f"sig2=:{'A' * 88}:, {headers[signature]}",
    }


def realization(signed: Any) -> SignatureRealization:
    """*signed*, refused unless it is one of :data:`SIGNATURE_REALIZATIONS`.

    A typo'd ``signed="malfromed"`` must RAISE, not silently sign correctly.
    Without this the widening from ``bool`` is a trapdoor: every consumer branches
    on the exact strings and falls through to the correct-signature arm for
    anything else, so the scenario would send a well-formed signature, be
    accepted, and grade the acceptance as if it had graded a refusal. That is the
    same failure the epic fixed at the settings boundary for
    ``counterparty_agent_type`` — an unrecognized value reaching a default arm
    instead of a raise.

    Identity comparison for the booleans on purpose: ``1`` and ``0`` are equal to
    ``True``/``False`` but are not realizations, and a caller that produced an int
    where a realization belongs has a bug worth surfacing.
    """
    if (
        signed is True
        or signed is False
        or signed in ("malformed", "tampered", "unknown_key", "wrong_key", "extra_label")
    ):
        return signed
    raise ValueError(
        f"signed={signed!r} is not a signature realization. Pass one of "
        f"{SIGNATURE_REALIZATIONS!r}: False (no signature headers), True (a real signature over "
        "the exact bytes sent), 'malformed' (unparseable headers — a step-1 pre-check failure), "
        "'tampered' (a real signature over a different body — a checklist digest mismatch), "
        "'unknown_key' (a real signature under a keyid nobody publishes), "
        "'wrong_key' (a signature its published key does not verify), "
        "or 'extra_label' (a real signature with an unverified label ahead of it). "
        "Refusing rather than falling through to a correct signature, which would make a "
        "scenario grading a refusal pass on an acceptance."
    )


def tampered_signing_body(raw: bytes) -> bytes:
    """The body to SIGN so that sending *raw* is a checklist digest mismatch.

    Generalized out of ``TestShadowModeLadder._tampered_signed_request``
    (salesagent-nx8jp.9), which hardcoded one request document. The caller signs
    over what this returns and sends its OWN bytes, so ``Signature-Input`` and
    ``Signature`` stay WELL-FORMED and the signature is cryptographically real:
    the verifier gets past step 1 on its merits and fails at
    ``request_signature_digest_mismatch`` inside the checklist. That is what makes
    it a checklist failure rather than a header rejection — the distinction the
    (code, step) predicate in ``_handle_rejection`` turns on, and the reason the
    narrowed ``none`` bucket waves this one through and not ``"malformed"``.

    A TRAILING SPACE rather than an edited field: ``content-digest`` covers the raw
    bytes, so any byte-level difference produces the mismatch, and appending one
    keeps the mutation independent of what the caller's document happens to
    contain (the hardcoded version could only tamper with a body it had written
    itself).

    PER-TRANSPORT LIMIT, stated rather than worked around: a BODYLESS request
    (``body=None`` — the e2e ``GET /api/v1/capabilities`` leg) has nothing to
    mutate, so this refuses instead of returning something that would sign and
    send identical bytes and be ACCEPTED. A tampered realization is not
    expressible on a bodyless surface; dispatch it on a body-carrying one.
    """
    if not raw:
        raise ValueError(
            "signed='tampered' needs a request BODY to mutate: the tamper is a "
            "content-digest mismatch, and a bodyless request (body=None — e.g. the e2e "
            "bodyless GET on /api/v1/capabilities) has no bytes to differ in. Signing and "
            "sending identical zero bytes would be ACCEPTED, so a scenario grading a "
            "digest mismatch would pass on an acceptance. Dispatch the tampered "
            "realization on a body-carrying surface, or use signed='malformed', which "
            "needs no body."
        )
    return raw + b" "


def request_headers(
    token: str | None,
    extra: dict[str, str] | None = None,
    *,
    origin: str = WIRE_ORIGIN,
    tenant_header: str | None = None,
) -> dict[str, str]:
    """Wire headers: the ``Host`` of *origin* + optional bearer + whatever the test adds.

    The ``Host`` is *origin*'s authority because that is what names the tenant: a signed
    request is routed by its ``Host`` alone, and an unsigned one sent beside it must differ
    from it by the signature and nothing else. *tenant_header* adds ``x-adcp-tenant`` beside
    that ``Host``, for the one case that grades the header: a signed request whose ``Host``
    names no tenant and whose header does.
    """
    import httpx

    headers = credential_headers(
        token=token,
        host=httpx.URL(origin).netloc.decode(),
        tenant=tenant_header,
        host_resolves_nothing=tenant_header is not None,
    )
    if extra:
        headers.update(extra)
    return headers


def buyer_signing_profile_version() -> str:
    """The signing profile version every test-side signer sends.

    DERIVED from the pin, never declared — the same rule production follows in
    ``src.core.signing.algorithms.request_signing_profile``, which is where the seller's
    own two halves read it (the signer held this expression inline until
    ``salesagent-8qela.1`` moved it, because the verifier was not reading it at all).
    Deliberately a SECOND function and not a call into that one: this is the BUYER's
    choice of profile, and a test-side signer has to be able to sign under a profile the
    seller does not speak. adcp 9 made ``signing_profile_version`` a
    required keyword of ``sign_request``, and the SDK helper's own docstring says a
    caller "must derive this from trusted endpoint configuration, never an unbound
    request-body field". ``get_adcp_spec_version()`` is the installed wheel reporting
    the version it implements, so it moves on its own at the next pin bump; a literal
    here would quietly sign under a stale profile instead.

    One function rather than the expression at each call site: the buyer signer in
    this module and the replay-store integration test both need it, and a second
    copy is a second thing to forget at the next bump.
    """
    from adcp.signing import signing_profile_for_adcp_version

    return signing_profile_for_adcp_version(get_adcp_spec_version())


def sign_wire_request(
    private_key: Any,
    *,
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes,
    key_id: str = COUNTERPARTY_KID,
) -> dict[str, str]:
    """Sign *body* over the WIRE bytes, covering ``content-digest``."""
    from adcp.signing import sign_request

    signed = sign_request(
        method=method,
        url=url,
        headers=headers,
        body=body,
        private_key=private_key,
        key_id=key_id,
        alg="ed25519",
        cover_content_digest=True,
        signing_profile_version=buyer_signing_profile_version(),
    )
    return signed.as_dict()


def signed_headers(
    private_key: Any,
    token: str | None,
    *,
    method: str,
    path: str,
    body: bytes = b"",
    extra: dict[str, str] | None = None,
    key_id: str = COUNTERPARTY_KID,
    origin: str = WIRE_ORIGIN,
    tenant_header: str | None = None,
) -> dict[str, str]:
    """The full header set for one signed request to *path* at *origin*.

    Merges the wire headers a signed request carries anyway (the ``Host``, bearer,
    whatever the case needs) with the signature over exactly those headers and *body*
    — the ordering the signature depends on, since the base covers ``content-digest``
    and the headers the signer chose to sign. Every signing suite built this merge by
    hand, and a copy that signs a URL or a header set slightly different from the one
    it then sends fails as ``request_signature_invalid``, i.e. looks like a verifier
    bug. One construction, so that cannot happen in only one of them.

    Signed FRESH per call: ``sign_request`` mints a new nonce each time, so two
    requests in one test do not collide in A4's replay store.

    *origin* defaults to :data:`WIRE_ORIGIN`, the in-process ASGI client's origin, so
    every existing caller signs byte-identical bytes. An e2e caller passes the REAL TLS
    origin **including the port**: ``_target_uri``
    (``src/core/signing/capture.py``) rebuilds the authority from
    the ``Host`` header nginx forwards verbatim and the scheme from
    ``X-Forwarded-Proto``, so a signature over a portless authority covers a different
    ``@target-uri`` than the one the verifier reconstructs and is refused as
    ``request_signature_invalid`` — a fixture bug wearing a verifier bug's clothes.
    Widened here rather than by inlining :func:`sign_wire_request` at the e2e call site
    for the reason this function's own docstring gives: a second copy of the merge that
    signs a slightly different URL looks like a verifier bug.

    The ``Host`` sent is *origin*'s authority (:func:`request_headers`), so the request
    names the tenant served at *origin* and the ``@authority`` the capture reads is the one
    signed. *tenant_header* is :func:`request_headers`'.
    """
    base = request_headers(token, extra, origin=origin, tenant_header=tenant_header)
    return {
        **base,
        **sign_wire_request(
            private_key,
            method=method,
            url=f"{origin}{path}",
            headers=base,
            body=body,
            key_id=key_id,
        ),
    }


def signed_probe(
    private_key: Any,
    token: str,
    *,
    key_id: str = COUNTERPARTY_KID,
    request_id: str = "registry-probe",
) -> tuple[dict[str, str], bytes]:
    """A well-formed signed POST to the bodyless AdCP surface, and its wire bytes.

    Real Ed25519 over the real wire bytes under :data:`COUNTERPARTY_KID`, so every
    checklist step up to key resolution passes on its merits. That is what makes the
    outcome attributable to WHICH resolution path supplied the key — or to which
    discovery failure was mapped — rather than to anything about the signature itself.

    Promoted out of ``tests/integration/test_request_signature_middleware.py`` when
    the discovery-code suite needed the identical probe: a name whose home is a
    ``test_*.py`` module has no importable home at all
    (``tests/unit/test_architecture_no_cross_test_module_imports.py``), and a second
    inline copy is the duplication class the DRY invariant exists to stop. Both
    suites must send the SAME bytes, or "the signature verified on its merits" means
    something different in each of them.

    *key_id* is the ONE knob a caller grading a checklist step BEFORE key resolution
    needs: an over-long value reaches ``adcp/signing/verifier.py:245`` at step 2 with
    everything ahead of it — parse, label, params, tag, alg, window, components —
    still passing on its merits. *request_id* names the probe in the echoed body so a
    caller can read its own receipt back off the response.
    """
    body = json.dumps({"context": {"request_id": request_id}}).encode()
    headers = signed_headers(
        private_key,
        token,
        method="POST",
        path=CAPABILITIES_ADCP_PATH,
        body=body,
        extra={"Content-Type": "application/json"},
        key_id=key_id,
    )
    return headers, body


def signed_create_media_buy(
    private_key: Any,
    token: str | None,
    *,
    key_id: str = COUNTERPARTY_KID,
    origin: str = WIRE_ORIGIN,
) -> tuple[dict[str, str], bytes]:
    """A signed POST to the spend-committing route, and the exact bytes sent.

    The body is signed byte-for-byte as it goes on the wire, ``content-digest`` covered,
    and it is a body ``create_media_buy`` ACCEPTS. The signature is read inside
    ``_resolve_identity``, which ``invoke_tool`` reaches only AFTER ``validated_request``
    has parsed the payload (``serve``, ``src/core/tools/_boundary.py``), so a body the DTO
    refuses is answered INVALID_REQUEST with the verifier never called.

    The payload comes from ``CreateMediaBuyRequestFactory``, the one owner of "a
    conformant create_media_buy payload". It is imported here rather than at module level
    because ``tests/factories/signing.py`` imports from this module.

    *key_id* and *origin* are :func:`signed_headers`'.
    """
    from tests.factories.request import CreateMediaBuyRequestFactory

    body = json.dumps(CreateMediaBuyRequestFactory.payload()).encode()
    headers = signed_headers(
        private_key,
        token,
        method="POST",
        path=REWRITTEN_ADCP_PATH,
        body=body,
        extra={"Content-Type": "application/json"},
        key_id=key_id,
        origin=origin,
    )
    return headers, body


def verify_as_conformant_receiver(signed: CapturedWebhook, jwks: dict[str, Any]) -> Any:
    """Run the SDK's verifier over *signed* the way the PINNED spec defines it.

    *signed* is one outbound POST as the receiving socket saw it — the ``url`` a
    receiver reconstructs from its own wire, the headers it received, the bytes it
    read. Three graders need exactly this call: the C2 proof-of-control challenge
    (in-process, ``tests/integration/test_notification_proof_challenge.py``), the
    E2E-3 delivery webhook (``tests/e2e/test_webhook_signature_e2e.py``), and the
    BR-UC-004 9421 sibling scenario (``tests/bdd/steps/domain/uc004_delivery.py``,
    #1291 z6nr.31). One definition, here — a verifier that drifted between them would
    let one surface be graded more weakly than the other.

    ``verify_webhook_signature`` is the SDK's webhook entry point and it is the right
    machinery — the whole checklist, the tag pin, the required components, the digest
    policy, the alg allowlist, the step-6 component precheck, and the request->webhook
    error retag. It is called here through the request verifier plus the SAME two
    private helpers ``verify_webhook_signature`` itself calls
    (``adcp.signing.webhook_verifier._precheck_webhook_has_required_components``,
    ``._retag_to_webhook``) rather than a hand-copied reimplementation, because the SDK
    diverges from the pin on exactly ONE value and ``WebhookVerifyOptions`` gives no way
    to override it:

    security.mdx @ v3.1.1 :1426 — *"Webhooks are signed with the agent's ``adcp_use:
    "request-signing"`` key; there is no separate webhook key purpose. Domain separation
    between requests and webhooks is carried by the signature ``tag`` … not by the key
    purpose."* Its required-JWK table pins ``adcp_use`` to ``"request-signing"``, :955
    repeats it ("webhooks do not need their own purpose"), and :1438 makes
    ``"webhook-signing"`` DEPRECATED — verifiers "MUST still accept it for backward
    compatibility", while "new signers SHOULD publish and sign with ``"request-signing"``
    keys only". Step 8 (:1478) and the taxonomy row (:1560) both say the accept-set is
    exactly ``{"request-signing", "webhook-signing"}`` — never a single value in either
    direction.

    The SDK inverts that: ``verify_webhook_signature`` builds its options with
    ``expected_adcp_use=ADCP_USE_WEBHOOK``, so it accepts ONLY the deprecated value and
    REJECTS the one the spec mandates for new signers
    (``webhook_signature_key_purpose_invalid``). Filed upstream:
    https://github.com/adcontextprotocol/adcp-client-python/issues/1018 (FIXME(#1291)).
    The divergence itself is also pinned locally by
    ``TestChallengeIsSignedAndVerifiable.test_the_sdk_webhook_verifier_diverges_from_the_pin``
    so it becomes a loud failure the moment the SDK is fixed and this substitution can go;
    the accept-SET breadth graded here (``tests/unit/test_conformant_receiver_key_purpose.py``)
    is a SEPARATE, longer-lived obligation that outlives that fix — the spec's requirement,
    not a note about the SDK's bug.

    Verifying with the accept-set is therefore what a CONFORMANT receiver does: attempt
    ``"request-signing"`` first (:1426's canonical value); on a refusal caused SPECIFICALLY
    by the ``adcp_use`` mismatch, retry ONCE with ``"webhook-signing"``. Any other step-8
    refusal (``use``, ``key_ops``, or algorithm) is reported as itself, never blurred into
    a purpose complaint by a retry that re-runs the whole check under a second purpose —
    the SDK's ``_check_key_purpose`` gives no code finer than
    ``request_signature_key_purpose_invalid`` for any of its four conditions, so the
    ``"adcp_use"`` substring in the exception's own message is the only signal available to
    tell them apart.

    Everything except the widened accept-set is copied from the SDK's own construction, so
    this cannot drift into a weaker check than the SDK performs.

    Nothing here reaches into ``src``: the decision is made by SDK code over the wire
    bytes and a JWKS document, which is what lets an e2e caller claim its VERIFY path
    holds no production import.
    """
    from adcp.signing.constants import ADCP_USE_REQUEST, ADCP_USE_WEBHOOK
    from adcp.signing.errors import SignatureVerificationError
    from adcp.signing.jwks import StaticJwksResolver
    from adcp.signing.verifier import VerifierCapability, VerifyOptions, verify_request_signature
    from adcp.signing.webhook_signer import WEBHOOK_TAG as _TAG
    from adcp.signing.webhook_verifier import _precheck_webhook_has_required_components, _retag_to_webhook

    headers = dict(signed.headers)
    _precheck_webhook_has_required_components(headers)

    # The accept-SET, stated once, in one attempt. This was a two-attempt retry --
    # ``request-signing`` first, then ``webhook-signing`` on an ``adcp_use`` refusal --
    # because adcp-client-python#1018 pinned the webhook verifier's expected purpose to
    # the deprecated value alone and ``VerifyOptions`` exposed no way to widen it. #1018
    # landed (CLOSED 2026-08-16) and ``VerifyOptions`` now carries
    # ``accepted_adcp_uses``, so the spec's set is expressible directly: step 8 (:1478)
    # and the taxonomy row (:1560) both make the accept-set exactly
    # ``{request-signing, webhook-signing}``, which is now what we hand the verifier
    # instead of simulating it by trying one value and then the other.
    #
    # STILL the request verifier, NOT ``verify_webhook_signature``, and that is a
    # deliberate hold rather than leftover scaffolding. That route forces
    # ``signing_profile_version="3.1"`` ("the rc.4 webhook-v1 corpus retains legacy
    # Base64URL signatures"), while this seller derives its signing profile from the pin
    # (``request_signer`` -> ``signing_profile_for_adcp_version``), which is 3.2 at the
    # current pin. Whether those two can meet is unsettled -- forcing 3.1 here broke
    # ``test_emitted_challenge_verifies_against_the_published_jwks`` in a module run and
    # not in isolation, so the result is order-dependent and the question is open, not
    # answered. Switching routes on an unproven profile change would trade a verified
    # call for an unverified one.
    try:
        return verify_request_signature(
            method="POST",
            url=signed.url,
            headers=headers,
            body=signed.content,
            options=VerifyOptions(
                now=time.time(),
                capability=VerifierCapability(
                    supported=True, covers_content_digest="required", required_for=frozenset({"webhook"})
                ),
                operation="webhook",
                # The SDK's own resolver over OUR published document: a JwksResolver maps a
                # keyid to ONE JWK, so handing it the whole JWKS wrapper would have the
                # verifier read `use` off the envelope and fail for a reason that is the
                # test's, not production's.
                jwks_resolver=StaticJwksResolver(jwks),
                expected_tag=_TAG,
                accepted_adcp_uses=frozenset({ADCP_USE_REQUEST, ADCP_USE_WEBHOOK}),
            ),
        )
    except SignatureVerificationError as exc:
        # The webhook taxonomy, not the request one. Calling the request verifier means
        # refusals arrive as ``request_signature_*``; a conformant webhook receiver
        # reports ``webhook_signature_*``, which is what the callers grade.
        raise _retag_to_webhook(exc) from exc


def just_after_provisioning() -> datetime:
    """An instant safely inside the activity window of a key provisioned just now.

    ``provision_signing_key`` stamps ``not_before`` from the wall clock, so a
    fixed literal instant would sit outside the window and make window-sensitive
    resolution fail for reasons that have nothing to do with the behavior tested.
    """
    return datetime.now(UTC) + timedelta(minutes=1)
