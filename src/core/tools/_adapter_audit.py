"""Record dispatch to a configured connection at the seller's adapter boundary."""

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from src.core.adapter_types import PackageChange, Pause
from src.core.audit_logger import get_audit_logger
from src.core.exceptions import AdCPSalesAgentError
from src.core.resolved_identity import ResolvedIdentity


@contextmanager
def adapter_execution_receipt(
    identity: ResolvedIdentity,
    *,
    connection_id: str,
    media_buy_id: str,
    operation: str,
    details: dict[str, Any],
) -> Iterator[None]:
    """Record the adapter call and its outcome, including a refusal that rolls back the seller transaction."""
    principal = identity.principal
    audit = get_audit_logger("adapter", identity.tenant_id)
    succeeded = False
    error_code = None
    try:
        yield
        succeeded = True
    except AdCPSalesAgentError as exc:
        error_code = exc.error_code.value
        raise
    finally:
        audit.log_operation(
            operation=operation,
            principal_name=principal.name,
            principal_id=principal.principal_id,
            adapter_id=connection_id,
            success=succeeded,
            error=error_code,
            details={"connection_id": connection_id, "media_buy_id": media_buy_id, **details},
        )


def adapter_update_details(changes: Sequence[PackageChange]) -> dict[str, Any]:
    """The seller's dispatch receipt for the exact typed changes it submitted."""
    return {
        "changes": [
            {
                "kind": change.kind,
                "package_id": None if change.kind == "activate" else change.package_id,
                **({"paused": change.paused} if isinstance(change, Pause) else {}),
            }
            for change in changes
        ]
    }
