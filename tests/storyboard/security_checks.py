"""Security storyboards a conformance run must execute and pass.

TRACK_ORDER in the SDK omits "security" from the per-step record.
The summary still reports both failures and the executed storyboard IDs.
"""

from __future__ import annotations

from typing import Any

REQUIRED_SECURITY = frozenset({"comply_controller_mode_gate", "security_baseline"})


def require_security_checks(protocol: str, summary: dict[str, Any], checks: list[dict[str, Any]]) -> None:
    """Grade a failed or unexecuted required security storyboard as a lost pass."""
    for check in checks:
        if check["storyboard_id"] in REQUIRED_SECURITY:
            check.update(status="fail", reason_kind="lost_pass")
    for missing in sorted(REQUIRED_SECURITY.difference(summary.get("storyboards_executed", []))):
        checks.append(
            {
                "protocol": protocol,
                "track": "security",
                "storyboard_id": missing,
                "step_id": "required_execution",
                "status": "fail",
                "reason_kind": "lost_pass",
                "reason": "The runner did not execute this required security storyboard.",
            }
        )
