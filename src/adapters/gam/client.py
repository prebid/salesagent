"""
Google Ad Manager Client Manager

Handles GAM API client initialization, management, and service access.
Provides centralized access to GAM API services with health checking.
"""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, Protocol

from googleads import ad_manager, oauth2

from src.core.exceptions import AdCPConfigurationError
from src.core.operator_errors import UpstreamFailure, safe_error_message

from .auth import GAMAuthManager
from .settings import Settings
from .utils.error_handler import GAM_CALL_ERRORS as _GAM_CALL_ERRORS
from .utils.error_handler import map_gam_exception, quota_retrying_client
from .utils.health_check import GAMHealthChecker, HealthCheckResult, HealthStatus

logger = logging.getLogger(__name__)


class GAMCallFailed(UpstreamFailure):
    """A GAM call made for an operator failed: GAM refused it, or GAM could not be reached.

    Raised in place of the vendor's exception. Its one detail is the sentence the fault
    was logged under, which ends with the reference that finds it in the log.
    """

    MESSAGE = "The call to Google Ad Manager failed"


@contextmanager
def _operator_call(call: str) -> Iterator[None]:
    """Run the GAM *call* for an operator: a vendor failure is logged once and raised as :class:`GAMCallFailed`."""
    try:
        yield
    except _GAM_CALL_ERRORS as fault:
        context = f"GAM {call} failed"
        raise GAMCallFailed(context, details=(safe_error_message(fault, context),)) from fault


def signed_in_client(
    credentials: oauth2.GoogleRefreshableOAuth2Client, network_code: str | None = None
) -> ad_manager.AdManagerClient:
    """GAM's client for *credentials* (:func:`.auth.sign_in`), on *network_code*, or on no network yet.

    The one construction of googleads' client. With no network code the client can only ask which
    networks the credentials reach (:func:`accessible_networks`), as the admin app's network
    detection and connection test do before the operator has chosen one.
    """
    return ad_manager.AdManagerClient(credentials, "Prebid Sales Agent", network_code=network_code)


def safe_get(obj, key, default=None):
    """Get value from dict or zeep SOAP object.

    GAM API returns zeep objects which support bracket notation (obj["key"])
    but not .get() method. This helper handles both dict and zeep objects.
    """
    if hasattr(obj, "get"):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _network_summary(network) -> dict[str, Any]:
    """The fields of a GAM ``Network`` the connection test reports (GAM's camelCase names)."""
    return {
        "id": network["id"],
        "displayName": network["displayName"],
        "networkCode": network["networkCode"],
        "currencyCode": safe_get(network, "currencyCode", "USD"),
        "secondaryCurrencyCodes": safe_get(network, "secondaryCurrencyCodes") or [],
        "timeZone": safe_get(network, "timeZone"),
    }


def accessible_networks(client: ad_manager.AdManagerClient, auth_method: str) -> list[dict[str, Any]]:
    """The networks *client*'s credentials reach; raises :class:`GAMCallFailed` when GAM fails.

    A service account has its network code set already, so it asks for the current network.
    OAuth asks for all networks, and falls back to the current one when this API version
    has no ``getAllNetworks``.
    """
    if auth_method != "service_account":
        with _operator_call("network lookup"):
            try:
                all_networks = client.GetService("NetworkService").getAllNetworks()
            except AttributeError:
                logger.info("getAllNetworks not available, falling back to getCurrentNetwork")
            else:
                logger.info(f"getAllNetworks() returned {len(all_networks or [])} networks")
                return [_network_summary(network) for network in all_networks or []]
    return [current_network(client)]


def current_network(client: ad_manager.AdManagerClient) -> dict[str, Any]:
    """The network *client*'s network code names, summarized as :func:`accessible_networks` reports it.

    Raises :class:`GAMCallFailed` when GAM fails.
    """
    with _operator_call("current network lookup"):
        network = client.GetService("NetworkService").getCurrentNetwork()
    logger.info(f"getCurrentNetwork() returned: {network}")
    return _network_summary(network)


class GAMUser(Protocol):
    """What the admin app reads of the GAM ``User`` googleads answers: a zeep object, read by attribute."""

    id: int
    name: str
    email: str


def current_network_user(client: ad_manager.AdManagerClient) -> GAMUser:
    """The GAM user *client*'s credentials act as, on its network; raises :class:`GAMCallFailed` when GAM fails."""
    with _operator_call("current user lookup"):
        return client.GetService("UserService").getCurrentUser()


def current_network_time_zone(client: ad_manager.AdManagerClient) -> str:
    """The network's own time zone, the zone a line item's flight is written in.

    ``Network.timeZone`` is read-only in GAM: the zone the network delivers orders and
    reports in. A refused lookup is classified like any other GAM fault.
    """
    try:
        return client.GetService("NetworkService").getCurrentNetwork().timeZone
    except Exception as fault:
        raise map_gam_exception(fault) from fault


