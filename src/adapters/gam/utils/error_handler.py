"""
Enhanced error handling for Google Ad Manager adapter.

This module classifies GAM API faults and retries the ones worth retrying.

It defines NO exception classes. A GAM fault is an AdCP error like any other:
``map_gam_exception`` sorts an upstream fault into the ``AdCP*Error`` the buyer
should receive, which is what mandates --
``building/operating/transport-errors.mdx`` Rule 1: "Translate upstream errors
into AdCP error codes. Do not pass through raw upstream errors ... The buyer
should never see error formats from systems it has no relationship with."

A previous version defined ``GAMError`` plus nine subclasses that mirrored the
AdCP hierarchy. Nothing converted them, no ``except GAMError`` existed outside
this module, and every GAM fault therefore reached the buyer as one collapsed
code with the diagnosis discarded.
"""

import logging
import random
import time
from collections.abc import Callable
from datetime import UTC, datetime
from functools import wraps
from typing import Any, TypeVar, cast

import zeep.exceptions
from google.auth.exceptions import GoogleAuthError
from googleads import ad_manager
from googleads.errors import GoogleAdsError, GoogleAdsServerFault

from src.core.config import get_settings
from src.core.exceptions import (
    AdCPAdapterResourceNotFoundError,
    AdCPAuthorizationError,
    AdCPConfigurationError,
    AdCPConflictError,
    AdCPInternalError,
    AdCPRateLimitError,
    AdCPSalesAgentError,
    AdCPServiceUnavailableError,
    AdCPValidationError,
)

# Configure logging
logger = logging.getLogger(__name__)

T = TypeVar("T")

#: What a googleads SOAP service call raises when GAM, or the way to it, fails: the
#: client turns a SOAP fault into ``GoogleAdsServerFault`` (a ``GoogleAdsError``), zeep
#: raises its own ``Error`` for a reply that is not SOAP, google-auth raises
#: ``GoogleAuthError`` when the credentials cannot be refreshed, and the transport's
#: ``requests.RequestException`` is an ``OSError`` (``requests`` itself is banned in
#: ``src/`` by ruff-egress.toml, so it is not named here).
GAM_CALL_ERRORS: tuple[type[Exception], ...] = (GoogleAdsError, zeep.exceptions.Error, GoogleAuthError, OSError)


class RetryConfig:
    """Configuration for retry behavior."""

    def __init__(
        self,
        max_attempts: int = 3,
        initial_delay: float = 1.0,
        max_delay: float = 60.0,
        exponential_base: float = 2.0,
        jitter: bool = True,
    ):
        self.max_attempts = max_attempts
        self.initial_delay = initial_delay
        self.max_delay = max_delay
        self.exponential_base = exponential_base
        self.jitter = jitter


def backoff_delay(retry_config: RetryConfig, attempt: int) -> float:
    """The wait after failed attempt *attempt* (0-based): the one GAM retry schedule.

    Exponential from ``initial_delay``, capped at ``max_delay``, jittered when configured.
    ``with_retry`` and ``retry_while_gam_asks_to_wait`` both wait by it.
    """
    delay = min(retry_config.initial_delay * (retry_config.exponential_base**attempt), retry_config.max_delay)
    if retry_config.jitter:
        delay *= 0.5 + random.random()
    return delay


def sleep_before_retry(delay: float, operation_name: str, fault: str) -> None:
    """Log that *operation_name* failed with *fault*, and wait *delay* seconds before retrying it."""
    logger.warning("%s failed with %s; retrying in %.1f s", operation_name, fault, delay)
    time.sleep(delay)


#: The ``ApiError`` reason GAM gives a call over the network's requests-per-second quota.
EXCEEDED_QUOTA = "QuotaError.EXCEEDED_QUOTA"

#: The ``ApiError`` reasons GAM asks the caller to wait out, and the client therefore retries.
#: Each is Google's own advice for the reason (Ad Manager API v202608):
#:
#: * ``QuotaError.EXCEEDED_QUOTA``, the network's requests per second: "wait about 5 seconds
#:   and then retry the request ... If it fails again, try increasing the wait time".
#: * ``CommonError.CONCURRENT_MODIFICATION``: "Indicates that another request attempted to
#:   update the same data in the same network at about the same time." and "Please wait and
#:   try the request again." A refused create created nothing, so making it again creates
#:   one object.
#:
#: The other ``QuotaError`` reasons, such as ``REPORT_JOB_LIMIT``, are not cleared by a wait
#: of seconds, so they are not here.
WAIT_AND_RETRY_REASONS: tuple[str, ...] = (EXCEEDED_QUOTA, "CommonError.CONCURRENT_MODIFICATION")


