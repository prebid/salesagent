"""Repository for the audit trail."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from src.core.database.models import AuditLog


class AuditLogRepository:
    """The tenant's audit records: reads, and the one write, a new record."""

    def __init__(self, session: Session, tenant_id: str) -> None:
        self.session = session
        self.tenant_id = tenant_id

    def record(
        self,
        *,
        operation: str,
        principal_id: str,
        success: bool,
        details: dict[str, Any] | BaseModel,
        principal_name: str | None = None,
        adapter_id: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """Add one audit record for this tenant, timestamped now; it commits with the unit that holds it."""
        self.session.add(
            AuditLog(
                tenant_id=self.tenant_id,
                timestamp=datetime.now(UTC),
                operation=operation,
                principal_name=principal_name,
                principal_id=principal_id,
                adapter_id=adapter_id,
                success=success,
                error_message=error_message,
                details=details,
            )
        )

    def list_by_tenant(self) -> list[AuditLog]:
        """Return all audit logs for the tenant."""
        return list(self.session.scalars(select(AuditLog).filter_by(tenant_id=self.tenant_id)).all())

    def find_by_operation(self, operation_substring: str) -> list[AuditLog]:
        """Return audit logs whose operation contains the substring."""
        return [log for log in self.list_by_tenant() if operation_substring in (log.operation or "")]

    def list_recent(
        self, operation: str, limit: int, *, media_buy_id: str | None = None, principal_id: str | None = None
    ) -> list[AuditLog]:
        """The tenant's *limit* most recent audit logs of exactly *operation*, newest first.

        Only those about *media_buy_id* (``details.media_buy_id``) and by *principal_id*, when given.
        """
        stmt = self._of(operation, media_buy_id, principal_id).order_by(AuditLog.timestamp.desc()).limit(limit)
        return list(self.session.scalars(stmt).all())

    def count(self, operation: str, *, media_buy_id: str | None = None, principal_id: str | None = None) -> int:
        """How many of the tenant's audit logs :meth:`list_recent` chooses from, with no limit."""
        stmt = select(func.count()).select_from(self._of(operation, media_buy_id, principal_id).subquery())
        return self.session.scalar(stmt) or 0

    def _of(self, operation: str, media_buy_id: str | None, principal_id: str | None) -> Select[tuple[AuditLog]]:
        stmt = select(AuditLog).filter_by(tenant_id=self.tenant_id, operation=operation)
        if media_buy_id:
            stmt = stmt.where(AuditLog.details["media_buy_id"].astext == media_buy_id)
        if principal_id:
            stmt = stmt.filter_by(principal_id=principal_id)
        return stmt
