"""Behavioral tests for _update_media_buy_impl.

HIGH_RISK tests covering core impl flows that are most vulnerable
to breakage during FastAPI migration. Each test traces a BDD scenario
from BR-UC-003 through the impl layer.

BDD scenario cross-references:
- T-UC-003-ext-a-not-found: test_principal_not_found_returns_error
- T-UC-003-combined-update: test_combined_campaign_and_package_update
- T-UC-003-multi-package: test_multi_package_update_processes_all_packages
- T-UC-003-alt-timing + T-UC-003-ext-e: test_flight_date_validation_and_persistence
- T-UC-003-alt-budget + T-UC-003-ext-d + T-UC-003-rule-008: test_campaign_budget_validation_and_persistence
- T-UC-003-alt-manual: test_manual_approval_path_through_impl
- T-UC-003-ext-l (impl-level): test_package_not_found_returns_error
"""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from src.core.schemas import (
    UpdateMediaBuyRequest,
)
from src.core.tools.media_buy_update import _update_media_buy_impl
from tests.factories.creative import stamp_format_identity
from tests.harness.media_buy_update import MediaBuyUpdateEnv
from tests.helpers.media_buy_row_stubs import stub_package_row

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

MODULE = "src.core.tools.media_buy_update"
DB_MODULE = "src.core.database.database_session"


def _make_mock_media_buy(media_buy_id="mb_test", currency="USD", status="active"):
    """Create a mock MediaBuy database object.

    Default status is "active" so the state-machine precondition guard
    (added in ) lets all buyer actions through.
    """
    mb = MagicMock()
    mb.media_buy_id = media_buy_id
    mb.name = None
    mb.currency = currency
    mb.status = status
    mb.start_time = datetime(2025, 1, 1, tzinfo=UTC)
    mb.end_time = datetime(2025, 12, 31, tzinfo=UTC)
    return mb


def _make_mock_currency_limit(max_daily=None):
    """Create a mock CurrencyLimit with proper numeric values."""
    cl = MagicMock()
    cl.max_daily_package_spend = Decimal(str(max_daily)) if max_daily else None
    cl.min_package_budget = Decimal("0")
    return cl


# ---------------------------------------------------------------------------
# DELETED: test_principal_not_found_returns_error (BDD: T-UC-003-ext-a-not-found).
# It configured ``env.mock["principal"].return_value = None`` and expected
# _update_media_buy_impl to raise AUTH_INVALID. Neither half can happen: a protected
# tool's ``ResolvedIdentity.principal`` is ``InstanceOf[Principal]``, REQUIRED
# (src/core/resolved_identity.py:124), so the resolver has already loaded the row before
# the tool runs and there is no principal lookup left in the env to stub; and AUTH_INVALID
# is minted by the resolver alone, banned in a tool by TID251 in ruff-boundary.toml. See
# the same removal, with the same reasoning, in tests/unit/test_get_media_buys.py:427.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# HIGH_RISK Test 2: Combined campaign + package update
# BDD: T-UC-003-combined-update
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# HIGH_RISK Test 3: Multi-package update
# BDD: T-UC-003-multi-package
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# HIGH_RISK Test 4: Buyer_ref positive resolution
# BDD: T-UC-003-buyer-ref (positive path)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# HIGH_RISK Test 5: Main flow - package budget update
# BDD: T-UC-003-main
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# HIGH_RISK Test 6: Flight date validation and persistence
# BDD: T-UC-003-alt-timing + T-UC-003-ext-e (merged)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# HIGH_RISK Test 7: Campaign budget validation and persistence
# BDD: T-UC-003-alt-budget + T-UC-003-ext-d + T-UC-003-rule-008 (merged)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# HIGH_RISK Test 8: Manual approval path through impl
# BDD: T-UC-003-alt-manual
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# HIGH_RISK Test (added in refinement): Package not found at impl level
# BDD: T-UC-003-ext-l (impl-level)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# BUG: Campaign-level pause skips workflow step completion (#1041 Bug 2)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# BUG #1041: Manual approval gate creates no ObjectWorkflowMapping
# Without the mapping, the admin approval flow cannot find the media buy
# update to execute after approval. The workflow step is orphaned.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# BUG: Manual approval gate stores no request data (#1041 Bug 1)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Regression: #1039 timezone mismatch in update_media_buy
# ---------------------------------------------------------------------------


