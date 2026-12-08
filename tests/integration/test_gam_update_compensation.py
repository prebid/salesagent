"""A refused multi-package update restores the external mutation it already made (#2682).

Existing SDK-derived pin: AdCP 3.2.7, update_media_buy.mdx, Compatibility transaction
boundary (lines 23–30): one request is one atomic mutation; rejected updates preserve
package and MediaBuy state. The upstream total_budget_redistribution storyboard grades
successful redistribution, not a later SOAP refusal; this compensation case is ungraded.
https://github.com/adcontextprotocol/adcp/blob/v3.2.7/docs/media-buy/task-reference/update_media_buy.mdx#L23-L30

The local atomic-mutation BDD feature already checks seller rollback, but expressly permits
the first vendor mutation to stand. This contract also reads the SOAP server's held state.
Only Google's SOAP service can refuse; controllers, adapters and PostgreSQL are real.
"""

import pytest

from tests.harness.gam_update_compensation import GamUpdateCompensationEnv
from tests.harness.transport import Transport

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]


@pytest.mark.parametrize("lose_second_response", [False, True], ids=["refused", "applied-response-lost"])
def test_later_package_budget_refusal_restores_gam_goals(integration_db, lose_second_response):
    with GamUpdateCompensationEnv() as env:
        request = env.prepare_later_budget_refusal(lose_second_response=lose_second_response)
        result = env.call_via(Transport.REST, **request)

        result.assert_wire_error("AD_SERVER_UPDATE_FAILED", recovery="transient")
        env.assert_refused_budget_update_restored()


def test_failed_gam_budget_restoration_reports_internal_error_and_actual_residual_state(integration_db, caplog):
    """A refused undo cannot claim the ordinary update refusal's unchanged vendor state.

    The candidate's existing contract is INTERNAL_ERROR (500, transient), with the original
    refusal and failed restoration retained internally, never disclosed on the wire.
    """
    with GamUpdateCompensationEnv() as env:
        request = env.prepare_later_budget_refusal(fail_restoration=True)
        result = env.call_via(Transport.REST, **request)

        result.assert_wire_error("INTERNAL_ERROR", recovery="transient")
        assert result.envelope["status_code"] == 500
        wire = str(result.error_envelope())
        assert "ServerError.SERVER_ERROR" not in wire
        assert "PermissionError.PERMISSION_DENIED" not in wire
        assert "GAM restoration" not in wire
        env.assert_failed_budget_restoration_state()
        env.assert_failed_restoration_log(caplog.text)