#: The ``ApiError`` reasons with which GAM refuses an order approval it may grant if asked later.
#: Each is in the Ad Manager API reference for v202608, the version the pinned googleads 51.0.0
#: calls (OrderService types):
#:
#: * ``NO_FORECAST_YET``, a ``ForecastError`` reason: "not enough forecasting data available yet"
#:   (https://developers.google.com/ad-manager/api/reference/v202608/OrderService.ForecastError).
#: * :data:`WAIT_AND_RETRY_REASONS`, which GAM asks to wait out.
#: * ``ServerError.SERVER_BUSY``: "the server is currently experiencing a high load. Please wait
#:   and try your request again."
#:   (https://developers.google.com/ad-manager/api/reference/v202608/OrderService.ServerError).
#: * ``InternalApiError.TRANSIENT_ERROR``: "A temporary error occurred during the request. Please
#:   retry." and ``InternalApiError.DOWNTIME``: "The API is currently unavailable for a planned
#:   downtime."
#:   (https://developers.google.com/ad-manager/api/reference/v202608/OrderService.InternalApiError).
#:
#: Any other reason is a refusal that asking again won't change.
APPROVE_LATER_REASONS: tuple[str, ...] = (
    "NO_FORECAST_YET",
    *WAIT_AND_RETRY_REASONS,
    "ServerError.SERVER_BUSY",
    "InternalApiError.TRANSIENT_ERROR",
    "InternalApiError.DOWNTIME",
)


def may_approve_later(fault: GoogleAdsServerFault) -> bool:
    """Whether GAM refused an order approval with *fault* for a reason it may clear: one of
    :data:`APPROVE_LATER_REASONS`. A call GAM did not answer raises no fault; the caller classifies it."""
    return any(reason in str(fault) for reason in APPROVE_LATER_REASONS)


def wait_and_retry_reason(fault: Exception) -> str | None:
    """The reason in :data:`WAIT_AND_RETRY_REASONS` GAM refused the call with, or ``None``.

    googleads raises a SOAP fault as ``GoogleAdsServerFault`` carrying GAM's fault string,
    such as ``[QuotaError.EXCEEDED_QUOTA @ ]``.
    """
    if not isinstance(fault, GoogleAdsServerFault):
        return None
    return next((reason for reason in WAIT_AND_RETRY_REASONS if reason in str(fault)), None)


def retry_while_gam_asks_to_wait[R](call: Callable[..., R], operation_name: str) -> Callable[..., R]:
    """*call*, made again after a wait while GAM refuses it with a reason it asks to wait out.

    The reasons are :data:`WAIT_AND_RETRY_REASONS`. The first wait is
    ``limits.gam_quota_backoff_base_seconds`` and it doubles, with jitter. The waits for one
    call add up to at most ``limits.gam_quota_retry_budget_seconds``: when the next wait would
    pass that, the fault is raised. Any other fault is raised at once, as GAM raised it, so the
    caller handles what it handled before.
    """

    @wraps(call)
    def wrapper(*args: Any, **kwargs: Any) -> R:
        limits = get_settings().limits
        retry_config = RetryConfig(initial_delay=limits.gam_quota_backoff_base_seconds)
        waited = 0.0
        attempt = 0
        while True:
            try:
                return call(*args, **kwargs)
            except GoogleAdsServerFault as fault:
                reason = wait_and_retry_reason(fault)
                if reason is None:
                    raise
                delay = backoff_delay(retry_config, attempt)
                if waited + delay > limits.gam_quota_retry_budget_seconds:
                    raise
                sleep_before_retry(delay, operation_name, reason)
                waited += delay
                attempt += 1

    return wrapper


class _RetryingService:
    """A GAM service whose every call waits and is made again while GAM asks it to wait
    (:func:`retry_while_gam_asks_to_wait`). Other attributes pass through."""

    def __init__(self, service: object, service_name: str) -> None:
        self._service = service
        self._service_name = service_name

    def __getattr__(self, name: str) -> object:
        attribute = getattr(self._service, name)
        return (
            retry_while_gam_asks_to_wait(attribute, f"{self._service_name}.{name}")
            if callable(attribute)
            else attribute
        )


