"""
Dynamic Pricing Service

Calculates dynamic pricing from cached format performance metrics
and updates product pricing_options with price_guidance.

Uses historical GAM reporting data aggregated by country + creative format.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from src.core.database.models import FormatPerformanceMetrics
from src.core.schemas import CpmPricingOption, PriceGuidance, Product

if TYPE_CHECKING:
    from collections.abc import Mapping

    from src.core.adapter_factory import Adapter

logger = logging.getLogger(__name__)


class DynamicPricingService:
    """Service for calculating dynamic pricing from cached format metrics."""

    def __init__(self, db_session: Session):
        self.db = db_session

    def enrich_products_with_pricing(
        self,
        products: list[Product],
        tenant_id: str,
        country_code: str | None = None,
        min_exposures: int | None = None,
        *,
        adapter_classes: "Mapping[str, type[Adapter]]",
    ) -> list[Product]:
        """
        Enrich products with dynamically calculated pricing from performance metrics.

        Updates or adds a CPM pricing option with price_guidance containing floor and
        recommended CPM values based on historical performance data.

        Args:
            products: List of products to enrich
            tenant_id: Tenant ID for looking up metrics
            adapter_classes: Each product's ad server, by product id, whose delivery reporting
                names the creative sizes the metrics are keyed on (``creative_slot_sizes``)
            country_code: ISO country code for filtering (None = all countries)
            min_exposures: Minimum impressions needed (affects recommended price)

        Returns:
            Products with updated pricing_options containing dynamic price_guidance
        """
        if not products:
            return products

        logger.info(
            f"Enriching {len(products)} products with dynamic pricing "
            f"(tenant={tenant_id}, country={country_code}, min_exposures={min_exposures})"
        )

        # Get recent metrics (last 30 days)
        cutoff_date = datetime.now(UTC).date() - timedelta(days=30)

        for product in products:
            try:
                pricing = self._calculate_product_pricing(
                    product, tenant_id, country_code, min_exposures, cutoff_date, adapter_classes[product.product_id]
                )

                # Update or add pricing option with dynamic price_guidance
                self._update_pricing_options(product, pricing)

                logger.debug(
                    f"Product {product.product_id}: price_guidance={{ "
                    f"floor: {pricing['floor_cpm']}, "
                    f"recommended: {pricing['recommended_cpm']} }}, "
                    f"estimated_exposures={pricing['estimated_exposures']}"
                )

            except Exception as e:
                logger.warning(f"Failed to calculate pricing for product {product.product_id}: {e}. Skipping.")

        return products

    def _calculate_product_pricing(
        self,
        product: Product,
        tenant_id: str,
        country_code: str | None,
        min_exposures: int | None,
        cutoff_date,
        adapter_class: "type[Adapter]",
    ) -> dict:
        """Calculate pricing for a single product based on its formats."""
        # The sizes this product's format declarations STATE, as the "<w>x<h>" strings the
        # metrics rows are keyed on. Asked of the product's ad server, whose delivery reporting
        # names them (``creative_slot_sizes``), which consults the canonical ``format_options[]``
        # arm first and the deprecated one only when the canonical declarations state no slot.
        #
        # THE SUBSTRING SCAN THIS REPLACES read the size out of the ID STRING -- it split on
        # "_" and took the first part containing an "x" -- so it priced a product on whatever
        # its format happened to be NAMED. That reaches a size for 22 of the 71 ids in the
        # reference catalogue and none at all for a canonically-authored product, which has no
        # legacy arm to scan (salesagent-lyh1i's measurement; salesagent-ol033.8, A6). It also
        # over-matched: any part with an "x" qualified, so "display_flex_300x250" yielded
        # "flex".
        creative_sizes = [
            f"{width}x{height}"
            for width, height in adapter_class.creative_slot_sizes(product.format_ids, product.format_options)
        ]

        if not creative_sizes:
            logger.warning(
                f"Product {product.product_id} declares no creative slot size on either format arm, "
                f"so no performance metric can be matched to it; using default pricing."
            )
            return self._default_pricing()

        # Query format metrics for these sizes
        # GAM returns sizes with spaces (e.g., "728 x 90") but product formats use no spaces ("728x90")
        # Create normalized versions of both for matching
        normalized_sizes = [size.replace(" ", "").lower() for size in creative_sizes]

        # Query all metrics and filter with normalized comparison
        stmt = select(FormatPerformanceMetrics).where(
            and_(
                FormatPerformanceMetrics.tenant_id == tenant_id,
                FormatPerformanceMetrics.period_end >= cutoff_date,
            )
        )

        # Filter by country if specified
        if country_code:
            stmt = stmt.where(FormatPerformanceMetrics.country_code == country_code)

        all_metrics = self.db.scalars(stmt).all()

        # Filter metrics by normalized creative_size matching
        metrics = [m for m in all_metrics if m.creative_size.replace(" ", "").lower() in normalized_sizes]

        if not metrics:
            logger.debug(
                f"No cached metrics found for product {product.product_id} "
                f"(sizes={creative_sizes}, country={country_code})"
            )
            return self._default_pricing()

        # Aggregate metrics across all formats
        total_impressions = sum(m.total_impressions for m in metrics)
        weighted_median_cpm = self._calculate_weighted_avg(
            metrics, lambda m: m.median_cpm, lambda m: m.total_impressions
        )
        weighted_p75_cpm = self._calculate_weighted_avg(metrics, lambda m: m.p75_cpm, lambda m: m.total_impressions)
        weighted_p90_cpm = self._calculate_weighted_avg(metrics, lambda m: m.p90_cpm, lambda m: m.total_impressions)

        # Calculate estimated monthly impressions
        # Average daily impressions * 30 days
        # SQLAlchemy Date fields - convert to timedelta using total_seconds for mypy
        period_start = metrics[0].period_start
        period_end = metrics[0].period_end
        # Use datetime for date subtraction (mypy compatible)
        from datetime import date as date_type

        period_days = (date_type.fromisoformat(str(period_end)) - date_type.fromisoformat(str(period_start))).days
        if period_days > 0:
            daily_impressions = total_impressions / period_days
            estimated_monthly_impressions = int(daily_impressions * 30)
        else:
            estimated_monthly_impressions = None

        # Determine floor and recommended CPM
        floor_cpm = weighted_median_cpm  # 50th percentile as floor
        recommended_cpm = weighted_p75_cpm  # 75th percentile as standard recommendation

        # If min_exposures specified and we can't meet it, recommend higher CPM
        if min_exposures and estimated_monthly_impressions:
            if estimated_monthly_impressions < min_exposures:
                # Suggest p90 CPM to compete for more volume
                recommended_cpm = weighted_p90_cpm
                logger.debug(
                    f"Product {product.product_id}: Estimated volume ({estimated_monthly_impressions}) "
                    f"< min_exposures ({min_exposures}), recommending p90 CPM"
                )

        return {
            "currency": "USD",  # All metrics in USD
            "floor_cpm": round(floor_cpm, 2) if floor_cpm else None,
            "recommended_cpm": round(recommended_cpm, 2) if recommended_cpm else None,
            "estimated_exposures": estimated_monthly_impressions,
        }

    def _calculate_weighted_avg(self, metrics: list, value_func, weight_func) -> float | None:
        """Calculate weighted average from metrics."""
        total_weight = 0
        weighted_sum = 0

        for m in metrics:
            value = value_func(m)
            weight = weight_func(m)
            if value is not None and weight > 0:
                weighted_sum += float(value) * weight
                total_weight += weight

        return weighted_sum / total_weight if total_weight > 0 else None

    def _default_pricing(self) -> dict:
        """Return default pricing when no metrics available."""
        return {
            "currency": "USD",
            "floor_cpm": None,
            "recommended_cpm": None,
            "estimated_exposures": None,
        }

    def _update_pricing_options(self, product: Product, pricing: dict) -> None:
        """
        Update product's pricing_options with calculated price_guidance.

        Finds existing CPM pricing option or creates new one, then updates
        its price_guidance with floor (median) and p75 (recommended) values.
        """
        floor_cpm = pricing.get("floor_cpm")
        recommended_cpm = pricing.get("recommended_cpm")

        # Skip if no pricing data available
        if floor_cpm is None and recommended_cpm is None:
            return

        # Find existing CPM pricing option. isinstance narrows the union member
        # (the discriminator guarantees pricing_model == "cpm" for this type),
        # so the writes below are plain declared-field assignments.
        cpm_option: CpmPricingOption | None = None
        for option in product.pricing_options:
            # The element IS the member (Product.pricing_options holds the arms).
            inner = option
            if isinstance(inner, CpmPricingOption):
                cpm_option = inner
                break

        if cpm_option:
            # Update existing option's price_guidance
            # V3: floor moved to floor_price at PricingOption level, price_guidance only has percentiles
            existing_guidance = cpm_option.price_guidance
            existing_floor_price = cpm_option.floor_price
            updated_floor = floor_cpm if floor_cpm is not None else existing_floor_price
            updated_p75 = (
                recommended_cpm
                if recommended_cpm is not None
                else (existing_guidance.p75 if existing_guidance else None)
            )

            if updated_floor is not None or updated_p75 is not None:
                # V3: Set floor_price at option level, price_guidance only for percentiles
                if updated_floor is not None:
                    cpm_option.floor_price = updated_floor
                if updated_p75 is not None:
                    new_guidance = PriceGuidance(p25=None, p50=None, p75=updated_p75, p90=None)
                    cpm_option.price_guidance = new_guidance
                logger.debug(f"Updated existing CPM pricing option for {product.product_id}")
        # Create new CPM pricing option with price_guidance
        # V3: floor_price at top level, price_guidance only for percentiles
        elif floor_cpm is not None:
            price_guidance_obj = (
                PriceGuidance(
                    p25=None,
                    p50=None,
                    p75=recommended_cpm,  # p75 is the recommended value
                    p90=None,
                )
                if recommended_cpm is not None
                else None
            )

            new_option = CpmPricingOption(
                pricing_option_id=f"{product.product_id}_dynamic_cpm",
                floor_price=floor_cpm,  # V3: floor moved to top-level
                currency=pricing.get("currency", "USD"),
                price_guidance=price_guidance_obj,
                min_spend_per_package=None,
            )
            # The MEMBER, unwrapped: Product.pricing_options holds the arms from the pinned SDK on
            # (the SDK deleted the RootModel wrapper), so appending one keeps the list
            # homogeneous with what conversion builds.
            product.pricing_options.append(new_option)
            logger.debug(f"Created new CPM pricing option for {product.product_id}")