class GAMClientManager:
    """Manages GAM API client and service access."""

    def __init__(self, settings: Settings):
        """The client for the network *settings* name, signed in with their credential.

        Built only from GAM's typed settings: stored settings the factory read
        (``connection.settings_of(gam)``), or posted values validated by the same model (the
        connection test).

        Raises:
            AdCPConfigurationError: The settings name no network code (``field="network_code"``)
                or hold no credential (``field="authentication"``).
        """
        if not settings.network_code:
            raise AdCPConfigurationError(field="network_code")
        self.settings = settings
        self.network_code: str = settings.network_code
        self.auth_manager = GAMAuthManager(settings.auth)
        self._client: ad_manager.AdManagerClient | None = None
        self._health_checker: GAMHealthChecker | None = None

    @classmethod
    def for_seller(cls, tenant_id: str) -> "GAMClientManager":
        """The client manager of the seller *tenant_id*: its configured connection's GAM settings, signed in on use.

        The one way host code reaches a seller's GAM network for work GAM doesn't yet offer as an
        adapter operation (the orders sync, the inventory page's sync, reporting, targeting keys
        and values). The settings ride on the manager (``.settings``), so a caller needing one of
        them (the network's time zone) reads it here, not in a second read.

        Raises:
            TenantNotConfiguredError: The tenant has no ad server, or an unknown one.
            AdServerNotConfigured: Its ad server is not configured.
            AdServerOperationUnsupported: Its ad server is not GAM.
            StoredSettingsInvalid: Its stored settings do not validate.
        """
        # Call time: the factory imports the adapters, this module among them.
        from src.adapters import gam
        from src.core.adapter_factory import configured_ad_server

        return cls(configured_ad_server(tenant_id).settings_of(gam))

    @classmethod
    def for_settings(cls, settings: Settings) -> "GAMClientManager":
        """The client manager for GAM settings that are no seller's record, signed in on use.

        For a caller outside this package that holds settings of its own, such as the GAM test
        suite's network, built from its environment (``scripts/gam_prerequisites_check``).

        Raises:
            AdCPConfigurationError: The settings name no network code or hold no credential.
        """
        return cls(settings)

    def get_client(self) -> ad_manager.AdManagerClient:
        """Get or create the GAM API client.

        Returns:
            Initialized AdManagerClient instance

        Raises:
            ValueError: If network code is missing
            Exception: If client initialization fails
        """
        if self._client is None:
            self._client = quota_retrying_client(self._init_client())
        return self._client

    def _init_client(self) -> ad_manager.AdManagerClient:
        """Initialize the Ad Manager client.

        Returns:
            Initialized AdManagerClient

        Raises:
            ValueError: If configuration is invalid
            Exception: If client creation fails
        """
        if not self.network_code:
            raise AdCPConfigurationError()

        try:
            # Get credentials from auth manager
            credentials = self.auth_manager.get_credentials()

            ad_manager_client = signed_in_client(credentials, self.network_code)

            logger.info(
                f"GAM client initialized for network {self.network_code} using {self.auth_manager.get_auth_method()}"
            )
            return ad_manager_client

        except Exception as e:
            logger.error(f"Error initializing GAM client: {e}")
            raise

    def get_service(self, service_name: str):
        """Get a specific GAM API service.

        Args:
            service_name: Name of the service (e.g., 'OrderService', 'LineItemService')

        Returns:
            The GAM service, its calls retried while GAM refuses them for quota
        """
        return self.get_client().GetService(service_name)

    def get_statement_builder(self):
        """Get a StatementBuilder for GAM API queries.

        Returns:
            StatementBuilder instance
        """
        return ad_manager.StatementBuilder()

    def is_connected(self) -> bool:
        """Check if client is connected and working.

        Returns:
            True if client is connected, False otherwise
        """
        try:
            client = self.get_client()
            # Simple test call - get network info
            network_service = client.GetService("NetworkService")
            network_service.getCurrentNetwork()
            return True
        except Exception as e:
            logger.warning(f"GAM client connection test failed: {e}")
            return False

    def reset_client(self) -> None:
        """Reset the client connection (force re-initialization on next access)."""
        self._client = None
        logger.info("GAM client reset - will re-initialize on next access")

    def get_health_checker(self) -> GAMHealthChecker:
        """Get or create the health checker.

        Returns:
            GAMHealthChecker instance
        """
        if self._health_checker is None:
            self._health_checker = GAMHealthChecker(self.settings)
        return self._health_checker

    def check_health(
        self, advertiser_id: str | None = None, ad_unit_ids: list[str] | None = None
    ) -> tuple[HealthStatus, list[HealthCheckResult]]:
        """Run health checks for this GAM connection.

        Args:
            advertiser_id: Optional advertiser ID to check permissions for
            ad_unit_ids: Optional ad unit IDs to check access for

        Returns:
            Tuple of (overall_status, list_of_results)
        """
        health_checker = self.get_health_checker()
        return health_checker.run_all_checks(advertiser_id=advertiser_id, ad_unit_ids=ad_unit_ids)

    def get_health_status(self) -> dict[str, Any]:
        """Get a summary of the last health check.

        Returns:
            Health status summary dictionary
        """
        health_checker = self.get_health_checker()
        return health_checker.get_status_summary()

    def test_connection(self) -> HealthCheckResult:
        """Test basic connection and authentication.

        Returns:
            HealthCheckResult for the connection test
        """
        health_checker = self.get_health_checker()
        return health_checker.check_authentication()

    def test_permissions(self, advertiser_id: str) -> HealthCheckResult:
        """Test permissions for a specific advertiser.

        Args:
            advertiser_id: Advertiser ID to test permissions for

        Returns:
            HealthCheckResult for the permissions test
        """
        health_checker = self.get_health_checker()
        return health_checker.check_permissions(advertiser_id)
