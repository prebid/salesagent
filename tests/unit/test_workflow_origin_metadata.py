"""Pure preservation of the immutable protocol fact inside vendor audit metadata."""

from src.core.database.repositories.workflow import _workflow_transaction_details


def test_a_vendor_audit_update_preserves_an_explicit_unknown_origin() -> None:
    before = {"adcp_initial_response_status": None}
    result = _workflow_transaction_details(
        before, {"vendor_result": "accepted"}, initial_response=False, response_data=None
    )
    assert result == {"vendor_result": "accepted", "adcp_initial_response_status": None}
    assert before == {"adcp_initial_response_status": None}


def test_an_origin_record_preserves_opaque_historical_audit_text() -> None:
    result = _workflow_transaction_details(
        "opaque historical audit", None, initial_response=True, response_data={"status": "submitted"}
    )
    assert result == {
        "legacy_transaction_details": "opaque historical audit",
        "adcp_initial_response_status": "submitted",
    }