class TestTimezoneHandlingRegression:
    """Regression tests for GitHub #1039: timezone mismatch when updating dates.

    The original bug: updating only end_time caused 'can't subtract
    offset-naive and offset-aware datetimes' because the DB value for
    start_time was naive while the request value was aware.

    Fixed by:
    - Migration 3a16c5fc27ce: all datetime columns -> TIMESTAMPTZ
    - Schema validation: UpdateMediaBuyRequest rejects naive datetimes
    - Model definition: DateTime(timezone=True) on all datetime columns

    The two end-to-end halves -- an update sending only end_time, and one sending only
    start_time, the other date read from the stored buy -- are graded on a2a, mcp, rest
    and e2e_rest against a real database: @T-UC-003-boundary-end-time ("end_time after
    start_time", the requested end_time read back as stored) and
    @T-UC-003-partition-start-time / @T-UC-003-boundary-start-time ("start_time stored as
    sent"). The mocked copies of those two were deleted when an added media-buy read
    exhausted their positional get_by_id lists. The schema half stays here.
    """

    def test_schema_rejects_naive_start_time(self):
        """UpdateMediaBuyRequest must reject naive (no tzinfo) start_time.

        This is the schema-level guard that prevents #1039 from recurring.
        """
        with pytest.raises(ValidationError, match="start_time must be timezone-aware"):
            UpdateMediaBuyRequest(
                account={"account_id": "acct_test"},
                idempotency_key="test-idem-key-0001",
                media_buy_id="mb_naive",
                start_time=datetime(2025, 6, 1),  # naive — no tzinfo
            )

    def test_schema_rejects_naive_end_time(self):
        """UpdateMediaBuyRequest must reject naive (no tzinfo) end_time."""
        with pytest.raises(ValidationError, match="end_time must be timezone-aware"):
            UpdateMediaBuyRequest(
                account={"account_id": "acct_test"},
                idempotency_key="test-idem-key-0001",
                media_buy_id="mb_naive",
                end_time=datetime(2025, 6, 1),  # naive — no tzinfo
            )


# ===========================================================================
# UC-003 Obligation Coverage Tests
# Each test has a `Covers: UC-003-XXX-YY` tag in its docstring.
# ===========================================================================


# ---------------------------------------------------------------------------
# MAIN flow obligations
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ALT: Pause/Resume Campaign
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ALT: Update Timing
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ALT: Campaign-Level Budget
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ALT: Update Creative IDs
# ---------------------------------------------------------------------------


class TestUC003UpdateCreativeIds:
    """Creative ID update obligations."""

    def _setup_creative_mocks(self, env, creative_ids, statuses=None, formats=None):
        """Helper to set up creative-related mocks.

        Wires the shared creative-validation path: existence/status/format are
        resolved via ``uow.creatives.get_by_ids`` and ``uow.products.get_by_id``
        (not raw session.scalars), matching production.
        """
        mock_session = env.mock["uow"].return_value.session
        uow = env.mock["uow"].return_value

        # Media buy lookup
        mock_mb = MagicMock()
        mock_mb.media_buy_id = "mb_creative"
        uow.media_buys.get_by_id.return_value = mock_mb

        # Build creative mocks
        creatives = []
        for i, cid in enumerate(creative_ids):
            c = MagicMock()
            c.creative_id = cid
            c.status = statuses[i] if statuses else "active"
            # The four stored identity columns, through the production mapping. A MagicMock
            # answers a Mock for anything unstubbed, which is not a state they can hold.
            stamp_format_identity(c, format_id=formats[i] if formats else "display_300x250")
            creatives.append(c)

        # Creative existence/status via repository (shared validation helper).
        uow.creatives.get_by_ids.side_effect = None
        uow.creatives.get_by_ids.return_value = creatives

        # Session scalars returns creatives (legacy paths) + no existing assignments.
        mock_scalars = MagicMock()
        mock_scalars.all.return_value = creatives
        mock_scalars.first.return_value = None  # No existing assignments by default
        mock_session.scalars.return_value = mock_scalars

        # Package with product
        mock_pkg = stub_package_row(package_config={"product_id": "prod_1"})
        uow.media_buys.get_package.return_value = mock_pkg

        return mock_session, creatives

    def test_immutable_package_fields(self):
        """Schema prevents updating immutable fields like product_id.

        Covers: UC-003-ALT-UPDATE-CREATIVE-IDS-08
        """
        from src.core.schemas import AdCPPackageUpdate

        # AdCPPackageUpdate should not have a product_id override field
        # (it's inherited from library but schema constraint prevents update)
        pkg = AdCPPackageUpdate(package_id="pkg_1", creative_ids=["C1"])
        # product_id is not an updatable field; schema does not include it
        # as a first-class update field
        assert pkg.package_id == "pkg_1"
        assert pkg.creative_ids == ["C1"]

    def test_creative_model_extends_correct_adcp_type(self):
        """Creative model extends the correct adcp library Creative type.

        Covers: UC-003-ALT-UPDATE-CREATIVE-IDS-09
        """
        from adcp.types.domains.creative.list_creatives_response import (  # TODO: no stable alias in adcp.types
            Creative as LibraryCreative,
        )

        from src.core.schemas import Creative

        # Verify inheritance chain: Creative extends listing Creative (not delivery)
        assert issubclass(Creative, LibraryCreative), (
            f"Creative should extend adcp library listing Creative, but MRO is: "
            f"{[c.__name__ for c in Creative.__mro__]}"
        )


