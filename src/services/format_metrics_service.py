"""
Format Performance Metrics Aggregation Service

Aggregates the ad server's delivery by country + creative format for dynamic pricing: the
tenant's adapter reports it (``format_delivery``), and this service aggregates and stores the
results in the format_performance_metrics table for fast lookup.

Used by DynamicPricingService to calculate price_guidance (floor, recommended) and estimated_exposures.
"""

import logging
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from src.adapters.base import AdServerAdapter, FormatDelivery
from src.core.adapter_factory import connected_ad_server
from src.core.database.database_session import get_db_session
from src.core.database.integrity import resolve_or_write
from src.core.database.models import FormatPerformanceMetrics
from src.core.database.repositories.adapter_config import list_with_ad_server
from src.core.exceptions import AdCPConfigurationError
from src.core.operator_errors import GAMNotConnected, safe_error_message
from src.core.resolved_identity import seller_identity

logger = logging.getLogger(__name__)


class FormatMetricsAggregationService:
    """Service for aggregating ad-server delivery by country + format."""

    def __init__(self, db_session: Session):
        self.db = db_session

    def aggregate_metrics_for_tenant(
        self, tenant_id: str, adapter: AdServerAdapter, period_days: int = 30
    ) -> dict[str, Any]:
        """
        Aggregate format metrics for a tenant from its ad server's format delivery.

        Args:
            tenant_id: Tenant ID
            adapter: The tenant's ad server, which reports format delivery (``reports_format_delivery``)
            period_days: Number of days to aggregate (default 30)

        Returns:
            Summary of aggregation (rows processed, formats found, etc.)
        """
        logger.info(f"Starting format metrics aggregation for tenant {tenant_id}")

        # Calculate date range
        end_date = datetime.now(UTC)
        start_date = end_date - timedelta(days=period_days)
        logger.info(f"Querying the ad server for date range: {start_date.date()} to {end_date.date()}")

        try:
            report_data = adapter.format_delivery(start_date, end_date)

            # Process and store in database
            summary = self._process_and_store_metrics(tenant_id, report_data, start_date, end_date)

            logger.info(f"Completed format metrics aggregation for tenant {tenant_id}: {summary}")
            return summary

        except Exception as e:
            logger.error(
                f"Failed to aggregate format metrics for tenant {tenant_id}: {e}",
                exc_info=True,
            )
            raise

    def _process_and_store_metrics(
        self,
        tenant_id: str,
        report_data: list[FormatDelivery],
        start_date: datetime,
        end_date: datetime,
    ) -> dict[str, Any]:
        """
        Process report data and store in format_performance_metrics table.

        Calculates CPM percentiles and aggregates by country + format.
        """
        # Group by country + creative_size
        metrics_by_format: dict[tuple[str | None, str | None], dict[str, Any]] = {}
        for row in report_data:
            key = (row.country_code, row.creative_size)
            if key not in metrics_by_format:
                metrics_by_format[key] = {
                    "impressions": 0,
                    "clicks": 0,
                    "revenue_micros": 0.0,
                    "line_items": [],
                }

            metrics_by_format[key]["impressions"] += row.impressions
            metrics_by_format[key]["clicks"] += row.clicks
            metrics_by_format[key]["revenue_micros"] += row.revenue_micros
            # Track individual line item CPMs for percentile calculation
            # Revenue is in micros (1/1,000,000 dollar), so convert to dollars first
            if row.impressions > 0:
                cpm = (row.revenue_micros / 1_000_000 / row.impressions) * 1000
                metrics_by_format[key]["line_items"].append(cpm)

        # Store or update metrics in database
        rows_created = 0
        rows_updated = 0

        for (country_code, creative_size), data in metrics_by_format.items():
            # Calculate CPM metrics
            total_impressions: int = data["impressions"]
            total_clicks: int = data["clicks"]
            total_revenue_micros: float = data["revenue_micros"]
            line_item_list: list[float] = data["line_items"]

            # Revenue is in micros (1/1,000,000 dollar), convert to dollars then to CPM
            average_cpm: float | None = (
                (total_revenue_micros / 1_000_000 / total_impressions) * 1000 if total_impressions > 0 else None
            )

            # Calculate percentiles from line item CPMs
            line_item_cpms: list[float] = sorted(line_item_list)
            median_cpm = self._calculate_percentile(line_item_cpms, 50)
            p75_cpm = self._calculate_percentile(line_item_cpms, 75)
            p90_cpm = self._calculate_percentile(line_item_cpms, 90)

            # Upsert to database
            metric = FormatPerformanceMetrics(
                tenant_id=tenant_id,
                country_code=country_code,
                creative_size=creative_size,
                period_start=start_date.date(),
                period_end=end_date.date(),
                total_impressions=total_impressions,
                total_clicks=total_clicks,
                total_revenue_micros=int(total_revenue_micros),
                average_cpm=Decimal(str(average_cpm)) if average_cpm is not None else None,
                median_cpm=Decimal(str(median_cpm)) if median_cpm is not None else None,
                p75_cpm=Decimal(str(p75_cpm)) if p75_cpm is not None else None,
                p90_cpm=Decimal(str(p90_cpm)) if p90_cpm is not None else None,
                line_item_count=len(line_item_cpms),
            )
            stmt = select(FormatPerformanceMetrics).where(
                and_(
                    FormatPerformanceMetrics.tenant_id == tenant_id,
                    FormatPerformanceMetrics.country_code == country_code,
                    FormatPerformanceMetrics.creative_size == creative_size,
                    FormatPerformanceMetrics.period_start == start_date.date(),
                    FormatPerformanceMetrics.period_end == end_date.date(),
                )
            )

            # resolve_or_write invokes both callables before this iteration ends, so
            # the late binding B023 warns about cannot happen here.
            existing = resolve_or_write(
                self.db,
                conflict=lambda: self.db.scalars(stmt).first(),  # noqa: B023
                write=lambda: self.db.add(metric),  # noqa: B023
                constraint="uq_format_perf_metrics",
            )

            if existing is None:
                rows_created += 1
                continue

            # Update the row already there — reached both when the pre-check found
            # it and when a concurrent aggregation won the insert race.
            existing.total_impressions = metric.total_impressions
            existing.total_clicks = metric.total_clicks
            existing.total_revenue_micros = metric.total_revenue_micros
            existing.average_cpm = metric.average_cpm
            existing.median_cpm = metric.median_cpm
            existing.p75_cpm = metric.p75_cpm
            existing.p90_cpm = metric.p90_cpm
            existing.line_item_count = metric.line_item_count
            existing.last_updated = datetime.now(UTC)
            rows_updated += 1

        self.db.commit()

        return {
            "rows_created": rows_created,
            "rows_updated": rows_updated,
            "formats_processed": len(metrics_by_format),
            "total_impressions": sum(m["impressions"] for m in metrics_by_format.values()),
        }

    def _calculate_percentile(self, sorted_values: list[float], percentile: int) -> float | None:
        """Calculate percentile from sorted list of values."""
        if not sorted_values:
            return None

        if len(sorted_values) == 1:
            return sorted_values[0]

        # Use linear interpolation
        index = (percentile / 100) * (len(sorted_values) - 1)
        lower_index = int(index)
        upper_index = min(lower_index + 1, len(sorted_values) - 1)
        weight = index - lower_index

        return sorted_values[lower_index] * (1 - weight) + sorted_values[upper_index] * weight


