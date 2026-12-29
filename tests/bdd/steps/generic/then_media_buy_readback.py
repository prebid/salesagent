"""The get_media_buys read-back: where a buy and its packages sit on the wire, and its revision.

Shared by every feature that reads a buy back with get_media_buys. They lived in the UC-019
step module, which ``pytest_plugins`` does not register, so other features re-declared the
steps or reached into its private helpers (#2683 review).
"""

from __future__ import annotations

from typing import Any

from pytest_bdd import parsers, then

from tests.bdd.steps._outcome_helpers import wire_dict, wire_entry_position, wire_field
from tests.bdd.steps.generic._table import bracket_list


def _resolve_media_buy_id(ctx: dict, label: str) -> str:
    """Resolve a Gherkin label to the real database media_buy_id."""
    labels = ctx.get("media_buy_labels", {})
    if label in labels:
        return labels[label]
    return label  # fallback: label IS the real ID (legacy)


def _wire_media_buy_entry(ctx: dict, mb_id: str, document: dict | None = None) -> dict:
    """Locate one seeded buy's entry in the buyer-visible wire document.

    Resolving through the Gherkin label (not the raw id) is what keeps a scenario
    that seeded several buys from silently grading whichever entry came first.
    """
    real_id = _resolve_media_buy_id(ctx, mb_id)
    doc = wire_dict(ctx) if document is None else document
    buys = doc.get("media_buys", [])
    for buy in buys:
        if buy.get("media_buy_id") == real_id:
            return buy
    raise AssertionError(
        f"Media buy '{mb_id}' (real_id={real_id}) is not in the response; "
        f"media_buys carried {[b.get('media_buy_id') for b in buys]!r}"
    )


@then(parsers.parse('the media buy "{mb_id}" revision should be {expected:d}'))
def then_media_buy_revision_equals(ctx: dict, mb_id: str, expected: int) -> None:
    """Assert the buy's wire revision is exactly the expected integer."""
    buy = _wire_media_buy_entry(ctx, mb_id)
    assert buy.get("revision") == expected, (
        f"Expected media buy '{mb_id}' revision {expected} on the wire, got {buy.get('revision')!r}"
    )


@then(parsers.parse('the media buy "{mb_id}" valid_actions set should equal {expected_actions}'))
def then_media_buy_valid_actions_set_equal(ctx: dict, mb_id: str, expected_actions: str) -> None:
    """Compare the buyer-visible valid_actions set with the scenario's expected values."""
    expected = bracket_list(expected_actions)
    actual = _wire_media_buy(ctx, mb_id).get("valid_actions")
    assert isinstance(actual, list), f"Expected valid_actions array on the wire, got {actual!r}"
    assert sorted(actual) == sorted(expected), f"valid_actions for {mb_id!r}: {actual!r} != {expected!r}"


def _is_wire_integer(value: Any) -> bool:
    """Whether a wire value is an integer in the sense the pinned schema means.

    The obligation is JSON Schema's ``"type": "integer"``, which is a statement
    about the NUMBER (Draft 6+: a number with zero fractional part), not about the
    Python type the transport happened to decode it into. That distinction is
    load-bearing here: A2A frames its DataPart as a protobuf ``Struct``, whose only
    numeric kind is ``number_value`` (a double), so an integer field arrives as
    ``1.0`` on A2A and ``1`` on MCP. Asserting ``isinstance(int)`` would fail the
    a2a branch of every revision scenario over a framing detail while letting a real
    fractional revision through on MCP; this rejects ``1.5`` and ``"1"`` on both.
    """
    return isinstance(value, (int, float)) and not isinstance(value, bool) and float(value).is_integer()


@then("every returned media buy should include an integer revision field")
def then_every_buy_has_integer_revision(ctx: dict) -> None:
    """Sweep EVERY returned buy for an integer revision — not just the first."""
    buys = wire_dict(ctx).get("media_buys", [])
    assert buys, "No media buys were returned, so 'every returned media buy' asserts nothing"
    for buy in buys:
        assert "revision" in buy, (
            f"media buy {buy.get('media_buy_id')!r} carries no revision key; "
            f"the pinned item schema requires it (keys: {sorted(buy)})"
        )
        revision = buy["revision"]
        assert _is_wire_integer(revision), (
            f"media buy {buy.get('media_buy_id')!r} revision {revision!r} ({type(revision).__name__}) is not an "
            'integer; the pinned item schema types it "integer"'
        )


@then("every revision should be >= 1")
def then_every_revision_at_least_one(ctx: dict) -> None:
    """Sweep EVERY returned buy against the schema minimum of 1."""
    buys = wire_dict(ctx).get("media_buys", [])
    assert buys, "No media buys were returned, so 'every revision' asserts nothing"
    for buy in buys:
        revision = buy.get("revision")
        assert revision >= 1, (
            f"media buy {buy.get('media_buy_id')!r} revision {revision!r} is below the pinned schema minimum of 1"
        )


def _wire_media_buy_position(ctx: dict, mb_id: str) -> int:
    """Resolve a buy label to exactly one position in the buyer's document."""
    real_id = _resolve_media_buy_id(ctx, mb_id)
    return wire_entry_position(wire_field(ctx, "media_buys"), "media_buys", media_buy_id=real_id)


def _wire_package_position(ctx: dict, pkg_id: str, *, mb_id: str | None = None) -> tuple[int, int]:
    """Resolve a package to exactly one buy/package position, optionally scoped to a buy."""
    buys = wire_field(ctx, "media_buys")
    if mb_id is not None:
        buy_i = _wire_media_buy_position(ctx, mb_id)
        packages = buys[buy_i].get("packages", [])
        pkg_i = wire_entry_position(packages, f"media_buys[{buy_i}].packages", package_id=pkg_id)
        return buy_i, pkg_i

    positioned_packages = [
        ((buy_i, pkg_i), package)
        for buy_i, buy in enumerate(buys)
        for pkg_i, package in enumerate(buy.get("packages", []))
    ]
    flat_index = wire_entry_position(
        [package for _, package in positioned_packages], "media_buys[].packages", package_id=pkg_id
    )
    position, _ = positioned_packages[flat_index]
    return position


def _wire_media_buy(ctx: dict, mb_id: str) -> dict:
    """Return the media buy the buyer received on the wire, by Gherkin label.

    Refuses unless exactly one ``media_buys[]`` entry carries the label's real id.
    """
    return wire_field(ctx, "media_buys")[_wire_media_buy_position(ctx, mb_id)]


def _wire_package(ctx: dict, pkg_id: str, *, mb_id: str | None = None) -> dict:
    """Return the package the buyer received on the wire, by Gherkin label.

    ``mb_id`` scopes the search to one media buy when the step text names it;
    without it the whole document is searched, and the "exactly one" assertion
    still refuses an ambiguous match.
    """
    buy_i, pkg_i = _wire_package_position(ctx, pkg_id, mb_id=mb_id)
    return wire_field(ctx, "media_buys")[buy_i]["packages"][pkg_i]


def _reported_creative_ids(ctx: dict, pkg_id: str) -> list[str]:
    """The creatives a package's ``creative_approvals`` name on the get_media_buys wire, sorted.

    ``get_media_buys`` reports one ``creative_approvals`` entry per creative assigned to the
    package, so this is the seller's record of the package's creatives as the buyer reads it.
    """
    return sorted(approval["creative_id"] for approval in _wire_package(ctx, pkg_id).get("creative_approvals") or [])
