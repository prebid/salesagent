"""A GAM service-account credential carries its key's ``client_email``.

The settings page shows the email the publisher adds to its network, so every writer of a
key (the admin paste path and GCP auto-provisioning) stores it through
``ServiceAccount.for_key``, which reads the email from the key and refuses a key whose
``client_email`` could not fill it, by the rule ``validate_gam_config`` shows the operator.
"""

from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet

from src.adapters.gam.settings import ServiceAccount
from src.admin.blueprints.gam import validate_gam_config
from src.core.exceptions import AdCPConfigurationError
from src.core.operator_errors import InvalidFormInput
from tests.helpers.gam_credentials import service_account_key

CLIENT_EMAIL = "adcp-sales@example-project.iam.gserviceaccount.com"


@pytest.fixture(autouse=True)
def encryption_key(monkeypatch):
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())


def _key(**overrides) -> dict:
    return {**service_account_key(client_email=CLIENT_EMAIL), **overrides}


def test_storing_a_key_stores_its_client_email():
    credential = ServiceAccount.for_key(json.dumps(_key()))

    assert credential.client_email == CLIENT_EMAIL
    assert json.loads(credential.key_json.reveal()) == _key()


@pytest.mark.parametrize(
    "key",
    ['{"type": "service_account"}', '{"client_email": ""}', '{"client_email": "   "}', "[1]", "not json"],
)
def test_a_key_the_seller_cannot_sign_in_with_is_not_stored(key):
    # The one constructor of a stored key applies the form's rule (service_account_key_issue).
    with pytest.raises(AdCPConfigurationError):
        ServiceAccount.for_key(key)


def _service_account_form(document) -> dict:
    return {"auth_method": "service_account", "service_account_json": json.dumps(document)}


def test_a_complete_key_is_accepted():
    validate_gam_config(_service_account_form(_key()))


@pytest.mark.parametrize("client_email", ["", "   ", None, 5])
def test_a_key_with_an_empty_or_non_string_client_email_is_refused(client_email):
    with pytest.raises(InvalidFormInput) as refused:
        validate_gam_config(_service_account_form(_key(client_email=client_email)))

    assert [issue.field for issue in refused.value.issues] == ["service_account_json"]
    assert "client_email" in refused.value.issues[0].text


def test_a_client_email_longer_than_an_address_can_be_is_refused():
    # No email address is longer than 254 characters (RFC 5321): refuse it with a 400.
    long_email = "a" * 250 + "@ex.iam.gserviceaccount.com"
    with pytest.raises(InvalidFormInput) as refused:
        validate_gam_config(_service_account_form(_key(client_email=long_email)))

    assert [issue.field for issue in refused.value.issues] == ["service_account_json"]
    assert "client_email" in refused.value.issues[0].text


@pytest.mark.parametrize("document", [5, "x", [1]])
def test_a_key_that_is_not_a_json_object_is_refused(document):
    with pytest.raises(InvalidFormInput) as refused:
        validate_gam_config(_service_account_form(document))

    assert refused.value.issues[0].text == "Service account JSON must be a JSON object"