# ---------------------------------------------------------------------------
# ALT: Upload Inline Creatives
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ALT: Update Creative Assignments
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ALT: Update Targeting Overlay
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# ALT: Manual Approval Required
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-A: Authentication Error
# ---------------------------------------------------------------------------


# DELETED: class TestUC003ExtA (test_no_principal_in_context / UC-003-EXT-A-01,
# test_principal_not_found_in_database / UC-003-EXT-A-02, test_state_unchanged_on_auth_failure
# / UC-003-EXT-A-03). All three asserted that _update_media_buy_impl itself raises an auth
# refusal — AUTH_MISSING for an identity built with ``principal_id=None``, AUTH_INVALID for a
# stubbed-away principal row. A protected tool cannot reach either state:
#
#   * ``ResolvedIdentity.principal`` is ``InstanceOf[Principal]`` and REQUIRED
#     (src/core/resolved_identity.py:124) — only ``PublicIdentity.principal`` is optional, so
#     an identity handed to this tool always carries a principal the resolver already loaded;
#   * AUTH_MISSING and AUTH_INVALID are minted by the resolver ALONE, banned anywhere else by
#     TID251 in ruff-boundary.toml, so an auth refusal cannot originate in an ``_impl`` by
#     design — it is decided once, where the credential is read.
#
# The EXT-A obligations are graded where the refusal is actually decided: the resolver mints
# it for every tool and transport at once, and the wire shape is asserted by the
# transport-blind auth scenarios rather than once per tool. The "no records modified" half of
# EXT-A-03 survives for a REACHABLE refusal in TestUC003ExtC below, which asserts the same
# no-adapter-call / no-update_fields pair on an ownership mismatch — the authorization error
# a tool may raise.


# ---------------------------------------------------------------------------
# EXT-C: Ownership Mismatch
# ---------------------------------------------------------------------------


class TestUC003ExtC:
    """Ownership mismatch obligations."""

    def test_state_unchanged_on_ownership_mismatch(self):
        """Media buy remains unmodified on ownership mismatch.

        Covers: UC-003-EXT-C-02
        """
        with MediaBuyUpdateEnv(principal_id="principal_test", tenant_id="tenant_test") as env:
            env.mock["verify"].side_effect = PermissionError(
                "Principal 'principal_test' does not own media buy 'mb_not_mine'."
            )

            identity = env.identity
            req = UpdateMediaBuyRequest(
                account={"account_id": "acct_test"}, idempotency_key="test-idem-key-0001", media_buy_id="mb_not_mine"
            )

            with pytest.raises(PermissionError):
                _update_media_buy_impl(req=req, identity=identity)

            # No adapter call
            env.mock["adapter"].return_value.update_media_buy.assert_not_called()
            # No DB writes
            env.mock["uow"].return_value.media_buys.update_fields.assert_not_called()


# ---------------------------------------------------------------------------
# EXT-E: Date Range Invalid
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-F: Currency Not Supported
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-G: Daily Spend Cap Exceeded
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-H: Missing Package ID
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-I: Creative IDs Not Found
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-J: Creative Validation Failure
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-K: Creative Sync Failure
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-L: Package Not Found
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-M: Invalid Placement IDs
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-N: Insufficient Privileges
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# EXT-O: Adapter/Workflow Failure
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# State-machine precondition
# ---------------------------------------------------------------------------


