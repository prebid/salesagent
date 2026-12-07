"""A GAM connection test that connected stays a success when the optional resource fetch is refused.

Once the connection works, ``test_gam_connection`` builds the GAM adapter to fetch companies
and the current user. That fetch is optional. Building the adapter can refuse the
configuration with an ``AdCPSalesAgentError`` (``AdCPConfigurationError``), which escaped
the route and turned a connection test that had already succeeded into a generic 500. It is
answered as a success with a warning, the warning being the error's code-table sentence.

The view is called undecorated (``inspect.unwrap``): ``require_tenant_access`` and the audit
decorator read the database and grade nothing here. The refresh token is sent in the body,
so no stored one is read. Google's token exchange and GAM are stand-ins.
"""

from __future__ import annotations

import inspect
from unittest.mock import patch

from flask import Flask

from src.admin.blueprints import gam
from src.core.config import get_settings
from src.core.exceptions import AdCPConfigurationError

_GAM = "src.admin.blueprints.gam"


def test_a_refused_adapter_configuration_leaves_the_connection_test_a_success_with_a_warning():
    refused = AdCPConfigurationError()
    gam_auth = get_settings().auth
    app = Flask(__name__)
    with (
        patch.object(gam_auth, "gam_oauth_client_id", "unit-gam-oauth-client.apps.googleusercontent.com"),
        patch.object(gam_auth, "gam_oauth_client_secret", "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"),
        patch(f"{_GAM}.oauth2.GoogleRefreshTokenClient"),
        patch(f"{_GAM}.ad_manager.AdManagerClient"),
        patch(f"{_GAM}.accessible_networks", return_value=[{"networkCode": "12345678"}]),
        patch("src.adapters.google_ad_manager.GoogleAdManager", side_effect=refused),
        app.test_request_context(method="POST", json={"refresh_token": "1//valid-token"}),
    ):
        response = inspect.unwrap(gam.test_gam_connection)(tenant_id="t-gam")

    body = response.get_json()
    assert body["success"] is True
    assert body["networks"] == [{"networkCode": "12345678"}]
    assert body["warning"] == f"Connected but couldn't fetch all resources. {refused.message}"
