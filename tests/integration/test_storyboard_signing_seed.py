"""The storyboard seed makes the runner's bearer principal verify the kit's signatures (#2875).

The conformance runner signs ordinary storyboard calls with ``test-ed25519-2026`` and still
sends its bearer (``test-kits/signed-requests-runner.yaml`` ``functional_dispatch``:
``preserve_transport_auth: true``). When a bearer resolves a principal, the verifier takes
that principal as the signer (security.mdx "agent_url derivation"), so the kit's keys have to
be on it. These tests send a ``create_media_buy`` signed the way the runner signs it, bearer
included, to the storyboard tenant's Host over the REST wire: refused with the
``request_signature_key_unknown`` challenge before
:func:`scripts.setup.storyboard_signing.trust_kit_at_bearer` runs, and verified against the
bearer principal's seeded trust record after it.

Integration rather than BDD: the subject is the seeded trust state the storyboard stack starts
from, which no buyer-visible scenario sets up. The whole ``seed()`` is not called because it
reads the pinned compliance bundle's test kits, which the integration job does not download.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.factories.request import CreateMediaBuyRequestFactory
from tests.harness._base import BareIntegrationEnv
from tests.helpers.signing import (
    VERIFIER_RESULT,
    declared_posture,
    rejection_code,
    signed_headers,
    verifier_spy,
)
from tests.helpers.signing_vectors import kit_private_key

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

#: The key the runner signs ordinary storyboard calls with (``functional_dispatch.signing_keyid``).
KIT_KEYID = "test-ed25519-2026"

_CREATE_MEDIA_BUY_PATH = "/api/v1/media-buys"
_TENANT_ID = "storyboard"
_PRINCIPAL_ID = "storyboard-bearer"


def _storyboard_posture() -> dict[str, Any]:
    """The ``request_signing`` declaration ``seed()`` writes, read off the same function.

    ``declared_posture`` derives ``identity`` from the tenant itself, so only the posture
    block is passed on and the brand.json argument is never read.
    """
    from scripts.setup.storyboard_signing import declarations

    return declarations("")["request_signing"]


def _post_kit_signed_create(env: BareIntegrationEnv) -> Any:
    """POST a schema-valid ``create_media_buy`` signed with the kit key and carrying the bearer.

    Schema-valid because ``serve`` validates before the verifier runs: an invalid body is
    refused ``INVALID_REQUEST`` and the signature is never read.
    """
    from scripts.setup.seed_storyboard_tenant import STORYBOARD_TOKEN
    from scripts.setup.storyboard_signing import STORYBOARD_VIRTUAL_HOST

    body = json.dumps(CreateMediaBuyRequestFactory.payload()).encode()
    headers = signed_headers(
        kit_private_key(KIT_KEYID),
        STORYBOARD_TOKEN,
        method="POST",
        path=_CREATE_MEDIA_BUY_PATH,
        body=body,
        extra={"Content-Type": "application/json"},
        key_id=KIT_KEYID,
        origin=f"http://{STORYBOARD_VIRTUAL_HOST}",
    )
    return env.get_rest_client().post(_CREATE_MEDIA_BUY_PATH, content=body, headers=headers)


def _seed_storyboard_tenant_and_bearer() -> None:
    """The tenant at the runner's Host, and the principal its bearer token resolves."""
    from scripts.setup.seed_storyboard_tenant import STORYBOARD_TOKEN
    from scripts.setup.storyboard_signing import STORYBOARD_VIRTUAL_HOST
    from src.core.credentials import hash_token
    from tests.factories import PrincipalFactory, TenantFactory

    tenant = TenantFactory(tenant_id=_TENANT_ID, virtual_host=STORYBOARD_VIRTUAL_HOST)
    PrincipalFactory(tenant=tenant, principal_id=_PRINCIPAL_ID, token_hash=hash_token(STORYBOARD_TOKEN))


def test_bearer_principal_without_kit_keys_refuses_the_kit_signature(integration_db) -> None:
    """The #2875 failure: before the seed, the bearer's principal resolves no key."""
    with BareIntegrationEnv(tenant_id=_TENANT_ID, principal_id=_PRINCIPAL_ID) as env:
        _seed_storyboard_tenant_and_bearer()
        env.get_session()  # commits the factories' rows for the app's own sessions

        with declared_posture(tenant_id=_TENANT_ID, **_storyboard_posture()):
            response = _post_kit_signed_create(env)

        assert rejection_code(response) == "request_signature_key_unknown", (
            f'expected 401 + WWW-Authenticate: Signature error="request_signature_key_unknown"; got '
            f"status {response.status_code}, WWW-Authenticate={response.headers.get('WWW-Authenticate')!r}"
        )


def test_seeded_bearer_principal_verifies_the_kit_signature(integration_db) -> None:
    """After ``trust_kit_at_bearer``, the kit signature verifies against the bearer's record."""
    from scripts.setup.storyboard_signing import BEARER_AGENT_URL, counterparty_jwks, trust_kit_at_bearer
    from src.core.database.repositories.principal import PrincipalRepository

    with BareIntegrationEnv(tenant_id=_TENANT_ID, principal_id=_PRINCIPAL_ID) as env:
        _seed_storyboard_tenant_and_bearer()
        bearer_id = trust_kit_at_bearer(PrincipalRepository(env.get_session(), _TENANT_ID), counterparty_jwks())
        env.get_session()  # commits what the seed wrote, for the app's own sessions

        with declared_posture(tenant_id=_TENANT_ID, **_storyboard_posture()), verifier_spy() as calls:
            response = _post_kit_signed_create(env)

        assert bearer_id == _PRINCIPAL_ID
        assert rejection_code(response) is None, (
            f"the verifier refused the kit signature: status {response.status_code}, "
            f"WWW-Authenticate={response.headers.get('WWW-Authenticate')!r}"
        )
        verified = [call for call in calls if call.get(VERIFIER_RESULT) is not None]
        assert len(verified) == 1, f"expected one verified signature, the verifier ran {len(calls)} time(s)"
        assert verified[0][VERIFIER_RESULT].key_id == KIT_KEYID
        assert verified[0]["options"].agent_url == BEARER_AGENT_URL, (
            "the signature verified against a trust record other than the bearer principal's"
        )