class _RetryingClient:
    """An ``AdManagerClient`` whose services retry the refusals GAM asks to wait out (:class:`_RetryingService`).

    Every caller reaches a service through ``GetService``, whether by
    ``GAMClientManager.get_service`` or on the client itself, so wrapping it here covers
    both. Every other attribute is the client's own.
    """

    def __init__(self, client: ad_manager.AdManagerClient) -> None:
        self._client = client

    def GetService(self, service_name: str, *args: object, **kwargs: object) -> object:
        return _RetryingService(self._client.GetService(service_name, *args, **kwargs), service_name)

    def __getattr__(self, name: str) -> object:
        return getattr(self._client, name)


def retrying_client(client: ad_manager.AdManagerClient) -> ad_manager.AdManagerClient:
    """*client*, handing out services whose calls retry the refusals GAM asks to wait out.

    See :func:`retry_while_gam_asks_to_wait`. A client that already retries is returned as it
    is, so a call is never retried by two wrappers. Typed as the client it delegates every
    attribute to; only ``GetService`` differs.
    """
    if isinstance(client, _RetryingClient):
        return client
    return cast(ad_manager.AdManagerClient, _RetryingClient(client))


def map_gam_exception(exception: Exception) -> AdCPSalesAgentError:
    """Classify an upstream GAM fault into the AdCP error the buyer should read.

    Sorting the fault is the adapter's job and this is the only place that does
    it. The returned error is raised as-is: the tool layer re-raises a typed
    ``AdCPSalesAgentError`` untouched, so this decision is the one the buyer receives.

    Carries NO upstream text into the error. A SOAP fault's string is a third
    party's, and transport-errors.mdx forbids putting it on the wire
    (Security Considerations; restated for CONFIGURATION_ERROR as "MUST NOT
    include credentials, connection strings, full file paths, or stack traces").
    The fault travels in ``internal_detail``, which is non-wire by construction,
    and the buyer reads CODE_TABLE's sentence for the code.
    """
    name = type(exception).__name__
    message = str(exception).lower()

    def matches(*needles: str) -> bool:
        return any(n in name for n in needles) or any(n in message for n in needles)

    # Order matters: the first match wins, and "invalid" appears inside many
    # unrelated fault strings, so the specific families are tested ahead of it.
    if matches(
        "AuthError",
        "RefreshError",
        "authentication",
        "invalid_grant",
        "invalid_client",
        "credential",
    ):
        # The SELLER's OAuth to Google failed, not the buyer's token. AUTH_INVALID
        # is defined by the pin as the CALLER's credentials being rejected
        # ("Caller's signed envelope did not verify"), and it is terminal -- so
        # reporting it here would send the buyer to rotate credentials they do not
        # hold and stop them retrying. CONFIGURATION_ERROR is the pin's code for
        # "seller-side deployment ... an operator at the seller has to" fix it.
        #
        # This row MUST stay ahead of the validation row below, and must match the
        # OAuth vocabulary as well as the SOAP one. Google's canonical expired- or
        # revoked-refresh-token failure is `RefreshError: invalid_grant`, which
        # names neither "AuthError" nor "authentication" -- so on keyword order
        # alone it used to fall through to the validation row and told the buyer
        # their request was malformed while the seller's token sat expired. That is
        # the most common credential failure this adapter sees.
        #
        # No details object: the pin says CONFIGURATION_ERROR "carries no
        # error.details shape".
        return AdCPConfigurationError(internal_detail=exception)
    if matches("PermissionError", "permission"):
        return AdCPAuthorizationError(internal_detail=exception)
    if matches("QuotaError", "quota"):
        return AdCPRateLimitError(internal_detail=exception)
    if matches("NotFoundError", "not found"):
        return AdCPAdapterResourceNotFoundError(internal_detail=exception)
    if matches("DuplicateError", "already exists"):
        return AdCPConflictError(internal_detail=exception)
    if matches("NetworkError", "network", "TimeoutError", "timeout"):
        # Network and timeout collapse to one code. Rule 1 in the pin: "A database
        # connection timeout becomes SERVICE_UNAVAILABLE".
        return AdCPServiceUnavailableError(internal_detail=exception)
    if matches("ValidationError", "invalid"):
        return AdCPValidationError(internal_detail=exception)
    # Unclassifiable. NOT AdCPAdapterError: that is SERVICE_UNAVAILABLE, which is
    # both the network row above AND a member of with_retry's default retry set,
    # so routing an unknown fault there would retry it three times with backoff
    # for no reason. The pin: "Opaque crashes that don't fit that profile remain
    # catalog-uncoded".
    return AdCPInternalError(internal_detail=exception)