def aggregate_all_tenants(period_days: int = 30) -> dict[str, Any]:
    """
    Aggregate format metrics for every active tenant whose ad server reports format delivery.

    Each tenant's adapter answers whether it does (``reports_format_delivery``); a tenant whose
    adapter does not, or whose ad server is not connected, is passed by.

    Args:
        period_days: Number of days to aggregate

    Returns:
        Summary of aggregation across all tenants
    """
    logger.info("Starting format metrics aggregation for all tenants")

    with get_db_session() as db_session:
        tenants = [tenant for tenant, _config in list_with_ad_server(db_session) if tenant.is_active]

        summary: dict[str, Any] = {
            "total_tenants": 0,
            "successful": 0,
            "failed": 0,
            "details": [],
        }

        for tenant in tenants:
            tenant_id = tenant.tenant_id
            try:
                account = connected_ad_server(tenant_id)
            except (GAMNotConnected, AdCPConfigurationError):
                continue
            if not account.adapter_class.capabilities.reports_format_delivery:
                continue
            summary["total_tenants"] += 1
            logger.info(f"Processing tenant: {tenant.name} ({tenant_id})")

            try:
                adapter = account.adapter(seller_identity(tenant_id))

                # Aggregate metrics
                service = FormatMetricsAggregationService(db_session)
                tenant_summary = service.aggregate_metrics_for_tenant(tenant_id, adapter, period_days)

                summary["successful"] += 1
                summary["details"].append(
                    {
                        "tenant_id": tenant_id,
                        "tenant_name": tenant.name,
                        "status": "success",
                        "summary": tenant_summary,
                    }
                )

            except Exception as e:
                summary["failed"] += 1
                summary["details"].append(
                    {
                        "tenant_id": tenant_id,
                        "tenant_name": tenant.name,
                        "status": "failed",
                        "error": safe_error_message(e, f"Failed to aggregate metrics for tenant {tenant_id}"),
                    }
                )

        logger.info(
            f"Completed format metrics aggregation: {summary['successful']} successful, "
            f"{summary['failed']} failed out of {summary['total_tenants']} tenants"
        )
        return summary
