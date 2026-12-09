"""The storyboard seed makes the runner's bearer principal verify the kit's signatures (#2875).

The conformance runner signs ordinary storyboard calls with ``test-ed25519-2026`` and still
sends its bearer (``test-kits/signed-requests-runner.yaml`` ``functional_dispatch``:
``preserve_transport_auth: true``). When a bearer resolves a principal, the verifier takes
that principal as the signer (security.mdx "agent_url derivation"), so the kit's keys have to
be on it. These tests sign a ``create_media_buy`` the way the runner does and hand it to the
real verifier with the principal the bearer resolves: refused ``request_signature_key_unknown``
before :func:`scripts.setup.storyboard_signing.trust_kit_at_bearer` runs, and verified as that
principal after it.

Integration rather than BDD: the subject is the seeded trust state the storyboard stack starts
from, which no buyer-visible scenario can set up. The whole ``seed()`` is not called because it
reads the pinned compliance bundle's test kits, which the integration job does not download.
"""

from __future__ import annotations

import json
import time
import uuid
from functools import partial
from typing import Any

import pytest

from tests.harness._base import BareIntegrationEnv
from tests.helpers.credentials import credential_headers
from tests.helpers.signing import declared_posture
from tests.helpers.signing_vectors import load_signing_keys

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

#: The key the runner signs ordinary storyboard calls with (``functional_dispatch.signing_keyid``).
KIT_KEYID = "test-ed25519-2026"


def _kit_private_key() -> Any:
    """``test-ed25519-2026``'s private key, from the published ``_private_d_for_test_only``."""
    import base64

    from cryptography.hazmat.primitives.asymmetric import ed25519

    jwk = next(key for key in load_signing_keys()["keys"] if key["kid"] == KIT_KEYID)
    secret = jwk["_private_d_for_test_only"]
    return ed25519.Ed25519PrivateKey.from_private_bytes(base64.urlsafe_b64decode(secret + "=" * (-len(secret) % 4)))


def _signed_create_media_buy(host: str, token: str) -> Any:
    """A ``create_media_buy`` POST signed with the kit key and carrying the bearer, as captured."""
    from adcp.signing import sign_request

    from src.core.signing.algorithms import request_signing_profile
    from src.core.signing.capture import HttpExchange

    url = f"https://{host}/mcp/"
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "create_media_buy", "arguments": {}}}
    ).encode()
    headers = {**credential_headers(token=token, host=host), "Content-Type": "application/json"}
    signature = sign_request(
        method="POST",
        url=url,
        headers=headers,
        body=body,
        private_key=_kit_private_key(),
        key_id=KIT_KEYID,
        alg="ed25519",
        cover_content_digest=True,
        nonce=uuid.uuid4().hex,
        created=int(time.time()),
        signing_profile_version=request_signing_profile(),
    ).as_dict()
    raw_headers = tuple((name.lower().encode(), value.encode()) for name, value in {**headers, **signature}.items())
    return HttpExchange(method="POST", url=url, raw_headers=raw_headers, body=body)


def _verify_as_bearer(tenant_id: str, host: str) -> Any:
    """Run the real verifier over a kit-signed request with the principal the bearer resolves."""
    from scripts.setup.seed_storyboard_tenant import STORYBOARD_TOKEN
    from src.core.auth_utils import get_principal_by_signing_keyid, get_principal_from_token
    from src.core.signing.capture import SignatureSubject
    from src.core.signing.verifier import verify_inbound_signature
    from src.core.tenant_context import TenantContext

    exchange = _signed_create_media_buy(host, STORYBOARD_TOKEN)
    principal = get_principal_from_token(STORYBOARD_TOKEN, tenant_id)
    assert principal is not None, "the runner's bearer resolves no principal in the storyboard tenant"
    return verify_inbound_signature(
        SignatureSubject(operation="create_media_buy", registers_credentials=False, exchange=exchange),
        headers=exchange.headers(),
        tenant=TenantContext.load(tenant_id),
        principal=principal,
        signer_by_keyid=partial(get_principal_by_signing_keyid, tenant_id=tenant_id),
    )


def _storyboard_posture() -> dict[str, Any]:
    """The ``request_signing`` declaration ``seed()`` writes, read off the same function."""
    from scripts.setup.storyboard_signing import declarations

    # ``declared_posture`` derives ``identity`` itself, so only the posture is passed on.
    return declarations("https://unused.example/.well-known/brand.json")["request_signing"]


def test_bearer_principal_without_kit_keys_refuses_the_kit_signature(integration_db) -> None:
    """The #2875 failure: before the seed, the bearer's principal resolves no key."""
    from scripts.setup.seed_storyboard_tenant import STORYBOARD_TOKEN
    from scripts.setup.storyboard_signing import STORYBOARD_VIRTUAL_HOST
    from src.core.credentials import hash_token
    from src.core.exceptions import AdCPRequestSignatureError
    from tests.factories import PrincipalFactory, TenantFactory

    with BareIntegrationEnv() as env:
        tenant = TenantFactory(virtual_host=STORYBOARD_VIRTUAL_HOST)
        PrincipalFactory(tenant=tenant, token_hash=hash_token(STORYBOARD_TOKEN))
        env.get_session()

        with declared_posture(tenant_id=tenant.tenant_id, **_storyboard_posture()):
            with pytest.raises(AdCPRequestSignatureError) as refusal:
                _verify_as_bearer(tenant.tenant_id, STORYBOARD_VIRTUAL_HOST)

        assert str(refusal.value.error_code) == "request_signature_key_unknown"


def test_seeded_bearer_principal_verifies_the_kit_signature(integration_db) -> None:
    """After ``trust_kit_at_bearer``, a kit-signed call with the bearer verifies as the bearer's principal."""
    from scripts.setup.seed_storyboard_tenant import STORYBOARD_TOKEN
    from scripts.setup.storyboard_signing import (
        BEARER_AGENT_URL,
        STORYBOARD_VIRTUAL_HOST,
        counterparty_jwks,
        trust_kit_at_bearer,
    )
    from src.core.credentials import hash_token
    from src.core.database.repositories.principal import PrincipalRepository
    from tests.factories import PrincipalFactory, TenantFactory

    with BareIntegrationEnv() as env:
        tenant = TenantFactory(virtual_host=STORYBOARD_VIRTUAL_HOST)
        bearer = PrincipalFactory(tenant=tenant, token_hash=hash_token(STORYBOARD_TOKEN))
        trust_kit_at_bearer(PrincipalRepository(env.get_session(), tenant.tenant_id), counterparty_jwks())
        env.get_session()  # commits what the seed wrote, for the verifier's own sessions

        with declared_posture(tenant_id=tenant.tenant_id, **_storyboard_posture()):
            verified = _verify_as_bearer(tenant.tenant_id, STORYBOARD_VIRTUAL_HOST)

        assert verified is not None, "the verifier accepted nothing: the call was not graded as signed"
        assert verified.principal_id == bearer.principal_id
        assert verified.agent_url == BEARER_AGENT_URL
