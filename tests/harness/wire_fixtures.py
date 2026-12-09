"""Captured-result factories for pure harness reader tests, never buyer-wire proof.

Success and error are distinct delivery outcomes. A success fixture declares the
actual delivery seam's positive has_wire even when capture is missing, so a reader
must reject a missing body rather than reconstruct it. An error fixture retains
its actual error-envelope declaration. Neither factory serializes a payload.

The constructor-policy guard in test_harness_wire_response.py deliberately keeps
its own constructions: routing that guard through the fabricator it inventories
would grade itself. Other reader controls use these canonical fixture owners.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from tests.harness.transport import TransportResult


def wire_success_result(wire_response: dict[str, Any] | None, *, payload: BaseModel | None = None) -> TransportResult:
    """A delivered success for pure reader checks, including a missing capture.

    Generic outcome-union tools deliberately have no single parsed payload model.
    The success delivery seam declares has_wire=True; a missing captured body is
    the reader's detectable capture defect, never an invitation to serialize one.
    """
    return TransportResult(has_wire=True, payload=payload, wire_response=wire_response)


def wire_error_result(
    wire_error_envelope: dict[str, Any] | None,
    *,
    error: Exception | None = None,
    envelope: dict[str, Any] | None = None,
) -> TransportResult:
    """A dispatch's error-path result, fabricated.

    Args:
        wire_error_envelope: The two-layer AdCP envelope the buyer received, or
            ``None`` for the no-wire control — the state a dispatch that never
            reached a transport leaves behind. This argument alone decides
            ``has_wire``.
        error: The exception a real dispatch would have carried. Most callers do
            not need it; supply it where the subject is what a step does with the
            error OBJECT (e.g. that it refuses a client-side one).
        envelope: Transport-specific metadata. Defaults to ``{}``, which is what
            every caller but one wants; it is a parameter because a caller
            grading the envelope-level mirror needs the same dict in both places.
    """
    return TransportResult(
        payload=None,
        envelope={} if envelope is None else envelope,
        error=error,
        wire_error_envelope=wire_error_envelope,
        # Derived, never passed in — see the module docstring.
        has_wire=wire_error_envelope is not None,
    )