class TestUC003StateMachine:
    """Terminal-state rejection and per-status action validation.

    BR-UC-003: update_media_buy MUST refuse mutations on terminal states
    (rejected, canceled, completed) and MUST refuse actions outside
    valid_actions_for_status(current_status).
    """

    @pytest.mark.parametrize("terminal_status", ["rejected", "canceled", "completed"])
    def test_terminal_status_rejects_pause(self, terminal_status):
        """Pausing a buy in any terminal status raises INVALID_STATE."""
        with MediaBuyUpdateEnv(principal_id="principal_test", tenant_id="tenant_test") as env:
            from src.core.exceptions import AdCPGoneError

            terminal_mb = _make_mock_media_buy("mb_terminal", status=terminal_status)
            env.mock["uow"].return_value.media_buys.get_by_id.return_value = terminal_mb

            identity = env.identity
            req = UpdateMediaBuyRequest(
                account={"account_id": "acct_test"},
                idempotency_key="test-idem-key-0001",
                media_buy_id="mb_terminal",
                paused=True,
            )

            with pytest.raises(AdCPGoneError) as exc_info:
                _update_media_buy_impl(req=req, identity=identity)

            assert exc_info.value.error_code == "INVALID_STATE"
            # The status is structured now, not embedded in a sentence.
            assert exc_info.value.details.current_status == terminal_status
            # No adapter call when precondition rejects
            env.mock["adapter"].return_value.update_media_buy.assert_not_called()

    @pytest.mark.parametrize("terminal_status", ["rejected", "canceled", "completed"])
    def test_terminal_status_rejects_budget_update(self, terminal_status):
        """Updating package budget in any terminal status raises INVALID_STATE."""
        with MediaBuyUpdateEnv(principal_id="principal_test", tenant_id="tenant_test") as env:
            from src.core.exceptions import AdCPGoneError

            terminal_mb = _make_mock_media_buy("mb_terminal_budget", status=terminal_status)
            env.mock["uow"].return_value.media_buys.get_by_id.return_value = terminal_mb

            identity = env.identity
            req = UpdateMediaBuyRequest(
                account={"account_id": "acct_test"},
                idempotency_key="test-idem-key-0001",
                media_buy_id="mb_terminal_budget",
                packages=[{"package_id": "pkg_001", "budget": 5000.0}],
            )

            with pytest.raises(AdCPGoneError) as exc_info:
                _update_media_buy_impl(req=req, identity=identity)

            assert exc_info.value.error_code == "INVALID_STATE"
            # No adapter call when precondition rejects
            env.mock["adapter"].return_value.update_media_buy.assert_not_called()
            # No DB writes when precondition rejects
            env.mock["uow"].return_value.media_buys.update_fields.assert_not_called()

    def test_paused_status_rejects_pause(self):
        """A paused buy rejects another pause — 'pause' is not in valid_actions for 'paused'."""
        with MediaBuyUpdateEnv(principal_id="principal_test", tenant_id="tenant_test") as env:
            from src.core.exceptions import AdCPGoneError

            paused_mb = _make_mock_media_buy("mb_paused", status="paused")
            env.mock["uow"].return_value.media_buys.get_by_id.return_value = paused_mb

            identity = env.identity
            req = UpdateMediaBuyRequest(
                account={"account_id": "acct_test"},
                idempotency_key="test-idem-key-0001",
                media_buy_id="mb_paused",
                paused=True,
            )

            with pytest.raises(AdCPGoneError) as exc_info:
                _update_media_buy_impl(req=req, identity=identity)

            # Action validation, not terminal-state: still INVALID_STATE
            assert exc_info.value.error_code == "INVALID_STATE"

    # REMOVED: test_post_action_status_derived_from_db. Its outcome -- valid_actions
    # reflecting the DB-derived post-action status rather than the requested action -- is
    # graded on real wire bytes by @T-UC-003-ext-scheduled-status in
    # BR-UC-002-media-buy-status-dual-emit.feature ("update_media_buy on a scheduled buy
    # normalizes status and reports valid_actions"), whose Thens assert
    # ``the wire media_buy_status should be "pending_start"`` and
    # ``the wire valid_actions should include "update_budget"/"cancel"``. Measured in run
    # innet_150926_1232: PASSED on a2a, mcp and rest (bdd_inprocess) and on e2e_rest
    # (bdd_e2e). The scenario drives a status the old hardcode could never produce, so it
    # grades the same fix strictly better than a mocked DB read could.