def with_retry(
    retry_config: RetryConfig | None = None,
    retry_on: list[type] | None = None,
    operation_name: str | None = None,
) -> Callable:
    """
    Decorator for adding retry logic to GAM operations.

    Args:
        retry_config: Configuration for retry behavior
        retry_on: List of exception types to retry on
        operation_name: Name of operation for logging

    Returns:
        Decorated function with retry logic
    """
    if retry_config is None:
        retry_config = RetryConfig()

    if retry_on is None:
        # Retryability is THIS list, never the buyer-facing ``recovery`` hint from
        # CODE_TABLE. They answer different questions.
        #
        # Network and timeout collapse into AdCPServiceUnavailableError. A quota
        # refusal (RATE_LIMITED) is not here: the GAM client retries the reasons GAM
        # asks to wait out itself (``retry_while_gam_asks_to_wait``), so retrying them
        # again here would repeat that whole wait for every attempt of this one.
        retry_on = [AdCPServiceUnavailableError]

    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @wraps(func)
        def wrapper(*args, **kwargs) -> T:
            last_exception: AdCPSalesAgentError | None = None
            op_name = operation_name or func.__name__

            for attempt in range(retry_config.max_attempts):
                try:
                    # Log attempt
                    if attempt > 0:
                        logger.info(f"Retrying {op_name} (attempt {attempt + 1}/{retry_config.max_attempts})")

                    # Execute function
                    result = func(*args, **kwargs)

                    # Success - log if it was a retry
                    if attempt > 0:
                        logger.info(f"{op_name} succeeded after {attempt + 1} attempts")

                    return result

                except Exception as e:
                    # Classify once. An already-typed AdCPSalesAgentError is the raise site's
                    # own decision and is never reclassified.
                    adcp_error = e if isinstance(e, AdCPSalesAgentError) else map_gam_exception(e)
                    last_exception = adcp_error

                    should_retry = (
                        any(isinstance(adcp_error, exc_type) for exc_type in retry_on)
                        and attempt < retry_config.max_attempts - 1
                    )

                    if should_retry:
                        sleep_before_retry(backoff_delay(retry_config, attempt), op_name, str(adcp_error.error_code))
                    else:
                        # The error's own code identifies the fault. A mapped error is
                        # raised ``from`` the upstream fault so the boundary's one record
                        # carries its traceback; an already-typed error is re-raised as
                        # itself (``raise e from e`` would chain it to itself).
                        logger.error(f"{op_name} failed with {adcp_error.error_code}")
                        if adcp_error is e:
                            raise
                        raise adcp_error from e

            # All retries exhausted
            if last_exception is None:
                # This should never happen, but handle it gracefully
                raise AdCPInternalError()

            logger.error(
                f"{op_name} failed after {retry_config.max_attempts} attempts with {last_exception.error_code}"
            )
            raise last_exception

        return wrapper

    return decorator


class GAMOperationTracker:
    """
    Track multi-step GAM operations for rollback support.
    """

    def __init__(self, operation_id: str):
        self.operation_id = operation_id
        self.steps: list[dict[str, Any]] = []
        self.start_time = datetime.now(UTC)

    def add_step(
        self,
        step_name: str,
        resource_type: str,
        resource_id: str,
        rollback_action: Callable | None = None,
        metadata: dict[str, Any] | None = None,
    ):
        """Add a completed step to the operation."""
        self.steps.append(
            {
                "step_name": step_name,
                "resource_type": resource_type,
                "resource_id": resource_id,
                "rollback_action": rollback_action,
                "metadata": metadata or {},
                "timestamp": datetime.now(UTC),
            }
        )

    def rollback(self) -> list[dict[str, Any]]:
        """
        Execute rollback actions in reverse order.

        Returns:
            List of rollback results
        """
        rollback_results = []

        for step in reversed(self.steps):
            if step["rollback_action"]:
                try:
                    logger.info(f"Rolling back {step['step_name']} for {step['resource_type']} {step['resource_id']}")

                    result = step["rollback_action"]()
                    rollback_results.append({"step": step["step_name"], "success": True, "result": result})

                except Exception as e:
                    logger.error(f"Rollback failed for {step['step_name']}: {str(e)}")
                    rollback_results.append({"step": step["step_name"], "success": False, "error": str(e)})

        return rollback_results

    def to_dict(self) -> dict[str, Any]:
        """Convert operation to dictionary for logging."""
        return {
            "operation_id": self.operation_id,
            "start_time": self.start_time.isoformat(),
            "duration": (datetime.now(UTC) - self.start_time).total_seconds(),
            "steps": [
                {
                    "name": step["step_name"],
                    "resource": f"{step['resource_type']}:{step['resource_id']}",
                    "timestamp": step["timestamp"].isoformat(),
                }
                for step in self.steps
            ],
        }
