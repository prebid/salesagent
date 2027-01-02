"""
Google Ad Manager Authentication Manager

Handles OAuth credentials, service account authentication, and credential management
for Google Ad Manager API access.
"""

import logging

import google.oauth2.service_account
from googleads import oauth2

from src.adapters.gam.settings import Auth, OAuth
from src.core.exceptions import AdCPConfigurationError, AdCPSalesAgentError

logger = logging.getLogger(__name__)


class GAMAuthManager:
    """Builds the credentials GAM's client signs in with, from the stored credential."""

    def __init__(self, auth: Auth | None):
        """*auth* is ``gam.Settings.auth``: an OAuth refresh token or a service account's key.

        Raises:
            AdCPConfigurationError: The settings hold no credential.
        """
        if auth is None:
            raise AdCPConfigurationError(field="authentication")
        self.auth: Auth = auth

    def get_credentials(self):
        """The credentials object googleads' ``AdManagerClient`` takes.

        Decrypts the stored credential here, when the client is built.
        """
        try:
            if isinstance(self.auth, OAuth):
                return self._get_oauth_credentials(self.auth.refresh_token.reveal())
            return self._get_service_account_credentials(self.auth.key_json.reveal())
        except Exception as e:
            logger.error(f"Error creating GAM credentials: {e}")
            raise

    def _get_oauth_credentials(self, refresh_token: str):
        """OAuth credentials from the refresh token and this deployment's OAuth client."""
        try:
            from src.core.config import get_settings

            auth = get_settings().auth
            client_id = auth.gam_oauth_client_id
            client_secret = auth.gam_oauth_client_secret

        except AdCPSalesAgentError:
            # A typed error already names its own fault; flattening it here would
            # cost the buyer the code it earned.
            raise
        except Exception as e:
            raise AdCPConfigurationError(internal_detail=e) from e

        return oauth2.GoogleRefreshTokenClient(
            client_id=client_id, client_secret=client_secret, refresh_token=refresh_token
        )

    def _get_service_account_credentials(self, key_json: str):
        """Service-account credentials from the key document, wrapped for ``AdManagerClient``."""
        import json

        # A stored key google-auth cannot build credentials from is the seller's configuration, as
        # a key that is not JSON is: google-auth's MalformedError is a ValueError, and so is a
        # private key cryptography cannot load. A key stored before ServiceAccount.for_key checked
        # keys can be either.
        try:
            credentials = google.oauth2.service_account.Credentials.from_service_account_info(
                json.loads(key_json), scopes=["https://www.googleapis.com/auth/dfp"]
            )
        except ValueError as e:
            raise AdCPConfigurationError(internal_detail=e) from e
        logger.info("Using service account credentials from JSON string")
        return oauth2.GoogleCredentialsClient(credentials)

    def get_auth_method(self) -> str:
        """The credential's method: ``oauth`` or ``service_account``."""
        return self.auth.method


def sign_in(auth: Auth | None) -> oauth2.GoogleRefreshableOAuth2Client:
    """GAM's one sign-in: the credentials googleads' client takes for *auth* (:class:`GAMAuthManager`).

    For a caller outside this package that holds a credential and no adapter, such as the admin
    app's network detection and connection test.
    """
    return GAMAuthManager(auth).get_credentials()
