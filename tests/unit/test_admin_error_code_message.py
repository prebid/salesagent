"""The shared admin error line excludes approval-only and private details."""

from src.admin.utils.helpers import approval_error_lines, error_code_message
from src.core.errors.details import ErrorProblem, ValidationDetails
from src.core.exceptions import AdCPValidationError


def test_error_code_message_keeps_approval_details_out_of_the_shared_line() -> None:
    error = AdCPValidationError(
        field="packages[0]",
        details=ValidationDetails(
            problems=[ErrorProblem(subject_type="package", subject_id="package-123", code="INVALID_STATE")]
        ),
        internal_detail=RuntimeError("private upstream response"),
    )

    line = error_code_message(error)

    code, separator, message = line.partition(": ")
    assert (code, separator) == ("VALIDATION_ERROR", ": ")
    assert message == error.message
    assert approval_error_lines(error) == [line, "field packages[0]", "package package-123 INVALID_STATE"]
    assert "private upstream response" not in line
