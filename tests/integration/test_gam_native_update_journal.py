"""Native request journal contracts: only the external SOAP boundary is replaced.

Lost replies and a concurrent third writer are internal executor/transaction
contracts. Existing test_gam_update_compensation grades the public wire refusal.
"""

import pytest

from src.adapters.gam.update_execution import execute_update, plan_update
from src.core.adapter_transaction import vendor_transaction
from src.core.exceptions import AdCPGamUpdateError, AdCPInternalError
from tests.harness.gam_native_update import NativeUpdateEnv

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.parametrize("same_package", [False, True], ids=["different-packages", "same-package"])
@pytest.mark.parametrize("first_pause", [False, True], ids=["budget-then-pause", "pause-then-budget"])
@pytest.mark.parametrize("fault", ["refused", "lost-write", "lost-restore"])
def test_mixed_update_restores_observed_state_after_refusal(integration_db, first_pause, fault, same_package):
    with NativeUpdateEnv() as env:
        env.arrange(first_pause=first_pause, fault=fault, same_package=same_package)
        with pytest.raises(AdCPGamUpdateError):
            execute_update(env.plan, env.manager)
        assert env.mutations >= 2, "the intended second vendor mutation was not reached"
        assert env.held == env.before


def test_concurrent_third_value_is_preserved_instead_of_overwritten(integration_db):
    with NativeUpdateEnv() as env:
        env.arrange(first_pause=False, fault="third-writer")
        with pytest.raises(AdCPInternalError):
            execute_update(env.plan, env.manager)
        assert env.held["12"]["primaryGoal"]["units"] == 3333
        assert env.held["11"]["status"] == "READY"


@pytest.mark.parametrize("first_pause", [False, True], ids=["budget-undo", "pause-undo"])
def test_refused_restoration_exposes_actual_residual_state(integration_db, first_pause, caplog):
    with NativeUpdateEnv() as env:
        env.arrange(first_pause=first_pause, fault="failed-restore")
        with pytest.raises(AdCPInternalError):
            execute_update(env.plan, env.manager)
        assert env.held["12"]["primaryGoal"]["units"] == (1000 if first_pause else 2000)
        assert env.held["11"]["status"] == ("PAUSED" if first_pause else "READY")
        identity = "11" if first_pause else "12"
        assert f"GAM restoration line_item_id={identity}" in caplog.text
        assert "PermissionError.PERMISSION_DENIED" in caplog.text
        assert "ServerError.SERVER_ERROR" in caplog.text


def test_successful_executor_transfers_undo_to_seller_transaction(integration_db):
    with NativeUpdateEnv() as env:
        env.arrange(first_pause=False, fault="none")
        # One accepted effect, then a later caller-owned persistence failure.
        env.plan = plan_update(env.plan.placed, env.plan.changes[:1], "UTC")
        with pytest.raises(RuntimeError, match="seller persistence refused"):
            with vendor_transaction():
                execute_update(env.plan, env.manager)
                assert env.held["12"]["primaryGoal"]["units"] == 2000
                raise RuntimeError("seller persistence refused")
        assert env.held == env.before
