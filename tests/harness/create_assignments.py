"""Real create inputs and durable effects for canonical library assignment cases."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from src.core.database.models import Creative, CreativeAssignment, MediaBuy
from src.core.database.repositories.creative import CreativeAssignmentRepository
from tests.factories import PrincipalFactory, ProductFactory, StoredPlacementFactory
from tests.factories.creative import CreativeFactory
from tests.factories.creative_asset import library_image_assets
from tests.factories.format import reference_format
from tests.factories.mint import mint_id
from tests.factories.product import DEFAULT_PUBLISHER_DOMAIN, TWO_PUBLISHER_PROPERTIES
from tests.factories.publisher import authorize_publishers
from tests.harness.create_request import build_create_request
from tests.harness.gam import GAM_CLIENT_PATCH
from tests.harness.media_buy_create import (
    _ADAPTER_CREATE_OPERATION,
    RealMediaBuyCreateEnv,
    _adapter_operation_receipts,
    _uploaded_assets_from_the_audit_trail,
)
from tests.harness.media_buy_create_list import MediaBuyCreateListEnv


class CreateAssignmentsEnv(MediaBuyCreateListEnv, RealMediaBuyCreateEnv):
    """One actual Mock executor, owned library creatives and real row readback."""

    def prepare_library_request(self, *, adapter_type: str | None = "mock") -> None:
        tenant, principal = self.setup_default_data(human_review_required=False)
        tenant.approval_mode = "auto-approve"
        account = self.setup_default_account()
        # This shared seeder writes the real row on both in-process and live DBs.
        # The real base leaves the selector unpatched, so no adapter double is reset.
        if adapter_type is not None:
            self._write_adapter_config(adapter_type)
        format_id = "display_300x250_image"
        agent_url = self.host_reference_format(format_id)
        product, pricing = self.setup_product_chain(tenant, format_ids=[{"agent_url": agent_url, "id": format_id}])
        creative = CreativeFactory(
            tenant=tenant,
            principal=principal,
            creative_id=mint_id("library-assignment"),
            approved=True,
            agent_url=agent_url,
            format=format_id,
            format_spec=reference_format(format_id),
            data={"assets": library_image_assets()},
        )
        self.agent_url = agent_url
        self.format_id = format_id
        self.product = product
        self._library_principal = principal
        self.library_creative = creative
        self.library_ids = [creative.creative_id]
        self.inline_ids: set[str] = set()
        self.expected_terms = [{"creative_id": creative.creative_id}]
        self._request = build_create_request([(product.product_id, pricing.pricing_option_id)])
        self._request["account"] = {"account_id": account.account_id}
        self._request["idempotency_key"] = mint_id("library-create")
        self._commit_factory_data()
        self.before = self.commercial_state()

    def request_for(self, source: str) -> dict[str, Any]:
        body = deepcopy(self._request)
        package = body["packages"][0]
        if source == "legacy":
            package["creative_ids"] = list(self.library_ids)
        else:
            creative_id = mint_id("missing-library") if source in {"missing", "missing-inline"} else self.library_ids[0]
            package["creative_assignments"] = [{"creative_id": creative_id}]
        terms = package.get("creative_assignments")
        if source in {"duplicate", "conflict"}:
            package["creative_ids"] = list(self.library_ids)
            if source == "conflict":
                terms[0]["weight"] = 0.25
        if source in {"two-creatives", "explicit100-pair"}:
            creative = CreativeFactory(
                tenant=self.library_creative.tenant,
                principal=self._library_principal,
                creative_id=mint_id("library-assignment"),
                approved=True,
                agent_url=self.agent_url,
                format=self.format_id,
                format_spec=reference_format(self.format_id),
                data={"assets": library_image_assets()},
            )
            self.library_ids.append(creative.creative_id)
            terms[0]["weight"] = 100 if source == "explicit100-pair" else 0.25
            terms.append({"creative_id": creative.creative_id, "weight": 50 if source == "explicit100-pair" else 75})
        if source in {"zero", "foreign-zero", "fractional", "explicit100"}:
            terms[0]["weight"] = {"zero": 0, "foreign-zero": 0, "fractional": 0.25, "explicit100": 100}[source]
        if source in {"local-refs", "publisher-refs", "legacy-route", "outside-route"}:
            self.product.placements = [StoredPlacementFactory(placement_id="local-top", mode="included")]
            if source == "legacy-route":
                terms[0]["placement_ids"] = ["local-top"]
            else:
                terms[0]["placement_refs"] = [{"placement_id": "outside" if source == "outside-route" else "local-top"}]
                terms[0]["placement_ids"] = ["ignored-legacy"]
                if source == "publisher-refs":
                    # Seller-inline inventory attribution is explicitly permitted by
                    # pinned core/placement.json /properties/publisher_domain.
                    self.product.placements[0]["publisher_domain"] = DEFAULT_PUBLISHER_DOMAIN
                    terms[0]["placement_refs"][0]["publisher_domain"] = DEFAULT_PUBLISHER_DOMAIN
        if source in {"publisher-collision", "ambiguous"}:
            # The same public ID is legitimate in two distinct publisher scopes.
            # Build the relationship through the actual ProductFactory owner.
            domains = [scope["publisher_domain"] for scope in TWO_PUBLISHER_PROPERTIES]
            authorize_publishers(self.product.tenant, *domains)
            declared = ProductFactory.build(
                tenant=self.product.tenant,
                product_id=self.product.product_id,
                properties=TWO_PUBLISHER_PROPERTIES,
            )
            self.product.publisher_selections = list(declared.publisher_selections)
            self.product.placements = [
                StoredPlacementFactory(placement_id="local-top", mode="included", publisher_domain=domain)
                for domain in domains
            ]
            terms[0]["placement_refs"] = (
                [{"placement_id": "local-top"}]
                if source == "ambiguous"
                else [{"placement_id": "local-top", "publisher_domain": domain} for domain in domains]
            )
        if source in {"foreign", "foreign-zero"}:
            foreign = PrincipalFactory(tenant=self.library_creative.tenant)
            self.library_creative.principal_id = foreign.principal_id
        elif source == "rejected":
            self.library_creative.status = "rejected"
        elif source == "format":
            agent_url = self.host_reference_format("display_970x250_image")
            self.product.format_ids = [{"agent_url": agent_url, "id": "display_970x250_image"}]
        elif source in {"manual", "manual-inline"}:
            self.library_creative.tenant.human_review_required = True
        elif source == "unsupported":
            terms[0]["rotation_mode"] = "even"
        if source in {"missing-inline", "manual-inline"}:
            from tests.factories import CreativeAssetRequestFactory

            package["creatives"] = [
                CreativeAssetRequestFactory.payload(
                    creative_id=mint_id("inline-atomicity"),
                    format_id={"agent_url": self.agent_url, "id": self.format_id},
                    assets=library_image_assets(),
                )
            ]
        self.expected_terms = deepcopy(terms) if terms is not None else [{"creative_id": self.library_ids[0]}]
        if source == "manual-inline":
            self.inline_ids = {item["creative_id"] for item in package["creatives"]}
            self.library_ids.extend(self.inline_ids)
            self.expected_terms.extend({"creative_id": cid} for cid in self.inline_ids)
        for term in self.expected_terms:
            if term.get("placement_refs") is not None:
                term.pop("placement_ids", None)
        self._commit_factory_data()
        self.before = self.commercial_state()
        return body

    def assert_stored_terms(self, media_buy_id: str) -> None:
        repo = CreativeAssignmentRepository(self.get_session(), self.tenant_id)
        rows = repo.get_by_media_buy(media_buy_id)
        assert len(rows) == len(self.expected_terms)
        expected_by_id = {term["creative_id"]: term for term in self.expected_terms}
        assert {row.creative_id for row in rows} == set(expected_by_id)
        for row in rows:
            expected = expected_by_id[row.creative_id]
            assert row.weight == expected.get("weight")
            assert row.placement_ids == expected.get("placement_ids")
            if row.placement_refs is None:
                assert expected.get("placement_refs") is None
            else:
                assert len(row.placement_refs) == len(expected["placement_refs"])
                for ref, wanted in zip(row.placement_refs, expected["placement_refs"], strict=True):
                    assert {key: getattr(ref, key) for key in wanted} == wanted

    def assert_canonical_terms(self, media_buy_id: str) -> None:
        self.assert_stored_terms(media_buy_id)
        assets = _uploaded_assets_from_the_audit_trail(self)
        assert {asset["creative_id"] for asset in assets} == {term["creative_id"] for term in self.expected_terms}
        for asset in assets:
            (assignment,) = asset["package_assignments"]
            assert assignment["weight"] == assignment["assignment"].get("weight")
            self.assert_wire_terms(assignment["assignment"])

    def assert_wire_terms(self, actual: dict[str, Any]) -> None:
        """Assert every requested term on actual response or adapter receipt bytes."""
        expected = next(term for term in self.expected_terms if term["creative_id"] == actual["creative_id"])
        assert actual.get("weight") == expected.get("weight")
        for name, value in expected.items():
            if name == "placement_refs":
                refs = actual[name]
                assert len(refs) == len(value)
                for got, wanted in zip(refs, value, strict=True):
                    assert {key: got[key] for key in wanted} == wanted
                assert actual.get("placement_ids") is None
            else:
                assert actual[name] == value

    def assert_pending_inline_assignments(self) -> None:
        (buy,) = self.media_buys_awaiting_approval()
        assert self.inline_ids
        self.assert_stored_terms(buy.media_buy_id)
        rows = CreativeAssignmentRepository(self.get_session(), self.tenant_id).get_by_media_buy(buy.media_buy_id)
        assert {row.creative_id for row in rows if row.inline} == self.inline_ids
        assert self.commercial_state()["bookings"] == 0
        assert self.commercial_state()["uploads"] == ()

    def book_then_hold_library_creative(self) -> tuple[str, str, datetime]:
        """A real booked order awaiting review of an existing assigned creative.

        The order must exist before its flight expires; an unbooked expired buy
        correctly fails the adapter's pre-booking flight validation.
        """
        from src.core.database.models import PersistedMediaBuyStatus
        from src.core.database.repositories.creative import CreativeRepository
        from src.core.database.repositories.media_buy import MediaBuyRepository
        from tests.harness.transport import Transport

        result = self.call_via(Transport.REST, **self.request_for("canonical"))
        media_buy_id = result.require_wire()["media_buy_id"]
        session = self.get_session()
        session.expire_all()
        repo = MediaBuyRepository(session, self.tenant_id)
        buy = repo.update_status(media_buy_id, PersistedMediaBuyStatus.PENDING_CREATIVES)
        assert buy is not None
        creative = CreativeRepository(session, self.tenant_id).get_by_id(self.library_ids[0], self._principal_id)
        assert creative is not None
        creative.status = "pending_review"
        session.commit()
        session.expire_all()
        assert creative.status == "pending_review"
        assert buy.end_time is not None
        return media_buy_id, creative.creative_id, buy.end_time

    def commercial_state(self) -> dict[str, Any]:
        self.get_session().expire_all()
        return {
            "buys": tuple(sorted(row.media_buy_id for row in self.query(MediaBuy, tenant_id=self.tenant_id))),
            "creatives": tuple(sorted(row.creative_id for row in self.query(Creative, tenant_id=self.tenant_id))),
            "assignments": tuple(
                sorted(row.assignment_id for row in self.query(CreativeAssignment, tenant_id=self.tenant_id))
            ),
            "bookings": len(_adapter_operation_receipts(self, _ADAPTER_CREATE_OPERATION)),
            "uploads": tuple(asset["creative_id"] for asset in _uploaded_assets_from_the_audit_trail(self)),
        }

    def assert_assigned_and_trafficked(self, media_buy_id: str) -> None:
        self.get_session().expire_all()
        rows = CreativeAssignmentRepository(self.get_session(), self.tenant_id).get_by_media_buy(media_buy_id)
        assert sorted(row.creative_id for row in rows) == sorted(self.library_ids)
        assert all(
            row.principal_id == self._principal_id and row.inline == (row.creative_id in self.inline_ids)
            for row in rows
        )
        assert self.commercial_state()["bookings"] == 1
        assert sorted(self.commercial_state()["uploads"]) == sorted(self.library_ids)


class GamCreateAssignmentsEnv(CreateAssignmentsEnv):
    """The actual core and GAM adapter; only Google's client/report edge is substituted.

    GamSellerMixin realizes those edges against the configured network on e2e_rest.
    No adapter factory, format resolver, repository or business gate is patched.
    """

    EXTERNAL_PATCHES = GAM_CLIENT_PATCH

    def _configure_mocks(self) -> None:
        self._configure_gam_client()

    def prepare_library_request(self, *, adapter_type: str | None = None) -> None:
        super().prepare_library_request(adapter_type=adapter_type)
        self.sell_through_gam(
            advertiser_id="3000001",
            products=[self.product],
            product_formats={"format_ids": [{"agent_url": self.agent_url, "id": self.format_id}]},
            implementation_config={
                "placement_targeting": [
                    {
                        "placement_id": "local-top",
                        "targeting_name": "local-route",
                        "targeting": {"geoTargeting": {"targetedLocations": [{"id": 2840}]}},
                    }
                ]
            },
        )
        self.before = self.commercial_state()

    def assert_canonical_terms(self, media_buy_id: str) -> None:
        self.assert_stored_terms(media_buy_id)
        session = self.get_session()
        session.expire_all()
        repo = CreativeAssignmentRepository(session, self.tenant_id)
        by_core_id = {
            term["creative_id"]: repo.get_creative_by_id(term["creative_id"], self._principal_id)
            for term in self.expected_terms
        }
        held = self.gam_objects_created("LineItemCreativeAssociationService", "createLineItemCreativeAssociations")
        associations = {str(item["creativeId"]): item for item in held}
        assert len(held) == len(self.expected_terms)
        (created_line_item,) = self.gam_objects_created("LineItemService", "createLineItems")
        line_item = self.gam_line_item(str(created_line_item["id"]))
        for term in self.expected_terms:
            creative = by_core_id[term["creative_id"]]
            assert creative is not None
            association = associations[str(creative.data["ad_server_creative_id"])]
            if term.get("weight") is not None:
                assert association["manualCreativeRotationWeight"] == term["weight"]
            if term.get("placement_refs") is not None or term.get("placement_ids") is not None:
                assert association["targetingName"] == "local-route"
            assert str(association["lineItemId"]) == str(line_item["id"])
        assert line_item["creativeRotationType"] == (
            "MANUAL" if any(term.get("weight") is not None for term in self.expected_terms) else "EVEN"
        )

    def assert_no_gam_write(self) -> None:
        assert self.gam_objects_created("OrderService", "createOrders") == []
        assert self.gam_objects_created("LineItemService", "createLineItems") == []
        assert self.gam_objects_created("CreativeService", "createCreatives") == []
        assert (
            self.gam_objects_created("LineItemCreativeAssociationService", "createLineItemCreativeAssociations") == []
        )
