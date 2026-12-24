"""Integration tests for media-buy entity (adcp v3.6).

Derived from unit test stubs in tests/unit/test_media_buy.py.
Iron Rule: unit stub defines WHAT to test; integration tests verify
the SAME behavior with real PostgreSQL. If a test fails, production
code is wrong -- never adjust the expected behavior.

Bucket A xfails: tests requiring real DB that were xfail in unit suite.
UNSPECIFIED DB-dependent: high-value tests exercising DB paths.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from adcp.types import MediaBuyStatus
from pydantic import ValidationError
from sqlalchemy import func, select

from scripts.setup.seed_products import whole_publisher_selections
from src.core.database.database_session import get_db_session
from src.core.database.models import MediaBuy, WorkflowStep
from src.core.database.models import MediaPackage as DBMediaPackage
from src.core.exceptions import (
    AdCPAuthenticationError,
    AdCPCapabilityNotSupportedError,
    AdCPMediaBuyNotFoundError,
    AdCPValidationError,
    first_validation_error_field,
)
from src.core.resolved_identity import AccountIdentity
from src.core.schemas import (
    UpdateMediaBuyRequest,
)
from src.core.schemas.account import Account
from tests.factories import stamp_format_identity
from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID, seed_default_account
from tests.factories.principal import PrincipalFactory, plaintext_token_for
from tests.helpers.media_buy_approval import run_approval
from tests.integration.media_buy_helpers import (
    _get_tenant_dict,
    _make_create_request,
    resolve_media_buy_id_from_task,
)

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _future(days: int = 1) -> datetime:
    """Return a timezone-aware datetime N days in the future."""
    return datetime.now(UTC) + timedelta(days=days)


def _make_identity(
    principal_id: str = "test_principal",
    tenant_id: str = "test_tenant",
    tenant: dict[str, Any] | None = None,
) -> AccountIdentity:
    """Build the caller the media-buy implementations take.

    Principal, tenant, and the ACCOUNT: ``create-media-buy-request.json`` and
    ``update-media-buy-request.json`` both require ``account``, so both implementations
    are annotated ``AccountIdentity`` and read ``identity.account.account_id`` directly
    (media_buy_create.py:2765). A plain ``ResolvedIdentity`` leaves that None, which is
    how 14 cases here failed with ``AttributeError: 'NoneType' object has no attribute
    'account_id'`` — the wrong identity TYPE, not a missing access grant.

    The account is the same ``DEFAULT_TEST_ACCOUNT_ID`` the request payloads name and
    ``MediaBuyFactory`` seeds. Ownership-mismatch cases keep refusing: they pass a
    DIFFERENT principal, and the buy's ownership check does not consult this account.
    """
    if tenant is None:
        tenant = {"tenant_id": tenant_id}
    return PrincipalFactory.make_account_identity(
        PrincipalFactory.make_identity(
            principal_id=principal_id,
            tenant_id=tenant_id,
            tenant=tenant,
        ),
        Account(account_id=DEFAULT_TEST_ACCOUNT_ID, name="Test Account", status="active"),
    )


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mb_tenant(sample_tenant):
    """Provide tenant dict suitable for ResolvedIdentity.

    Depends on sample_tenant from conftest.py which sets up:
    - tenant (mock adapter, human_review_required=False)
    - CurrencyLimit (USD), PropertyTag (all_inventory)
    - AuthorizedProperty, GAMInventory, TenantAuthConfig
    """
    return _get_tenant_dict(sample_tenant["tenant_id"])


@pytest.fixture
def mb_principal(sample_principal):
    """Provide principal info dict from conftest's sample_principal."""
    return sample_principal


@pytest.fixture
def mb_products(sample_products):
    """Provide product IDs from conftest's sample_products."""
    return sample_products


@pytest.fixture
def mb_account(factory_session, mb_tenant, mb_principal):
    """The Account row the request payloads name, plus this principal's access to it.

    These cases drive the REAL media-buy implementations, so the row has to exist
    (``media_buys`` has a composite FK to (tenant_id, account_id)) and the grant with it
    (resolution is access-scoped). ``seed_default_account`` is the one get-or-create,
    shared with ``MediaBuyFactory``'s grant hook.
    """
    return seed_default_account(mb_tenant["tenant_id"], mb_principal["principal_id"])


@pytest.fixture
def mb_identity(mb_tenant, mb_principal, mb_account):
    """Provide the AccountIdentity the implementations take, backed by real DB state."""
    return _make_identity(
        principal_id=mb_principal["principal_id"],
        tenant_id=mb_tenant["tenant_id"],
        tenant=mb_tenant,
    )


@pytest.fixture
def mb_tenant_with_approval(integration_db, sample_tenant, mb_account):
    """Tenant with human_review_required=True for manual approval tests.

    Requests ``mb_account`` for the same reason ``mb_identity`` does: the manual-approval
    cases persist a real media buy, whose composite FK needs the account row.
    """
    from src.core.database.models import Tenant as TenantModel

    with get_db_session() as session:
        stmt = select(TenantModel).where(TenantModel.tenant_id == sample_tenant["tenant_id"])
        tenant = session.scalars(stmt).first()
        assert tenant is not None
        tenant.human_review_required = True
        session.commit()

    return _get_tenant_dict(sample_tenant["tenant_id"])


