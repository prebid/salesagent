"""The sole mutable vendor-ID mappings, scoped to a tenant and caller-owned transaction."""

from collections.abc import Sequence

from sqlalchemy import Select, select
from sqlalchemy.orm import Session, joinedload, selectinload

from src.core.adapter_types import CreativeTrafficSuccess, HeldAssociation, Placement, TraffickedCreative
from src.core.database.models import (
    AdapterConfig,
    BookedCreativeSizes,
    MediaBuy,
    MediaBuyPlacement,
    MediaPackage,
    PackagePlacement,
)
from src.core.database.repositories.effects import SessionEffectsMixin
from src.core.database.repositories.media_buy import MediaBuyRepository


def placement_of(row: MediaBuyPlacement) -> Placement:
    """Detach a mapping while its caller's session is open."""
    return Placement(
        connection_id=row.connection_id,
        media_buy_id=row.media_buy_id,
        advertiser_id=row.advertiser_id,
        order_id=row.order_id,
        line_item_creative_sizes=(
            dict(row.line_item_creative_sizes.root) if row.line_item_creative_sizes is not None else None
        ),
        line_items={package.package_id: tuple(package.line_item_ids) for package in row.packages},
        held_associations=tuple(hold for package in row.packages for hold in package.held_associations),
        product_configs={
            entry.package_id: entry.package.booked_version.terms.config_for(
                row.connection_id, row.connection.adapter_type
            )
            for entry in row.packages
        },
    )


class PlacementRepository(SessionEffectsMixin):
    def __init__(self, session: Session, tenant_id: str) -> None:
        self._session = session
        self._tenant_id = tenant_id

    def _query(self, media_buy_id: str) -> Select[tuple[MediaBuyPlacement]]:
        return (
            select(MediaBuyPlacement)
            .where(MediaBuyPlacement.tenant_id == self._tenant_id, MediaBuyPlacement.media_buy_id == media_buy_id)
            .options(
                joinedload(MediaBuyPlacement.connection),
                selectinload(MediaBuyPlacement.packages)
                .joinedload(PackagePlacement.package)
                .joinedload(MediaPackage.booked_version),
            )
        )

    def get(self, media_buy_id: str, connection_id: str) -> Placement | None:
        row = self._session.scalars(
            self._query(media_buy_id).where(MediaBuyPlacement.connection_id == connection_id)
        ).one_or_none()
        return placement_of(row) if row is not None else None

    def list_for_buy(self, media_buy_id: str) -> list[Placement]:
        return [
            placement_of(row)
            for row in self._session.scalars(self._query(media_buy_id).order_by(MediaBuyPlacement.connection_id))
        ]

    def record_creative_holds(self, placed: Placement, reported: Sequence[TraffickedCreative]) -> None:
        """Replace only the successfully updated creative's held set, under the package row lock."""
        replacements: dict[str, dict[str, tuple[HeldAssociation, ...]]] = {}
        for result in reported:
            outcome = result.outcome
            if isinstance(outcome, CreativeTrafficSuccess) and outcome.held_associations is not None:
                if result.package_id not in placed.line_items or any(
                    hold.package_id != result.package_id
                    or hold.creative_id != result.creative_id
                    or hold.line_item_id not in placed.line_items[result.package_id]
                    for hold in outcome.held_associations
                ):
                    raise ValueError("Reported review holds must belong to the trafficked assignment")
                replacements.setdefault(result.package_id, {})[result.creative_id] = outcome.held_associations
        if not replacements:
            return
        rows = self._session.scalars(
            select(PackagePlacement)
            .join(PackagePlacement.placement)
            .where(
                MediaBuyPlacement.tenant_id == self._tenant_id,
                PackagePlacement.media_buy_id == placed.media_buy_id,
                PackagePlacement.connection_id == placed.connection_id,
                PackagePlacement.package_id.in_(replacements),
            )
            .order_by(PackagePlacement.package_id)
            .with_for_update(of=PackagePlacement)
            .execution_options(populate_existing=True)
        ).all()
        if len(rows) != len(replacements):
            raise ValueError("Missing package placement for a creative hold")
        for row in rows:
            by_creative = replacements[row.package_id]
            kept = [hold for hold in row.held_associations if hold.creative_id not in by_creative]
            row.held_associations = kept + [hold for group in by_creative.values() for hold in group]

    def save(self, placement: Placement) -> None:
        """Insert/reconcile an explicit mapping. Ownership/IDs cannot be retargeted by a later write."""
        buy = self._session.scalars(
            select(MediaBuy).filter_by(tenant_id=self._tenant_id, media_buy_id=placement.media_buy_id)
        ).one()
        connection = self._session.scalars(
            select(AdapterConfig).filter_by(tenant_id=self._tenant_id, connection_id=placement.connection_id)
        ).one()
        packages = {
            package.package_id: package
            for package in MediaBuyRepository(self._session, self._tenant_id).get_packages(placement.media_buy_id)
        }
        if set(placement.line_items) - packages.keys():
            raise ValueError("Placement references packages outside its media buy")
        if (
            not placement.order_id.strip()
            or not placement.advertiser_id.strip()
            or any(any(not item.strip() for item in ids) for ids in placement.line_items.values())
        ):
            raise ValueError("Placement vendor identifiers must be nonempty")
        row = self._session.scalars(
            self._query(placement.media_buy_id).where(MediaBuyPlacement.connection_id == placement.connection_id)
        ).one_or_none()
        if row is None:
            row = MediaBuyPlacement(
                tenant_id=self._tenant_id,
                media_buy=buy,
                connection=connection,
                order_id=placement.order_id,
                advertiser_id=placement.advertiser_id,
            )
        elif row.order_id != placement.order_id or row.advertiser_id != placement.advertiser_id:
            raise ValueError("An existing placement cannot be retargeted")
        existing = {package.package_id: package for package in row.packages}
        if any(
            package_id in existing and tuple(existing[package_id].line_item_ids) != ids
            for package_id, ids in placement.line_items.items()
        ):
            raise ValueError("An existing package placement cannot be retargeted")
        # Facts replace the supplied snapshot; None marks the slot facts unknown.
        # Apply only after all ownership and immutable-identifier checks pass.
        row.line_item_creative_sizes = (
            None
            if placement.line_item_creative_sizes is None
            else BookedCreativeSizes(dict(placement.line_item_creative_sizes))
        )
        self._session.add(row)
        for package_id, ids in placement.line_items.items():
            if package_id not in existing:
                row.packages.append(PackagePlacement(package=packages[package_id], line_item_ids=list(ids)))
        self._session.flush()

    def remove_cancelled(self, placed: Placement) -> None:
        """Release only this connection's mapping after its vendor confirmed cancellation."""
        row = self._session.scalars(
            self._query(placed.media_buy_id).where(
                MediaBuyPlacement.connection_id == placed.connection_id, MediaBuyPlacement.order_id == placed.order_id
            )
        ).one_or_none()
        if row is not None:
            self._session.delete(row)
