"""
Google Ad Manager Client Manager

Handles GAM API client initialization, management, and service access.
Provides centralized access to GAM API services with health checking.
"""

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any, Protocol

from googleads import ad_manager

from src.core.exceptions import AdCPConfigurationError
from src.core.operator_errors import UpstreamFailure, safe_error_message

if TYPE_CHECKING:
    from src.core.database.models import AdapterConfig

from .auth import GAMAuthManager
from .utils.error_handler import GAM_CALL_ERRORS as _GAM_CALL_ERRORS
from .utils.error_handler import map_gam_exception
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


def network_advertisers(
    get_service: Callable[[str], Any], search_query: str | None = None, limit: int = 500, fetch_all: bool = False
) -> list[dict[str, Any]]:
    """Read advertisers from the authenticated GAM network, optionally paging past the first response."""
    try:
        service = get_service("CompanyService")
        statement = ad_manager.StatementBuilder()
        search = (search_query or "").strip()[:100]
        where = "type = :type"
        if search:
            where += " AND name LIKE :search"
            statement.WithBindVariable("search", f"%{search}%")
        statement.Where(where).WithBindVariable("type", "ADVERTISER")
        if not fetch_all:
            statement.Limit(min(limit, 500))
        advertisers: list[dict[str, Any]] = []
        while True:
            page = service.getCompaniesByStatement(statement.ToStatement())
            companies = getattr(page, "results", None)
            if not companies:
                break
            advertisers.extend(
                {"id": str(company.id), "name": company.name, "type": company.type} for company in companies
            )
            statement.offset += len(companies)
            if not fetch_all or statement.offset >= int(getattr(page, "totalResultSetSize", 0)):
                break
        return sorted(advertisers, key=lambda company: company["name"])
    except Exception:
        logger.exception("Error loading advertisers")
        return []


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

    def __init__(self, config: Mapping[str, Any], network_code: str):
        """Initialize client manager.

        Args:
            config: Authentication and client configuration
            network_code: GAM network code
        """
        self.config = config
        self.network_code = network_code
        self.auth_manager = GAMAuthManager(config)
        self._client: ad_manager.AdManagerClient | None = None
        self._health_checker: GAMHealthChecker | None = None

    @classmethod
    def for_adapter_config(cls, adapter_config: "AdapterConfig") -> "GAMClientManager":
        """The client manager for a tenant's stored GAM connection, OAuth or service account.

        The one way to build a GAM client from an ``AdapterConfig``: its credentials are
        chosen by ``build_gam_config_from_adapter``. Pass a config that
        ``AdapterConfigRepository.require_gam_config`` returned.
        """
        from src.adapters.gam import build_gam_config_from_adapter

        config = build_gam_config_from_adapter(adapter_config)
        return cls(config, config["network_code"])

    def get_client(self) -> ad_manager.AdManagerClient:
        """Get or create the GAM API client.

        Returns:
            Initialized AdManagerClient instance

        Raises:
            ValueError: If network code is missing
            Exception: If client initialization fails
        """
        if self._client is None:
            self._client = self._init_client()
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

            # Create AdManager client
            ad_manager_client = ad_manager.AdManagerClient(
                credentials, "Prebid Sales Agent", network_code=self.network_code
            )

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
            GAM service instance
        """
        client = self.get_client()
        return client.GetService(service_name)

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
            # Retain the validated document; network_code is a separate constructor input.
            self._health_checker = GAMHealthChecker(self.config, network_code=self.network_code)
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
