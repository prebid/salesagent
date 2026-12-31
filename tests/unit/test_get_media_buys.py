"""Tests for get_media_buys tool implementation.

Covers:
- Status computation from date fields (pending_activation, active, completed)
- Status filtering (default: active only; explicit filters; multiple statuses)
- Filtering by media_buy_ids and buyer_refs
- Creative approval mapping (approved, rejected, pending_review)
- include_snapshot=True/False path
- Auth / missing principal handling
- Response structure matches GetMediaBuysResponse
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from adcp.types import MediaBuyStatus
from pydantic import RootModel

from src.core.exceptions import AdCPPersistedStateError
from src.core.schemas import (
    ApprovalStatus,
    CreativeApproval,
    GetMediaBuysMediaBuy,
    GetMediaBuysPackage,
    GetMediaBuysRequest,
    GetMediaBuysResponse,
    Snapshot,
    SnapshotUnavailableReason,
)
from src.core.tools.media_buy_list import (
    _compute_status,
    _fetch_target_media_buys,
    _get_media_buys_impl,
    _map_creative_status,
    _resolve_status_filter,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_identity(
    tenant_id="tenant_1",
    principal_id="principal_1",
    tenant=None,
):
    """Create a ResolvedIdentity for testing."""
    from tests.factories import PrincipalFactory

    if tenant is None:
        tenant = {"tenant_id": tenant_id, "adapter_type": "mock"}
    return PrincipalFactory.make_identity(
        principal_id=principal_id,
        tenant_id=tenant_id,
        tenant=tenant,
    )


def make_media_buy(
    media_buy_id="buy_1",
    principal_id="principal_1",
    tenant_id="tenant_1",
    start_date=date(2025, 1, 1),
    end_date=date(2025, 12, 31),
    start_time=None,
    end_time=None,
    budget=Decimal("10000"),
    currency="USD",
    raw_request=None,
    status="active",
    is_paused=False,
    revision=1,
    confirmed_at=datetime(2025, 1, 1, tzinfo=UTC),
):
    buy = MagicMock()
    buy.name = None
    buy.media_buy_id = media_buy_id
    buy.principal_id = principal_id
    buy.tenant_id = tenant_id
    buy.buyer_ref = None
    buy.start_date = start_date
    buy.end_date = end_date
    buy.start_time = start_time
    buy.end_time = end_time
    buy.budget = budget
    buy.currency = currency
    buy.raw_request = raw_request or {}
    buy.status = status
    buy.is_paused = is_paused
    buy.created_at = datetime(2025, 1, 1, tzinfo=UTC)
    buy.updated_at = datetime(2025, 1, 1, tzinfo=UTC)
    # Real column values, not MagicMocks. Both are spec-required on media_buys[] and
    # the read path now refuses a row it cannot legitimately publish, so a mock that
    # leaves them auto-generated is a row no store could ever hold.
    buy.revision = revision
    buy.confirmed_at = confirmed_at
    # This helper stands in for BOTH shapes the module handles: the ORM row the fetch
    # seam reads (``status``, the persisted column) and the ``_MediaBuyData`` carrier the
    # build loop projects (``wire_status``, the resolved answer). Tests that patch
    # ``_fetch_target_media_buys`` feed it as the latter, so it needs the resolved value
    # too. A corrupt ``status`` deliberately leaves ``wire_status`` unset-as-invalid:
    # those tests exercise refusal at the seam, which reads the persisted column.
    try:
        buy.wire_status = MediaBuyStatus(status)
    except ValueError:
        buy.wire_status = status
    return buy


def make_package(
    media_buy_id="buy_1",
    package_id="pkg_1",
    budget=Decimal("5000"),
    bid_price=None,
    package_config=None,
):
    pkg = MagicMock()
    pkg.media_buy_id = media_buy_id
    pkg.package_id = package_id
    pkg.budget = budget
    pkg.bid_price = bid_price
    pkg.package_config = package_config or {}
    return pkg


# ---------------------------------------------------------------------------
# Unit tests for pure helper functions
# ---------------------------------------------------------------------------


class TestComputeStatus:
    def test_pending_start_when_before_start(self):
        buy = make_media_buy(start_date=date(2099, 1, 1), end_date=date(2099, 12, 31))
        assert _compute_status(buy, date(2025, 6, 15)) == MediaBuyStatus.pending_start

    def test_active_when_in_flight(self):
        buy = make_media_buy(start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
        assert _compute_status(buy, date(2025, 6, 15)) == MediaBuyStatus.active

    def test_completed_when_past_end(self):
        buy = make_media_buy(start_date=date(2020, 1, 1), end_date=date(2020, 12, 31))
        assert _compute_status(buy, date(2025, 6, 15)) == MediaBuyStatus.completed

    def test_prefers_start_time_over_start_date(self):
        """start_time (if set) takes precedence over start_date."""
        buy = make_media_buy(
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            start_time=datetime(2099, 1, 1, tzinfo=UTC),
            end_time=datetime(2099, 12, 31, tzinfo=UTC),
        )
        assert _compute_status(buy, date(2025, 6, 15)) == MediaBuyStatus.pending_start

    @pytest.mark.parametrize(
        ("persisted", "expected"),
        [
            ("completed", MediaBuyStatus.completed),
            ("paused", MediaBuyStatus.paused),
            ("rejected", MediaBuyStatus.rejected),
            ("canceled", MediaBuyStatus.canceled),
        ],
    )
    def test_persisted_terminal_status_authoritative_over_flight_window(self, persisted, expected):
        """Regression : a buy persisted as a terminal/explicit
        lifecycle status must be reported with that status even when its flight
        window covers today. The persisted MediaBuy.status column is the source
        of truth — terminal states cannot be re-derived from flight dates.
        """
        buy = make_media_buy(
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            status=persisted,
        )
        assert _compute_status(buy, date(2025, 6, 15)) == expected

    def test_paused_flag_overrides_active_window(self):
        """Regression : is_paused True reports paused even when
        the flight window covers today, via the shared resolve_canonical_status."""
        buy = make_media_buy(
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            status="active",
            is_paused=True,
        )
        assert _compute_status(buy, date(2025, 6, 15)) == MediaBuyStatus.paused

    def test_approved_buy_in_flight_is_active(self):
        """A buy persisted as the generic 'approved' serving state with a flight
        window covering today is date-refined to active."""
        buy = make_media_buy(
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            status="approved",
        )
        assert _compute_status(buy, date(2025, 6, 15)) == MediaBuyStatus.active

    def test_active_buy_before_flight_is_pending_start(self):
        """The generic serving state is date-refined: an 'active' buy whose
        flight has not started yet reports pending_start."""
        buy = make_media_buy(
            start_date=date(2099, 1, 1),
            end_date=date(2099, 12, 31),
            status="active",
        )
        assert _compute_status(buy, date(2025, 6, 15)) == MediaBuyStatus.pending_start

    def test_active_buy_past_flight_is_completed(self):
        """The generic serving state is date-refined: an 'active' buy past its
        end date reports completed."""
        buy = make_media_buy(
            start_date=date(2020, 1, 1),
            end_date=date(2020, 12, 31),
            status="active",
        )
        assert _compute_status(buy, date(2025, 6, 15)) == MediaBuyStatus.completed

    def test_pre_serving_persisted_status_maps_to_pending(self):
        """Transitional pre-serving states (draft/pending_approval/...) report
        a pending status, not a date-derived one."""
        buy = make_media_buy(
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            status="pending_creatives",
        )
        assert _compute_status(buy, date(2025, 6, 15)) == MediaBuyStatus.pending_creatives


class TestResolveStatusFilter:
    def test_none_returns_active_only(self):
        result = _resolve_status_filter(None)
        assert result == {MediaBuyStatus.active}

    def test_single_status(self):
        result = _resolve_status_filter(MediaBuyStatus.completed)
        assert result == {MediaBuyStatus.completed}

    def test_list_of_statuses(self):
        result = _resolve_status_filter([MediaBuyStatus.active, MediaBuyStatus.completed])
        assert result == {MediaBuyStatus.active, MediaBuyStatus.completed}

    def test_root_model_style(self):
        """Handles RootModel wrapping a list (adcp SDK StatusFilter style)."""

        class StatusFilter(RootModel[list[MediaBuyStatus]]):
            pass

        result = _resolve_status_filter(StatusFilter([MediaBuyStatus.pending_start]))
        assert result == {MediaBuyStatus.pending_start}

    def test_invalid_value_raises_validation_error(self):
        """An unknown status_filter value is a bad request, not a 500.

        On the wire the filter arrives as bare strings; an unmapped value must
        surface as VALIDATION_ERROR (recovery correctable), never let the
        underlying ValueError escape as an INTERNAL_ERROR/500.
        """
        from src.core.exceptions import AdCPValidationError

        with pytest.raises(AdCPValidationError) as exc_info:
            _resolve_status_filter(["active", "expired"])  # "expired" is not a MediaBuyStatus
        assert exc_info.value.error_code == "VALIDATION_ERROR"
        # A single bare invalid string is rejected the same way.
        with pytest.raises(AdCPValidationError):
            _resolve_status_filter("not_a_status")


class TestFetchTargetMediaBuys:
    """status_filter applies consistently regardless of which filter key is used."""

    TODAY = date(2025, 6, 15)

    def _run(self, req, buys):
        """Run the fetch and stash the advisories it raised on ``self.advisories``."""
        mock_repo = MagicMock()
        mock_repo.get_by_principal.return_value = buys
        mock_uow = MagicMock()
        mock_uow.media_buys = mock_repo
        self.advisories: list = []
        return _fetch_target_media_buys(req, "principal_1", mock_uow, self.TODAY, self.advisories)

    def test_a_null_revision_is_refused_like_a_below_minimum_one(self):
        """The ``revision is None`` operand has an oracle now.

        Nothing graded it: deleting the operand left the suite green, because every
        other case reaches the ``< minimum`` comparison instead. A null column would
        then have gone straight into that comparison and surfaced at the buyer as a
        TypeError from inside the read path, rather than the terminal error the
        seller-side defect deserves.
        """
        corrupt = make_media_buy("buy_null_rev", start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
        corrupt.revision = None

        req = GetMediaBuysRequest(media_buy_ids=["buy_null_rev"])
        with pytest.raises(AdCPPersistedStateError):
            self._run(req, [corrupt])

    def test_named_unrenderable_row_is_refused_rather_than_omitted(self):
        """A buyer who NAMED the broken row is told it is broken, not that it is absent.

        Omitting here would answer "no such media buy" to a buyer asking about that
        exact buy. Ruling R-M1: a seller-side store defect is terminal, not a silent
        empty result.
        """
        corrupt = make_media_buy("buy_corrupt", start_date=date(2025, 1, 1), end_date=date(2025, 12, 31))
        corrupt.revision = 0

        req = GetMediaBuysRequest(media_buy_ids=["buy_corrupt"])
        with pytest.raises(AdCPPersistedStateError):
            self._run(req, [corrupt])
        assert self.advisories == [], "a refusal carries the error, not an advisory"


class TestMapCreativeStatus:
    def test_approved(self):
        assert _map_creative_status("approved") == ApprovalStatus.approved

    def test_rejected(self):
        assert _map_creative_status("rejected") == ApprovalStatus.rejected

    def test_unknown_maps_to_pending_review(self):
        assert _map_creative_status("under_review") == ApprovalStatus.pending_review
        assert _map_creative_status("") == ApprovalStatus.pending_review


# ---------------------------------------------------------------------------
# Integration-style tests for _get_media_buys_impl
# ---------------------------------------------------------------------------


@pytest.fixture
def patched_internals():
    """Patch the 5 media_buy_list internals shared by every _impl test below.

    Yields a SimpleNamespace of mocks so tests configure them as
    ``patched_internals.buys.return_value = [...]`` instead of stacking five
    @patch decorators and threading five positional parameters per test.

    Pre-configures the always-same defaults (`principal_id="principal_1"`,
    empty creative approvals) so individual tests only set what they care about.
    """
    with (
        patch("src.core.tools.media_buy_list.MediaBuyUoW") as m_uow,
        patch("src.core.tools.media_buy_list._fetch_target_media_buys") as m_buys,
        patch("src.core.tools.media_buy_list._fetch_creative_approvals") as m_approvals,
    ):
        m_approvals.return_value = {}
        yield SimpleNamespace(
            uow=m_uow,
            buys=m_buys,
            approvals=m_approvals,
        )


class TestGetMediaBuysImpl:
    """Tests for _get_media_buys_impl using mocked database."""

    def _make_request(self, **kwargs):
        return GetMediaBuysRequest(**kwargs)

    # test_missing_principal_raises_rather_than_degrading is REMOVED. It built an identity
    # with principal_id=None and asserted _get_media_buys_impl raised
    # AdCPAuthRequiredError / AUTH_MISSING itself. This is the same case
    # tests/unit/test_media_buy.py:3869 already documents removing (GMB-A02, Covers: #1651)
    # -- one copy of it survived here.
    #
    # Neither half is constructible now. A ResolvedIdentity ALWAYS carries a principal
    # (the field is required and make_identity takes no None), and the in-tool guards that
    # raised went with the rest of the re-checks when the resolver became the one place a
    # credential is judged (47d57e5d6); ruff-boundary.toml's TID251 ban forbids raising
    # AUTH_MISSING or AUTH_INVALID anywhere but the resolver.
    #
    # The conformance obligation is unchanged (#1651: a fatal auth failure must populate the
    # ENVELOPE, not answer HTTP 200 with a payload-only errors[], per
    # transport-errors.mdx :206-220) and is graded where it is decided: the resolver mints
    # the refusal for every tool and every transport at once, and the wire shape is asserted
    # by the transport-blind auth scenarios rather than once per tool.

    def test_snapshot_not_requested_when_false(self, patched_internals):
        """When include_snapshot=False, adapter.get_packages_snapshot not called."""
        buy = make_media_buy(start_date=date(2020, 1, 1), end_date=date(2099, 12, 31))
        buy.packages = [make_package()]
        patched_internals.buys.return_value = [buy]

        mock_adapter = MagicMock()
        mock_adapter.capabilities.supports_realtime_reporting = True
        mock_adapter.get_packages_snapshot = MagicMock()

        with patch("src.core.tools.media_buy_list.get_adapter", return_value=mock_adapter):
            req = self._make_request()
            _get_media_buys_impl(req.model_copy(update={"include_snapshot": False}), identity=make_identity())

        mock_adapter.get_packages_snapshot.assert_not_called()

    def test_snapshot_unavailable_when_adapter_lacks_support(self, patched_internals):
        """When include_snapshot=True but adapter lacks get_packages_snapshot, mark as unsupported."""
        buy = make_media_buy(start_date=date(2020, 1, 1), end_date=date(2099, 12, 31))
        pkg = make_package()
        buy.packages = [pkg]
        patched_internals.buys.return_value = [buy]

        mock_adapter = MagicMock()
        mock_adapter.capabilities.supports_realtime_reporting = False

        with patch("src.core.tools.media_buy_list.get_adapter", return_value=mock_adapter):
            req = self._make_request()
            response = _get_media_buys_impl(req.model_copy(update={"include_snapshot": True}), identity=make_identity())

        pkg_response = response.media_buys[0].packages[0]
        assert pkg_response.snapshot is None
        assert pkg_response.snapshot_unavailable_reason == SnapshotUnavailableReason.SNAPSHOT_UNSUPPORTED


class TestGetMediaBuysResponseStructure:
    """Tests for response schema compliance."""

    def test_response_is_serializable(self):
        """GetMediaBuysResponse can be dumped to dict without errors."""
        resp = GetMediaBuysResponse(media_buys=[], errors=None, context=None)
        data = resp.model_dump()
        assert "media_buys" in data
        assert data["media_buys"] == []

    def test_nested_serialization_roundtrip(self):
        """model_dump() recursively serializes all nested models to plain dicts.

        Guards against the Pydantic issue where model_dump() on a parent doesn't
        call custom model_dump() on nested children, leaving Pydantic model instances
        inside the dict instead of plain dicts.
        """
        now = datetime(2025, 6, 1, 12, 0, 0, tzinfo=UTC)
        resp = GetMediaBuysResponse(
            media_buys=[
                GetMediaBuysMediaBuy(
                    media_buy_id="mb_1",
                    status=MediaBuyStatus.active,
                    currency="USD",
                    total_budget=1000.0,
                    # Spec-required on media_buys[] at 3.1.1; the model enforces them
                    # now that it is grounded on the library item type.
                    confirmed_at=now,
                    revision=1,
                    packages=[
                        GetMediaBuysPackage(
                            package_id="pkg_1",
                            creative_approvals=[
                                CreativeApproval(
                                    creative_id="cr_1",
                                    approval_status=ApprovalStatus.approved,
                                ),
                            ],
                            snapshot=Snapshot(
                                as_of=now,
                                impressions=5000.0,
                                spend=100.0,
                                staleness_seconds=900,
                            ),
                        ),
                    ],
                ),
            ],
        )

        data = resp.model_dump()

        # Top level
        assert isinstance(data, dict)
        assert isinstance(data["media_buys"], list)

        # GetMediaBuysMediaBuy should be a dict, not a model instance
        mb = data["media_buys"][0]
        assert isinstance(mb, dict), f"Expected dict, got {type(mb)}"
        assert mb["media_buy_id"] == "mb_1"
        assert mb["status"] == MediaBuyStatus.active

        # GetMediaBuysPackage should be a dict
        assert isinstance(mb["packages"], list)
        pkg = mb["packages"][0]
        assert isinstance(pkg, dict), f"Expected dict, got {type(pkg)}"
        assert pkg["package_id"] == "pkg_1"

        # CreativeApproval should be a dict
        assert isinstance(pkg["creative_approvals"], list)
        approval = pkg["creative_approvals"][0]
        assert isinstance(approval, dict), f"Expected dict, got {type(approval)}"
        assert approval["creative_id"] == "cr_1"
        assert approval["approval_status"] == ApprovalStatus.approved

        # Snapshot should be a dict
        snap = pkg["snapshot"]
        assert isinstance(snap, dict), f"Expected dict, got {type(snap)}"
        assert snap["impressions"] == 5000.0

    def test_media_buy_status_values(self):
        """MediaBuyStatus enum values match AdCP spec strings."""
        assert MediaBuyStatus.pending_start.value == "pending_start"
        assert MediaBuyStatus.active.value == "active"
        assert MediaBuyStatus.completed.value == "completed"


# ---------------------------------------------------------------------------
# Security regression: internal flags must not be in request objects
# ---------------------------------------------------------------------------


class TestGetMediaBuysRequestCarriesSpecFields:
    """``include_snapshot`` is a SPEC field, so the request must carry it.

    This class previously asserted the opposite -- that GetMediaBuysRequest REJECTS
    include_snapshot, on the reasoning that "external callers must never control _impl
    behavior through the request object". AdCP 3.1.1 disagrees:
    get-media-buys-request.json declares include_snapshot (alongside include_history,
    include_webhook_activity, pagination and webhook_activity_limit), so it is buyer-facing
    request data, not an internal flag.

    The old belief was enforced by a hand-written GetMediaBuysRequest that subclassed
    SalesAgentBaseModel instead of the library type and silently dropped six spec fields.
    Restoring the inheritance made the spec's fields reachable and surfaced these tests as
    encoding the wrong contract.
    """

    def test_include_snapshot_is_accepted(self):
        """The spec declares it, so the request model must take it."""
        req = GetMediaBuysRequest(include_snapshot=True)
        assert req.include_snapshot is True, (
            "include_snapshot is declared in get-media-buys-request.json; refusing it means "
            "a spec-conformant buyer cannot ask for snapshots"
        )

    def test_include_snapshot_false_is_accepted_and_preserved(self):
        """False must round-trip as False, not be collapsed to the default."""
        req = GetMediaBuysRequest(include_snapshot=False)
        assert req.include_snapshot is False
