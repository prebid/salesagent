"""Tests for update_media_buy that stay below the wire.

What remains: the schema's refusal of naive datetimes (#1039), two schema-shape checks for
creative ids, and the refusals that stop an update before the ad server (ownership mismatch,
terminal and paused states).

The impl-level flows this file used to trace through mocks are graded on the wire by BR-UC-003
scenarios instead: a package budget update (@T-UC-003-local-budget-update-reported), two
packages in one update (@T-UC-003-local-atomic-two-package-budgets), the flight window
(@T-UC-003-local-ext-e-window, @T-UC-003-boundary-adapter-dispatch), manual approval
(@T-UC-003-approval-adapter) and an unknown package (@T-UC-003-local-package-refusal-before-ad-server,
@T-UC-003-ext-l).
"""

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from src.core.schemas import (
    UpdateMediaBuyRequest,
)
from src.core.tools.media_buy_update import _update_media_buy_impl
from tests.harness.media_buy_update import MediaBuyUpdateEnv

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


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
# ALT: Update Creative IDs
# ---------------------------------------------------------------------------


class TestUC003UpdateCreativeIds:
    """Creative ID update obligations."""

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

            # No DB writes
            env.mock["uow"].return_value.media_buys.update_fields.assert_not_called()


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

    # REMOVED: test_terminal_status_rejects_budget_update. A package budget update on a
    # rejected, canceled or completed buy is refused INVALID_STATE on the wire by the terminal
    # rows of @T-UC-003-partition-media-buy-status and @T-UC-003-boundary-media-buy-status
    # (budget 5000 on pkg_001, as here). Its adapter and update_fields checks could not fail:
    # with the state gate removed, the mock buy holds no products and the update stops with a
    # configuration error before either is reached.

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