@pytest.fixture
def mb_creatives(integration_db, mb_identity):
    """Create test creatives in the DB for assignment tests.

    Required because creative_assignments FK references the composite PK
    (creative_id, tenant_id, principal_id) on the creatives table.
    """
    from src.core.database.models import Creative as DBCreative

    creative_ids = ["c1", "c2"]
    with get_db_session() as session:
        for cid in creative_ids:
            existing = session.scalars(
                select(DBCreative).where(
                    DBCreative.creative_id == cid,
                    DBCreative.tenant_id == mb_identity.tenant_id,
                    DBCreative.principal_id == mb_identity.principal_id,
                )
            ).first()
            if not existing:
                creative = DBCreative(
                    creative_id=cid,
                    tenant_id=mb_identity.tenant_id,
                    principal_id=mb_identity.principal_id,
                    name=f"Test Creative {cid}",
                    data={},
                )
                stamp_format_identity(creative, format_id="display_300x250")
                session.add(creative)
        session.commit()
    return creative_ids


# ---------------------------------------------------------------------------
# Bucket A: Create Media Buy (from xfails)
# ---------------------------------------------------------------------------


class TestCreateMediaBuyCurrencyValidation:
    """UC-002-V12: currency validation against tenant CurrencyLimit."""

    @pytest.mark.asyncio
    async def test_unsupported_currency_rejected(self, mb_tenant, mb_principal, mb_products):
        """UC-002-V12: package currency not in tenant limits rejected.

        Covers: UC-002-EXT-D-01
        Integration equivalent of unit xfail test_unsupported_currency_rejected.
        Tenant has CurrencyLimit for USD only. Creating with EUR product
        should fail validation.
        """
        from src.core.database.models import Product
        from src.core.tools.media_buy_create import _create_media_buy_impl
        from tests.factories import PricingOptionFactory

        with get_db_session() as session:
            eur_product = Product(
                tenant_id=mb_tenant["tenant_id"],
                product_id="eur_display",
                name="EUR Display Ads",
                description="Display ads priced in EUR",
                format_ids=[{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250"}],
                targeting_template={},
                delivery_type="guaranteed",
                publisher_selections=whole_publisher_selections(session, mb_tenant["tenant_id"]),
                is_custom=False,
                countries=["DE"],
            )
            session.add(eur_product)
            session.commit()

            eur_po = PricingOptionFactory.build(
                tenant_id=mb_tenant["tenant_id"],
                product_id="eur_display",
                pricing_model="cpm",
                rate=12.0,
                currency="EUR",
                is_fixed=True,
            )
            session.add(eur_po)
            session.commit()

        identity = _make_identity(
            principal_id=mb_principal["principal_id"],
            tenant_id=mb_tenant["tenant_id"],
            tenant=mb_tenant,
        )
        req = _make_create_request(
            packages=[
                {
                    "product_id": "eur_display",
                    "budget": 5000.0,
                    "pricing_option_id": "cpm_eur_fixed",
                }
            ],
        )

        # Currency support is a seller capability, not a malformed request:
        # unsupported currency -> UNSUPPORTED_FEATURE (#1417).
        with pytest.raises(AdCPCapabilityNotSupportedError) as excinfo:
            await _create_media_buy_impl(req=req, identity=identity)

        exc = excinfo.value
        assert exc.error_code == "UNSUPPORTED_FEATURE"


class TestCreateMediaBuyManualApproval:
    """UC-002-MA01..MA03: manual approval / HITL workflow."""

    @pytest.mark.asyncio
    async def test_manual_approval_creates_pending_workflow_step(
        self, mb_tenant_with_approval, mb_principal, mb_products
    ):
        """UC-002-MA01: when human_review_required, status is 'submitted'.

        Covers: UC-002-ALT-MANUAL-APPROVAL-REQUIRED-04
        Integration equivalent of unit xfail test_manual_approval_creates_pending_workflow_step.
        """
        from src.core.tools.media_buy_create import _create_media_buy_impl

        identity = _make_identity(
            principal_id=mb_principal["principal_id"],
            tenant_id=mb_tenant_with_approval["tenant_id"],
            tenant=mb_tenant_with_approval,
        )
        req = _make_create_request(
            packages=[
                {
                    "product_id": "guaranteed_display",
                    "budget": 5000.0,
                    "pricing_option_id": "cpm_usd_fixed",
                }
            ],
        )

        result = await _create_media_buy_impl(req=req, identity=identity)

        assert result.status == "submitted"

        with get_db_session() as session:
            steps = session.scalars(
                select(WorkflowStep).where(
                    WorkflowStep.step_type == "media_buy_creation",
                )
            ).all()
            approval_steps = [s for s in steps if s.status == "requires_approval"]
            assert len(approval_steps) >= 1

    @pytest.mark.asyncio
    async def test_manual_approval_stores_raw_request(self, mb_tenant_with_approval, mb_principal, mb_products):
        """UC-002-MA02: raw_request preserved in DB for deferred adapter call.

        Covers: UC-002-ALT-MANUAL-APPROVAL-REQUIRED-03
        Integration equivalent of unit xfail test_manual_approval_stores_raw_request.
        """
        from src.core.tools.media_buy_create import _create_media_buy_impl

        identity = _make_identity(
            principal_id=mb_principal["principal_id"],
            tenant_id=mb_tenant_with_approval["tenant_id"],
            tenant=mb_tenant_with_approval,
        )
        req = _make_create_request(
            packages=[
                {
                    "product_id": "guaranteed_display",
                    "budget": 3000.0,
                    "pricing_option_id": "cpm_usd_fixed",
                }
            ],
        )

        result = await _create_media_buy_impl(req=req, identity=identity)
        assert result.status == "submitted"

        # Spec 3.1.1: the submitted response carries task_id (the workflow step id),
        # not media_buy_id — resolve the persisted buy via the workflow mapping,
        # exactly as the approval flow does (PR #1567 round-2 item 2).
        media_buy_id = resolve_media_buy_id_from_task(result.task_id)
        with get_db_session() as session:
            mb = session.scalars(select(MediaBuy).where(MediaBuy.media_buy_id == media_buy_id)).first()
            assert mb is not None, "Media buy record should exist in DB"
            assert mb.raw_request is not None, "raw_request should be stored"

    @pytest.mark.asyncio
    async def test_execute_approved_calls_adapter(self, mb_tenant_with_approval, mb_principal, mb_products):
        """UC-002-MA03: approved buy triggers adapter creation.

        Covers: UC-002-ALT-MANUAL-APPROVAL-REQUIRED-08
        Integration equivalent of unit xfail test_execute_approved_calls_adapter.

        THE PERSISTED VALUE CHANGED, and it no longer matches the obligation's literal
        wording. This test asserted ``status == "active"`` — the unconditional ACTIVE
        that ``execute_approved_media_buy`` used to write, which was the defect 26.
        The post-adapter write is now ``resolve_flight_window_status(...)``, and a buy
        created through ``create_media_buy`` CANNOT have an open window at approval
        time: ``media_buy_create.py:2377`` rejects a start_time in the past, so a buy
        approved straight after creation is always pre-window and always persists
        ``scheduled``.

        The obligation (``docs/test-obligations/UC-002-create-media-buy.md:569``) is
        stated in WIRE vocabulary: "the buyer observes the media buy as ``pending_start``
        or ``active``". It used to enumerate the PERSISTED values ``pending_activation``
        or ``active``, which said nothing about what the buyer saw — pre-window,
        ``scheduled``, ``pending_activation`` and ``active`` all resolve to
        ``pending_start``, so that clause was satisfied by whichever value the column
        happened to hold, including the unconditional ``active`` this child deletes.

        Hence the two assertions, in that order. The second carries the obligation, at
        the layer the obligation is about. The first pins the column, so a later change
        cannot quietly move the persisted value while the canonical one stays put.
        """
        from src.core.tools._media_buy_status import resolve_canonical_status
        from src.core.tools.media_buy_create import _create_media_buy_impl

        identity = _make_identity(
            principal_id=mb_principal["principal_id"],
            tenant_id=mb_tenant_with_approval["tenant_id"],
            tenant=mb_tenant_with_approval,
        )
        req = _make_create_request(
            packages=[
                {
                    "product_id": "guaranteed_display",
                    "budget": 5000.0,
                    "pricing_option_id": "cpm_usd_fixed",
                }
            ],
        )

        result = await _create_media_buy_impl(req=req, identity=identity)
        assert result.status == "submitted"

        # Resolve the buy from the buyer-visible task_id via the workflow
        # mapping — the submitted response has no media_buy_id (spec 3.1.1).
        media_buy_id = resolve_media_buy_id_from_task(result.task_id)

        result = run_approval(media_buy_id, mb_tenant_with_approval["tenant_id"])
        assert result.ok, f"execute_approved_media_buy should succeed, got error: {result.error!r}"

        with get_db_session() as session:
            mb = session.scalars(select(MediaBuy).where(MediaBuy.media_buy_id == media_buy_id)).first()
            assert mb is not None
            assert mb.status == "scheduled", (
                f"a buy approved before its flight window opens persists 'scheduled', got {mb.status!r}"
            )
            # The obligation is about what the BUYER is told. This is the assertion that
            # carries it: the canonical status is the same one 'pending_activation'
            # projects to, so the wording gap above is a vocabulary difference and not a
            # behavior change.
            assert resolve_canonical_status(mb, datetime.now(UTC).date()) == "pending_start"


class TestCreateMediaBuyAdapterAtomicity:
    """BR-RULE-020: adapter atomicity (all-or-nothing)."""

    @pytest.mark.asyncio
    async def test_adapter_success_persists_records(self, mb_tenant, mb_principal, mb_products, mb_identity):
        """BR-020-01: successful adapter call creates DB records.

        Covers: UC-002-CC-ADAPTER-ATOMICITY-01
        Integration equivalent of unit xfail test_adapter_success_persists_records.
        """
        from src.core.tools.media_buy_create import _create_media_buy_impl

        req = _make_create_request(
            packages=[
                {
                    "product_id": "guaranteed_display",
                    "budget": 5000.0,
                    "pricing_option_id": "cpm_usd_fixed",
                }
            ],
        )

        result = await _create_media_buy_impl(req=req, identity=mb_identity)

        assert result.status == "completed", f"Expected completed, got {result.status}. Response: {result}"

        with get_db_session() as session:
            mb = session.scalars(select(MediaBuy).where(MediaBuy.media_buy_id == result.media_buy_id)).first()
            assert mb is not None, "Media buy should be persisted in DB"
            assert mb.media_buy_id is not None
            # Mock adapter flow results in pending_creatives (creatives not yet assigned/approved).
            # The important assertion is that a record EXISTS (atomicity: success -> persisted).
            # AdCP MediaBuyStatus distinguishes pending_creatives (missing/unapproved creatives)
            # from pending_start (manual approval / scheduled future start).
            assert mb.status in (
                "active",
                "pending_creatives",
                "pending_start",
            ), f"Expected active/pending_creatives/pending_start, got {mb.status}"

            packages = session.scalars(
                select(DBMediaPackage).where(DBMediaPackage.media_buy_id == mb.media_buy_id)
            ).all()
            assert len(packages) >= 1, "At least one package should be persisted"

    @pytest.mark.asyncio
    async def test_adapter_failure_no_db_changes(self, mb_tenant, mb_principal, mb_products, mb_identity):
        """BR-020-02: failed adapter call creates no DB records.

        Covers: UC-002-CC-ADAPTER-ATOMICITY-02
        Integration equivalent of unit xfail test_adapter_failure_no_db_changes.
        Inject adapter failure via mock.patch and verify no media buy
        or package records are left in the DB.

        NOTE: _create_media_buy_impl wraps adapter exceptions as AdCPAdapterError
        and re-raises (rather than returning error result). The test catches this
        and then verifies no media buy was persisted.
        """
        from src.core.exceptions import AdCPAdapterError
        from src.core.tools.media_buy_create import _create_media_buy_impl

        # Count existing media buys before the attempt
        with get_db_session() as session:
            count_before = session.scalar(
                select(func.count()).select_from(MediaBuy).where(MediaBuy.tenant_id == mb_identity.tenant_id)
            )

        req = _make_create_request()

        # Mock the adapter to raise an exception
        with patch("src.core.tools.media_buy_create._execute_adapter_media_buy_creation") as mock_adapter_call:
            mock_adapter_call.side_effect = RuntimeError("Simulated adapter failure")

            with pytest.raises(AdCPAdapterError):
                await _create_media_buy_impl(req=req, identity=mb_identity)

        # Verify NO media buy record persisted (workflow step may exist, that's OK)
        with get_db_session() as session:
            count_after = session.scalar(
                select(func.count()).select_from(MediaBuy).where(MediaBuy.tenant_id == mb_identity.tenant_id)
            )
            if count_after > count_before:
                pytest.fail(
                    f"Atomicity violation: {count_after - count_before} media buy(s) persisted despite adapter failure"
                )


# ---------------------------------------------------------------------------
# Bucket A: Update Media Buy (from xfails)
# ---------------------------------------------------------------------------


class TestUpdateMediaBuyCreativeAssignments:
    """UC-003-CA01..CA02: creative assignment updates requiring DB."""

    @pytest.mark.asyncio
    async def test_creative_assignments_with_weights(
        self, mb_tenant, mb_principal, mb_products, mb_identity, mb_creatives
    ):
        """UC-003-CA01: creative_assignments replaces all with specified weights.

        Covers: UC-003-ALT-UPDATE-CREATIVE-ASSIGNMENTS-01
        Integration equivalent of unit xfail test_creative_assignments_with_weights.
        """
        from src.core.tools.media_buy_create import _create_media_buy_impl
        from src.core.tools.media_buy_update import _update_media_buy_impl

        create_req = _make_create_request(
            packages=[
                {
                    "product_id": "guaranteed_display",
                    "budget": 5000.0,
                    "pricing_option_id": "cpm_usd_fixed",
                }
            ],
        )
        create_result = await _create_media_buy_impl(req=create_req, identity=mb_identity)
        assert create_result.status == "completed"

        media_buy_id = create_result.media_buy_id
        assert create_result.packages
        package_id = create_result.packages[0].package_id

        update_req = UpdateMediaBuyRequest(
            account={"account_id": "acct_test"},
            idempotency_key="test-idem-key-0001",
            media_buy_id=media_buy_id,
            packages=[
                {
                    "package_id": package_id,
                    "creative_assignments": [
                        {"creative_id": "c1", "weight": 70},
                        {"creative_id": "c2", "weight": 30},
                    ],
                }
            ],
        )
        update_result = _update_media_buy_impl(req=update_req, identity=mb_identity)

        assert not update_result.errors

    @pytest.mark.asyncio
    async def test_invalid_placement_ids_rejected(
        self, mb_tenant, mb_principal, mb_products, mb_identity, mb_creatives
    ):
        """UC-003-CA02: placement_ids not in product rejected.

        Covers: UC-003-ALT-UPDATE-CREATIVE-ASSIGNMENTS-03
        Integration equivalent of unit xfail test_invalid_placement_ids_rejected.

        Uses an existing creative (``c1``) so creative validation passes and the
        placement check is the one that rejects the request.
        """
        from src.core.database.repositories.uow import ProductUoW
        from src.core.tools.media_buy_create import _create_media_buy_impl
        from src.core.tools.media_buy_update import _update_media_buy_impl
        from tests.factories import StoredPlacementFactory

        # This package buys a known included placement. The requested ID is outside
        # that purchase, rather than a request to route into unpurchased inventory.
        with ProductUoW(mb_tenant["tenant_id"]) as uow:
            assert uow.products is not None
            uow.products.update_fields(
                "guaranteed_display",
                placements=[StoredPlacementFactory(placement_id="homepage_atf", mode="included")],
            )

        create_req = _make_create_request()
        create_result = await _create_media_buy_impl(req=create_req, identity=mb_identity)
        assert create_result.status == "completed"

        media_buy_id = create_result.media_buy_id
        package_id = create_result.packages[0].package_id

        update_req = UpdateMediaBuyRequest(
            account={"account_id": "acct_test"},
            idempotency_key="test-idem-key-0001",
            media_buy_id=media_buy_id,
            packages=[
                {
                    "package_id": package_id,
                    "creative_assignments": [
                        {
                            "creative_id": "c1",
                            "placement_ids": ["nonexistent_placement_123"],
                        }
                    ],
                }
            ],
        )
        with pytest.raises(AdCPValidationError):
            _update_media_buy_impl(req=update_req, identity=mb_identity)


# ---------------------------------------------------------------------------
# Bucket A: Get Media Buys (from xfails)
# ---------------------------------------------------------------------------


class TestGetMediaBuysResponseFields:
    """GMB-RS03..RS04: response population requiring DB."""

    @pytest.mark.asyncio
    async def test_snapshot_populated_when_requested(self, mb_tenant, mb_principal, mb_products, mb_identity):
        """GMB-RS03: include_snapshot=true populates snapshot per package.

        Creates a media buy, then calls _get_media_buys_impl with include_snapshot=True.
        The mock adapter supports realtime reporting, so snapshot or snapshot_unavailable_reason
        should be populated on each package in the response.
        """
        from src.core.schemas import GetMediaBuysRequest
        from src.core.tools.media_buy_create import _create_media_buy_impl
        from src.core.tools.media_buy_list import _get_media_buys_impl

        create_req = _make_create_request(
            packages=[
                {
                    "product_id": "guaranteed_display",
                    "budget": 5000.0,
                    "pricing_option_id": "cpm_usd_fixed",
                }
            ],
        )
        create_result = await _create_media_buy_impl(req=create_req, identity=mb_identity)
        assert create_result.status == "completed", f"Create failed: {create_result}"
        media_buy_id = create_result.media_buy_id

        # Use explicit status_filter to include all statuses — newly created media buys
        # may be pending_creatives (no creatives) or pending_start (future start), not active
        all_statuses = [
            MediaBuyStatus.active,
            MediaBuyStatus.pending_creatives,
            MediaBuyStatus.pending_start,
            MediaBuyStatus.completed,
            MediaBuyStatus.paused,
        ]
        get_req = GetMediaBuysRequest(
            media_buy_ids=[media_buy_id],
            status_filter=all_statuses,
        )
        response = _get_media_buys_impl(get_req.model_copy(update={"include_snapshot": True}), identity=mb_identity)

        assert len(response.media_buys) == 1, (
            f"Expected 1 media buy but got {len(response.media_buys)}. Errors: {response.errors}"
        )
        mb_response = response.media_buys[0]
        assert mb_response.media_buy_id == media_buy_id
        assert len(mb_response.packages) >= 1

        # With include_snapshot=True, each package must have either snapshot data
        # or a snapshot_unavailable_reason explaining why it is missing
        for pkg in mb_response.packages:
            has_snapshot = pkg.snapshot is not None
            has_reason = pkg.snapshot_unavailable_reason is not None
            assert has_snapshot or has_reason, (
                f"Package {pkg.package_id}: include_snapshot=True but neither "
                f"snapshot nor snapshot_unavailable_reason is set"
            )

    @pytest.mark.parametrize(
        ("persisted_status", "expected"),
        [
            ("completed", "completed"),
            ("paused", "paused"),
            ("rejected", "rejected"),
            ("canceled", "canceled"),
        ],
    )
    @pytest.mark.asyncio
    async def test_persisted_status_authoritative_over_flight_window(
        self, mb_tenant, mb_principal, mb_products, mb_identity, persisted_status, expected
    ):
        """Regression : list_media_buys must report the persisted
        MediaBuy.status for terminal/explicit lifecycle states even when the
        media buy's flight window covers today.

        Identical defect to (fixed in _get_target_media_buys):
        terminal states are lifecycle decisions and cannot be re-derived from
        flight dates. Before the fix, _compute_status recomputed status purely
        from dates, so a completed/paused/rejected/canceled buy whose flight
        window spans today was incorrectly reported as 'active'.
        """
        from src.core.database.repositories import MediaBuyUoW
        from src.core.schemas import GetMediaBuysRequest
        from src.core.tools.media_buy_create import _create_media_buy_impl
        from src.core.tools.media_buy_list import _get_media_buys_impl

        create_req = _make_create_request(
            start_time=_future(1),
            end_time=_future(8),
            packages=[
                {
                    "product_id": "guaranteed_display",
                    "budget": 5000.0,
                    "pricing_option_id": "cpm_usd_fixed",
                }
            ],
        )
        create_result = await _create_media_buy_impl(req=create_req, identity=mb_identity)
        assert create_result.status == "completed", f"Create failed: {create_result}"
        media_buy_id = create_result.media_buy_id

        # Persist a terminal/explicit lifecycle status AND a flight window that
        # spans "today" (started yesterday, ends in a week). Date-derivation
        # would report this buy as 'active'; the persisted status must win.
        now = datetime.now(UTC)
        with MediaBuyUoW(mb_identity.tenant_id) as uow:
            assert uow.media_buys is not None
            updated = uow.media_buys.update_fields(
                media_buy_id,
                status=persisted_status,
                start_date=(now - timedelta(days=1)).date(),
                end_date=(now + timedelta(days=7)).date(),
                start_time=now - timedelta(days=1),
                end_time=now + timedelta(days=7),
            )
            assert updated is not None
        # MediaBuyUoW auto-commits on clean context exit.

        get_req = GetMediaBuysRequest(
            media_buy_ids=[media_buy_id],
            status_filter=[
                MediaBuyStatus.active,
                MediaBuyStatus.pending_creatives,
                MediaBuyStatus.pending_start,
                MediaBuyStatus.completed,
                MediaBuyStatus.paused,
                MediaBuyStatus.rejected,
                MediaBuyStatus.canceled,
            ],
        )
        response = _get_media_buys_impl(get_req, identity=mb_identity)

        assert len(response.media_buys) == 1, (
            f"Expected 1 media buy but got {len(response.media_buys)}. Errors: {response.errors}"
        )
        mb_response = response.media_buys[0]
        assert mb_response.media_buy_id == media_buy_id
        # SDK 5.7: MediaBuyStatus is plain Enum, not StrEnum; normalize for comparison
        actual_status = mb_response.status.value if hasattr(mb_response.status, "value") else str(mb_response.status)
        assert actual_status == expected, (
            f"Persisted status {persisted_status!r} must be authoritative; "
            f"got {mb_response.status} for a buy whose flight window covers today"
        )


# ---------------------------------------------------------------------------
# UNSPECIFIED: DB-dependent paths
# ---------------------------------------------------------------------------


class TestCreateMediaBuyPrincipalResolution:
    """UC-002: principal resolution from DB."""

    @pytest.mark.asyncio
    async def test_principal_not_found_returns_error(self, mb_tenant, mb_principal, mb_products):
        """UC-002-A02: principal not in DB returns error in response.

        Covers: UC-002-EXT-I-02
        Integration equivalent of UNSPECIFIED test_missing_principal_returns_error_response.
        Uses mb_principal to ensure setup is complete (at least one principal exists),
        but passes a different nonexistent principal_id.
        """
        from src.core.tools.media_buy_create import _create_media_buy_impl

        identity = _make_identity(
            principal_id="nonexistent_principal_xyz",
            tenant_id=mb_tenant["tenant_id"],
            tenant=mb_tenant,
        )
        req = _make_create_request()

        with pytest.raises(AdCPAuthenticationError):
            await _create_media_buy_impl(req=req, identity=identity)


class TestCreateMediaBuyFullRoundtrip:
    """End-to-end create -> query roundtrip."""

    @pytest.mark.asyncio
    async def test_create_roundtrip_db_persistence(self, mb_tenant, mb_principal, mb_products, mb_identity):
        """Create a media buy and verify all fields persisted in DB."""
        from src.core.tools.media_buy_create import _create_media_buy_impl

        start = _future(2)
        end = _future(10)
        req = _make_create_request(
            brand={"domain": "roundtrip.test.com"},
            start_time=start,
            end_time=end,
            packages=[
                {
                    "product_id": "guaranteed_display",
                    "budget": 7500.0,
                    "pricing_option_id": "cpm_usd_fixed",
                }
            ],
        )

        result = await _create_media_buy_impl(req=req, identity=mb_identity)
        assert result.status == "completed", f"Create failed: {result}"
        media_buy_id = result.media_buy_id

        with get_db_session() as session:
            mb = session.scalars(select(MediaBuy).where(MediaBuy.media_buy_id == media_buy_id)).first()
            assert mb is not None
            assert mb.principal_id == mb_principal["principal_id"]
            assert mb.tenant_id == mb_tenant["tenant_id"]
            assert mb.currency == "USD"
            assert mb.budget == 7500.0
            assert mb.raw_request is not None

            packages = session.scalars(select(DBMediaPackage).where(DBMediaPackage.media_buy_id == media_buy_id)).all()
            assert len(packages) == 1
            pkg = packages[0]
            # product_id is stored inside package_config (JSON), not as a direct column
            assert pkg.package_config.get("product_id") == "guaranteed_display"


class TestUpdateMediaBuyOwnership:
    """UC-003 ext-c: ownership verification."""

    @pytest.mark.asyncio
    async def test_ownership_mismatch_rejected(self, mb_tenant, mb_principal, mb_products, mb_identity, integration_db):
        """UC-003-OW01: a non-owner gets the absent-buy answer, MEDIA_BUY_NOT_FOUND.

        Covers: UC-003-EXT-C-01
        Integration equivalent of UNSPECIFIED test_ownership_mismatch_rejected.
        """
        from src.core.database.models import Principal
        from src.core.tools.media_buy_create import _create_media_buy_impl
        from src.core.tools.media_buy_update import _update_media_buy_impl

        req = _make_create_request()
        result = await _create_media_buy_impl(req=req, identity=mb_identity)
        assert result.status == "completed"
        media_buy_id = result.media_buy_id

        # Create a different principal
        other_pid = f"other_principal_{uuid.uuid4().hex[:8]}"
        with get_db_session() as session:
            other_principal = Principal.with_token(
                plaintext_token_for(other_pid),
                tenant_id=mb_tenant["tenant_id"],
                principal_id=other_pid,
                name="Other Advertiser",
                platform_mappings={"mock": {"id": "other_adv"}},
                created_at=datetime.now(UTC),
            )
            session.add(other_principal)
            session.commit()

        other_identity = _make_identity(
            principal_id=other_pid,
            tenant_id=mb_tenant["tenant_id"],
            tenant=mb_tenant,
        )
        update_req = UpdateMediaBuyRequest(
            account={"account_id": "acct_test"},
            idempotency_key="test-idem-key-0001",
            media_buy_id=media_buy_id,
            paused=True,
        )

        # Ownership mismatch answers as an absent buy does: L1/security.mdx (3.2.7) forbids
        # a body that distinguishes "unauthorized" from "not found".
        with pytest.raises(AdCPMediaBuyNotFoundError):
            _update_media_buy_impl(req=update_req, identity=other_identity)


class TestUpdateMediaBuyAdapterError:
    """UC-003 ext-o: adapter failure."""

    @pytest.mark.asyncio
    async def test_adapter_network_error(self, mb_tenant, mb_principal, mb_products, mb_identity):
        """UC-003-AF01: adapter failure returns error.

        Covers: UC-003-EXT-O-01
        Integration equivalent of UNSPECIFIED test_adapter_network_error.
        """
        from src.core.tools.media_buy_create import _create_media_buy_impl
        from src.core.tools.media_buy_update import _update_media_buy_impl

        req = _make_create_request()
        result = await _create_media_buy_impl(req=req, identity=mb_identity)
        assert result.status == "completed"
        media_buy_id = result.media_buy_id

        # Move the buy to 'active' so 'pause' passes the state-machine gate and
        # actually reaches the adapter — a pending_creatives buy (no creatives)
        # rejects 'pause' with AdCPGoneError BEFORE any adapter call, so the
        # network-failure path would never be exercised (#1417).
        from src.core.database.repositories.uow import MediaBuyUoW

        with MediaBuyUoW(mb_tenant["tenant_id"]) as uow:
            buy = uow.media_buys.get_by_id(media_buy_id)
            assert buy is not None
            buy.status = "active"
            # MediaBuyUoW auto-commits on clean exit

        # Mock adapter to simulate network failure
        with patch("src.core.tools.media_buy_update.build_adapter") as mock_get_adapter:
            mock_adapter = MagicMock()
            mock_adapter.update_media_buy.side_effect = ConnectionError("Simulated network failure")
            mock_adapter.manual_approval_required = False
            mock_adapter.manual_approval_operations = []
            mock_get_adapter.return_value = mock_adapter

            update_req = UpdateMediaBuyRequest(
                account={"account_id": "acct_test"},
                idempotency_key="test-idem-key-0001",
                media_buy_id=media_buy_id,
                paused=True,
            )
            # The pause path calls adapter.update_media_buy() with no local try/except
            # and _update_media_buy_impl has no outer handler, so the adapter's
            # ConnectionError propagates to the caller. Assert that deterministically
            # OUTSIDE any catch-all (#1417: the prior try/except swallowed
            # both the propagated error and the unreachable assert, making this vacuous).
            with pytest.raises(ConnectionError, match="Simulated network failure"):
                _update_media_buy_impl(req=update_req, identity=mb_identity)


class TestUpdateMediaBuyMissingPackageId:
    """UC-003 ext-h: a package update entry lacking package_id (and buyer_ref) is rejected."""

    def test_package_update_without_identifier_is_rejected(self):
        """UC-003-H01: a package update with no package_id raises INVALID_REQUEST.

        Covers: UC-003-EXT-H-01
        The request-shape validator (_validate_package_update_shape) enforces
        PRE-BIZ7 (package XOR identification): a package entry must carry a
        package_id (or buyer_ref). Missing both raises AdCPInvalidRequestError
        (wire INVALID_REQUEST). Live wire coverage: BDD @T-UC-003-ext-h.

        The validator raises a PYDANTIC error, not a typed one: it runs inside pydantic,
        which FastMCP drives through a TypeAdapter BEFORE the tool body, and a typed error
        raised there reached the buyer as a masked prose ToolError with no envelope. The
        typed AdCPInvalidRequestError is produced by the TRANSPORT BOUNDARY, one frame
        above every construction site, so what is asserted here is the rejection itself and
        the field path production derives from it -- the value that becomes error.field.
        """
        from src.core.schemas import UpdateMediaBuyRequest

        # Graded on the pydantic rejection and the FIELD PATH production derives from it.
        # This used to open adcp_validation_boundary itself to reproduce what the transports
        # did; they no longer do, so the wrapper simulated a frame that is gone. The typed
        # error and its code are produced at the transport boundary and graded there
        # (tests/unit/test_validation_error_at_the_boundary.py).
        with pytest.raises(ValidationError) as exc_info:
            UpdateMediaBuyRequest(
                account={"account_id": "acct_test"},
                idempotency_key="test-idem-key-0001",
                media_buy_id="mb_x",
                packages=[{"budget": 5000.0}],
            )
        # core/error.json: `field` is JSONPath-lite and request-rooted ('packages[0].targeting'),
        # so the buyer is told WHICH package is missing the identifier.
        assert first_validation_error_field(exc_info.value) == "packages[0].package_id", (
            f"expected the request-rooted path, got {first_validation_error_field(exc_info.value)!r}"
        )

    def test_package_update_with_buyer_ref_but_no_package_id_is_rejected(self):
        """UC-003-H02: a package update identified by buyer_ref (not package_id) is
        STILL rejected — buyer_ref is not accepted as a package identifier (gap G38).

        Covers: UC-003-EXT-H-02
        Distinct input from H-01 (which supplies NEITHER identifier): here buyer_ref
        IS present but package_id is absent. _validate_package_update_shape checks only
        ``package_id`` and never resolves the package by buyer_ref, so it raises
        AdCPInvalidRequestError (wire INVALID_REQUEST). This documents the known gap
        G38 (docs/test-obligations/UC-003-update-media-buy.md): the update path does
        not support buyer_ref-based package identification.

        The rejection now happens EARLIER than the shape validator. ``buyer_ref`` is not a
        declared property of the pinned ``package-update.json``, so the accepted-shape strip
        on ``BuyerRequest`` refuses the request before ``_validate_package_update_shape``
        ever runs, raising ``AdCPInvalidRequestError`` (wire INVALID_REQUEST). The gap this
        documents is unchanged -- the update path still does not resolve a package by
        buyer_ref -- and so is the buyer-visible outcome; only the layer that produces it
        moved.
        """
        from src.core.exceptions import AdCPInvalidRequestError
        from src.core.schemas import UpdateMediaBuyRequest

        with pytest.raises(AdCPInvalidRequestError):
            UpdateMediaBuyRequest(
                account={"account_id": "acct_test"},
                idempotency_key="test-idem-key-0001",
                media_buy_id="mb_x",
                packages=[{"buyer_ref": "pkg_ref_1", "budget": 5000.0}],
            )


class TestGetMediaBuysStatusIsDateRefined:
    """get_media_buys date-refines the generic serving state against the flight window (AdCP 3.1 GA).

    Core invariant (GA protocol lifecycle, docs/media-buy/media-buys/lifecycle.mdx):
    the serving-state transitions are flight-date-driven — `pending_start` before the
    flight starts, `active` within the window, `completed` after it ends. A past-end
    'active'-persisted buy reports 'completed' at read time; only terminal/explicit
    states (paused/rejected/canceled) are returned verbatim. Shared with
    get_media_buy_delivery via resolve_canonical_status (#1545 supersedes the earlier
    #1417 persisted-authoritative read; the GA state machine defines active->completed
    at flight end). This is the SAME answer the update response now gives (both
    delegate to _compute_status), so the read and write paths agree.
    """

    def test_past_end_active_buy_reports_completed(self, integration_db):
        from datetime import date

        from src.core.schemas import GetMediaBuysRequest
        from src.core.tools.media_buy_list import _get_media_buys_impl
        from tests.factories import MediaBuyFactory
        from tests.harness.media_buy_dual import MediaBuyDualEnv

        # MediaBuyDualEnv binds the ORM factory session and provides real ORM
        # tenant/principal so the seeded buy is owned by the calling identity.
        with MediaBuyDualEnv() as env:
            tenant, principal, _product, _ = env.setup_media_buy_data()
            # Persisted 'active', flight ended years ago (scheduler has not yet run).
            buy = MediaBuyFactory(
                tenant=tenant,
                principal=principal,
                status="active",
                start_date=date(2020, 1, 1),
                end_date=date(2020, 12, 31),
            )
            env._commit_factory_data()

            get_req = GetMediaBuysRequest(
                media_buy_ids=[buy.media_buy_id],
                status_filter=[MediaBuyStatus.active, MediaBuyStatus.completed],
            )
            response = _get_media_buys_impl(get_req, identity=env.identity)

        assert len(response.media_buys) == 1, f"Expected the buy; errors: {response.errors}"
        assert response.media_buys[0].status == MediaBuyStatus.completed, (
            "past-end 'active'-persisted buy must date-refine to 'completed' per the GA state "
            "machine (active->completed at flight end) via the shared resolver, agreeing with "
            "delivery and the update path, NOT report persisted 'active'"
        )
