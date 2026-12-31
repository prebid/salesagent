"""Align controller-seeded product purchases with their sandbox accounts."""

from pathlib import Path

import yaml


def correct_sandbox_accounts(tree: Path) -> None:
    """Use sandbox accounts for purchases backed by controller product fixtures."""
    for name, step in (
        ("measurement_accountability", "sync_accounts"),
        ("total_budget_redistribution", "sync_account"),
        ("delivery_reporting", "sync_accounts"),
        ("billing_finality_delivery", "sync_accounts"),
    ):
        path = tree / f"protocols/media-buy/scenarios/{name}.yaml"
        board = yaml.safe_load(path.read_text(encoding="utf-8"))
        (sync,) = (s for phase in board["phases"] for s in phase["steps"] if s["id"] == step)
        (account,) = sync["sample_request"]["accounts"]
        if account.get("sandbox") is False:
            raise ValueError(f"{name} now requests a live account. Revisit the sandbox fixture.")
        if "sandbox" not in account:
            account["sandbox"] = True
            path.write_text(yaml.safe_dump(board, sort_keys=False, allow_unicode=True), encoding="utf-8")
