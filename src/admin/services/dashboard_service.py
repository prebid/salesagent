"""Dashboard service implementing single data source pattern.

This service centralizes all dashboard data access to prevent the reliability
issues caused by multiple overlapping data models. It uses ONLY the audit_logs
table for activity data, eliminating dependencies on workflow_steps, tasks, etc.
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from src.adapters import gam
from src.admin.services.business_activity_service import get_business_activities
from src.admin.services.media_buy_readiness_service import MediaBuyReadinessService
from src.admin.utils.helpers import get_tenant_config_from_db
from src.core.adapter_factory import route_answers
from src.core.database.database_session import get_db_session
from src.core.database.models import PersistedMediaBuyStatus, Tenant
from src.core.database.repositories import MediaBuyRepository, TenantLookupRepository
from src.core.operator_errors import best_effort
from src.core.schemas import CreativeStatusEnum


class DashboardService:
    """Service for dashboard data with single data source pattern."""

    def __init__(self, tenant_id: str):
        self.tenant_id = tenant_id
        self._tenant: Tenant | None = None
        self._uses_gam = False
        self._validate_tenant_id()

    def _validate_tenant_id(self):
        """Validate tenant exists and is active."""
        if not self.tenant_id or len(self.tenant_id) > 50:
            raise ValueError(f"Invalid tenant_id: {self.tenant_id}")

    def get_tenant(self) -> Tenant | None:
        """Get tenant object, cached for this service instance."""
        if self._tenant is None:
            with get_db_session() as db_session:
                self._tenant = TenantLookupRepository(db_session).find_by_id(self.tenant_id)
                # Read while the row is attached: the property loads adapter_config lazily,
                # and the row this method returns outlives its session.
                # FIXME(#2932): setup and readiness ask which ad server the record names; the adapter answers instead.
                # ast-grep-ignore: no-ad-server-id-branch
                self._uses_gam = self._tenant is not None and self._tenant.adapter_type == gam.ID
        return self._tenant

    def reporting_available(self) -> bool:
        """Whether the GAM reporting page answers: the tenant's ``adapter_config`` record names Google
        Ad Manager (``gam.ID``) and :func:`route_answers`, the configured gate the page asks.

        The dashboard shows its Reports link on this answer, and ``operations.reporting``
        refuses on the same two, so the link is shown exactly when the page answers.
        """
        self.get_tenant()
        # Asked after get_tenant's session closes: the factory opens its own (#1644).
        return self._uses_gam and route_answers(self.tenant_id)

    def page_context(self) -> dict[str, Any]:
        """What ``tenant_dashboard.html`` reads, for every page that renders it.

        The dashboard and the advertisers page both render that template, and each adds only
        what is its own. One builder, so a variable the template reads reaches both pages.
        Call it once :meth:`get_tenant` has found the tenant.
        """
        tenant = self.get_tenant()
        assert tenant is not None, f"page_context() for tenant {self.tenant_id}, which does not exist"
        metrics = self.get_dashboard_metrics()
        recent_buys = self.get_recent_media_buys(limit=10)
        chart_data = self.get_chart_data()
        return {
            "tenant": tenant,
            "tenant_id": self.tenant_id,
            "adapter_type": tenant.adapter_type,
            # Legacy template variables (calculated by the service)
            "active_campaigns": metrics["live_buys"],
            "total_spend": metrics["total_revenue"],
            "principals_count": metrics["total_advertisers"],
            "products_count": metrics["products_count"],
            "recent_buys": recent_buys,
            "recent_media_buys": recent_buys,  # Same data, different name for the template
            "features": get_tenant_config_from_db(self.tenant_id).get("features", {}),
            # Chart data
            "revenue_data": json.dumps(metrics["revenue_data"]),
            "chart_labels": chart_data["labels"],
            "chart_data": chart_data["data"],
            # Metrics object (single source of truth)
            "metrics": metrics,
            "reporting_available": self.reporting_available(),
        }

    def get_dashboard_metrics(self) -> dict[str, Any]:
        """Get all dashboard metrics using single data source pattern.

        Returns:
            Dictionary with all metrics needed for dashboard rendering.
            Uses ONLY audit_logs table for activity data.
        """
        tenant = self.get_tenant()
        if not tenant:
            raise ValueError(f"Tenant {self.tenant_id} not found")

        # The readiness summary (replaces simple status counts) and the recent BUSINESS
        # activities (not raw audit logs) are read before this method's session opens: each
        # opens a session of its own, and get_db_session() hands out the thread's scoped
        # session, so its exit inside this method's block would close that block's (#1644).
        readiness_summary = MediaBuyReadinessService.get_tenant_readiness_summary(self.tenant_id)
        recent_activity = get_business_activities(self.tenant_id, limit=10)

        with get_db_session() as db_session:
            repo = MediaBuyRepository(db_session, self.tenant_id)

            # Core business metrics
            from src.core.database.repositories.creative import CreativeRepository
            from src.core.database.repositories.principal import PrincipalRepository
            from src.core.database.repositories.product import ProductRepository

            principals_count = PrincipalRepository(db_session, self.tenant_id).count()
            products_count = ProductRepository(db_session, self.tenant_id).count()

            # Calculate total spend from live and completed media buys
            total_spend_buys = repo.list_by_statuses(
                [PersistedMediaBuyStatus.ACTIVE, PersistedMediaBuyStatus.COMPLETED]
            )
            total_spend_amount = float(sum(buy.budget or 0 for buy in total_spend_buys))

            # Revenue trend data (last 30 days)
            revenue_data = self._calculate_revenue_trend(db_session, repo=repo)

            # Calculate revenue change (last 7 vs previous 7 days)
            revenue_change = self._calculate_revenue_change(revenue_data)

            # Count creatives pending review
            pending_creatives_count = CreativeRepository(db_session, self.tenant_id).admin_count_with_status(
                CreativeStatusEnum.pending_review.value
            )

            # Calculate needs attention count (includes pending creatives)
            needs_attention = (
                readiness_summary.get("needs_creatives", 0)
                + readiness_summary.get("needs_approval", 0)
                + readiness_summary.get("failed", 0)
                + pending_creatives_count
            )

            return {
                # Real business metrics with operational readiness
                "total_revenue": total_spend_amount,
                "live_buys": readiness_summary.get("live", 0),
                "scheduled_buys": readiness_summary.get("scheduled", 0),
                "needs_attention": needs_attention,
                "needs_creatives": readiness_summary.get("needs_creatives", 0),
                "needs_approval": readiness_summary.get("needs_approval", 0),
                "pending_creatives": pending_creatives_count,
                "paused_buys": readiness_summary.get("paused", 0),
                "completed_buys": readiness_summary.get("completed", 0),
                "failed_buys": readiness_summary.get("failed", 0),
                "draft_buys": readiness_summary.get("draft", 0),
                "active_advertisers": principals_count,
                "total_advertisers": principals_count,
                "products_count": products_count,
                # Revenue trend
                "revenue_change": round(revenue_change, 1),
                "revenue_change_abs": round(abs(revenue_change), 1),
                "revenue_data": revenue_data,
                # Activity data (SINGLE SOURCE: audit_logs only)
                "recent_activity": recent_activity,
                # Readiness summary for detailed view
                "readiness_summary": readiness_summary,
                # Workflow metrics (hardcoded until unified system implemented)
                "pending_workflows": 0,
                "approval_needed": 0,
                "pending_approvals": 0,
                "conversion_rate": 0.0,
            }

    def get_recent_media_buys(self, limit: int = 10) -> list:
        """Get recent media buys with relationships loaded and readiness state.

        A dashboard tile: if it cannot be built, the dashboard renders without it.
        """
        with best_effort(f"Could not load recent media buys for tenant {self.tenant_id}"):
            with get_db_session() as db_session:
                repo = MediaBuyRepository(db_session, self.tenant_id)
                recent_buys = repo.list_recent(limit, eager_load_principal=True)

                # Transform for template consumption
                # Note: Adding dynamic attributes to MediaBuy instances for template rendering
                # Using setattr for dynamic attributes that mypy can't know about
                for media_buy in recent_buys:
                    # Calculate estimated spend based on flight duration and status
                    # Using object.__setattr__ for dynamic template attributes that aren't on the model
                    object.__setattr__(media_buy, "spend", self._calculate_estimated_spend(media_buy))

                    # Calculate relative time with proper timezone handling
                    object.__setattr__(
                        media_buy, "created_at_relative", self._format_relative_time(media_buy.created_at)
                    )

                    # Add advertiser name from eager-loaded principal
                    media_buy.advertiser_name = media_buy.principal.name if media_buy.principal else "Unknown"

                    # Add readiness state and details
                    readiness = MediaBuyReadinessService.get_readiness_state(
                        media_buy.media_buy_id, self.tenant_id, db_session
                    )
                    object.__setattr__(media_buy, "readiness_state", readiness["state"])
                    object.__setattr__(media_buy, "is_ready", readiness["is_ready_to_activate"])
                    object.__setattr__(media_buy, "readiness_details", readiness)

                return list(recent_buys)
        return []

    def _calculate_revenue_trend(
        self, db_session, days: int = 30, *, repo: MediaBuyRepository | None = None
    ) -> list[dict[str, Any]]:
        """Calculate daily revenue for the last N days."""
        if repo is None:
            repo = MediaBuyRepository(db_session, self.tenant_id)
        today = datetime.now(UTC).date()
        revenue_data = []

        for i in range(days):
            date = today - timedelta(days=days - 1 - i)

            daily_buys = repo.list_in_flight_on_date(
                date, statuses=[PersistedMediaBuyStatus.ACTIVE, PersistedMediaBuyStatus.COMPLETED]
            )

            daily_revenue = 0
            for buy in daily_buys:
                if buy.start_date and buy.end_date:
                    days_in_flight = (buy.end_date - buy.start_date).days + 1  # type: ignore[operator]
                    if days_in_flight > 0:
                        daily_revenue += float(buy.budget or 0) / days_in_flight

            revenue_data.append({"date": date.isoformat(), "revenue": round(daily_revenue, 2)})

        return revenue_data

    def _calculate_revenue_change(self, revenue_data: list[dict[str, Any]]) -> float:
        """Calculate revenue change percentage (last 7 vs previous 7 days)."""
        if len(revenue_data) < 14:
            return 0.0

        last_week_revenue = sum(d["revenue"] for d in revenue_data[-7:])
        previous_week_revenue = sum(d["revenue"] for d in revenue_data[-14:-7])

        if previous_week_revenue > 0:
            return ((last_week_revenue - previous_week_revenue) / previous_week_revenue) * 100

        return 0.0

    def _calculate_estimated_spend(self, media_buy) -> float:
        """Calculate estimated spend based on campaign progress.

        For active campaigns, estimate based on days elapsed.
        For completed campaigns, return full budget.
        For pending/draft campaigns, return 0.
        """
        if not media_buy.budget or not media_buy.start_date:
            return 0.0

        budget = float(media_buy.budget)

        # Return 0 for pending/draft campaigns
        if media_buy.status in ["pending", "draft"]:
            return 0.0

        # Return full budget for completed campaigns
        if media_buy.status == "completed":
            return budget

        # For active campaigns, estimate based on elapsed time
        if media_buy.status == "active" and media_buy.end_date:
            today = datetime.now(UTC).date()

            # If campaign hasn't started yet
            if today < media_buy.start_date:
                return 0.0

            # If campaign is past end date, return full budget
            if today > media_buy.end_date:
                return budget

            # Calculate spend based on elapsed days
            total_days = (media_buy.end_date - media_buy.start_date).days + 1
            elapsed_days = (today - media_buy.start_date).days + 1

            if total_days > 0:
                return budget * (elapsed_days / total_days)

        return 0.0

    def _format_relative_time(self, timestamp) -> str:
        """Format timestamp as relative time string with timezone handling."""
        if not timestamp:
            return "Unknown"

        # Ensure timestamp is timezone-aware
        if timestamp.tzinfo is None:
            # Assume UTC for naive timestamps
            timestamp = timestamp.replace(tzinfo=UTC)

        now = datetime.now(UTC)
        delta = now - timestamp

        if delta.days > 0:
            if delta.days == 1:
                return "1 day ago"
            elif delta.days < 7:
                return f"{delta.days} days ago"
            elif delta.days < 30:
                weeks = delta.days // 7
                return f"{weeks} week{'s' if weeks != 1 else ''} ago"
            else:
                return timestamp.strftime("%Y-%m-%d")

        hours = delta.seconds // 3600
        if hours > 0:
            return f"{hours} hour{'s' if hours != 1 else ''} ago"

        minutes = delta.seconds // 60
        if minutes > 0:
            return f"{minutes} minute{'s' if minutes != 1 else ''} ago"

        return "Just now"

    def get_chart_data(self) -> dict[str, list]:
        """Get chart data formatted for frontend consumption."""
        metrics = self.get_dashboard_metrics()
        revenue_data = metrics["revenue_data"]

        return {"labels": [d["date"] for d in revenue_data], "data": [d["revenue"] for d in revenue_data]}
