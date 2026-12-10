"""Pure correspondence of independently supplied GAM identity facts."""

from copy import deepcopy

import pytest

from scripts.audit.compare_payloads import ABSENT, ValuePath, value_differences
from tests.helpers.gam_replay import (
    CorrespondenceError,
    EntityKind,
    EntityRef,
    IdentityCorrespondence,
    IdentityFact,
    ReferencePath,
    build_correspondence,
    reference_paths,
    rewrite_references,
)


def test_counterparts_follow_authored_keys_and_mapped_parents_not_response_order() -> None:
    east, west = EntityRef(EntityKind.ORDER, 1), EntityRef(EntityKind.ORDER, 2)
    actual_east, actual_west = EntityRef(EntityKind.ORDER, 101), EntityRef(EntityKind.ORDER, 102)
    east_line, west_line = EntityRef(EntityKind.LINE_ITEM, 11), EntityRef(EntityKind.LINE_ITEM, 12)
    actual_east_line, actual_west_line = EntityRef(EntityKind.LINE_ITEM, 212), EntityRef(EntityKind.LINE_ITEM, 211)
    observed = [
        IdentityFact(east_line, {"name": "slot"}, {"orderId": east}),
        IdentityFact(east, {"name": "east"}),
        IdentityFact(west_line, {"name": "slot"}, {"orderId": west}),
        IdentityFact(west, {"name": "west"}),
    ]
    replayed = [
        IdentityFact(actual_west, {"name": "west"}),
        IdentityFact(actual_west_line, {"name": "slot"}, {"orderId": actual_west}),
        IdentityFact(actual_east, {"name": "east"}),
        IdentityFact(actual_east_line, {"name": "slot"}, {"orderId": actual_east}),
    ]
    original = deepcopy((observed, replayed))

    result = build_correspondence(observed, replayed)

    expected = {east: actual_east, west: actual_west, east_line: actual_east_line, west_line: actual_west_line}
    assert dict(result.forward) == expected
    assert dict(result.reverse) == {actual: before for before, actual in expected.items()}
    assert value_differences(original, (observed, replayed)) == []


def test_duplicate_authored_keys_retain_all_ambiguous_candidates() -> None:
    observed = [IdentityFact(EntityRef(EntityKind.ORDER, identifier), {"name": "same"}) for identifier in (1, 2)]
    replayed = [IdentityFact(EntityRef(EntityKind.ORDER, identifier), {"name": "same"}) for identifier in (102, 101)]

    with pytest.raises(CorrespondenceError, match="ambiguous") as failure:
        build_correspondence(observed, replayed)

    assert failure.value.path == ("objects", "order", 1, "candidates")
    assert failure.value.actual == (EntityRef(EntityKind.ORDER, 102), EntityRef(EntityKind.ORDER, 101))


@pytest.mark.parametrize("side", ["observed", "replayed"])
def test_duplicate_identifiers_cannot_overwrite_a_population(side: str) -> None:
    repeated = [IdentityFact(EntityRef(EntityKind.ORDER, 1), {"name": name}) for name in ("east", "west")]
    unique = [
        IdentityFact(EntityRef(EntityKind.ORDER, identifier), {"name": name})
        for identifier, name in ((101, "east"), (102, "west"))
    ]

    with pytest.raises(CorrespondenceError, match="duplicate") as failure:
        build_correspondence(repeated if side == "observed" else unique, repeated if side == "replayed" else unique)

    assert failure.value.path == (side, "order", 1)
    assert failure.value.expected == 1 and failure.value.actual == 2


@pytest.mark.parametrize("extra", [False, True], ids=["missing", "extra"])
def test_both_population_memberships_are_required(extra: bool) -> None:
    before = IdentityFact(EntityRef(EntityKind.ORDER, 1), {"name": "east"})
    after = IdentityFact(EntityRef(EntityKind.ORDER, 101), {"name": "east"})

    with pytest.raises(CorrespondenceError, match="extra|missing") as failure:
        build_correspondence([] if extra else [before], [after] if extra else [])

    if extra:
        assert failure.value.expected is ABSENT and failure.value.actual == after.reference
    else:
        assert failure.value.expected == before.reference and failure.value.actual is ABSENT


@pytest.mark.parametrize(
    ("before", "after", "path", "expected", "actual"),
    [
        ({"flag": True}, {"flag": 1}, ("immutable", "flag"), True, 1),
        ({"flag": False}, {"flag": 0}, ("immutable", "flag"), False, 0),
        ({"flag": None}, {}, ("immutable", "flag"), None, ABSENT),
        ({"kind": "ImageCreative"}, {"kind": "VideoCreative"}, ("immutable", "kind"), "ImageCreative", "VideoCreative"),
        ({"sizes": [1, 2]}, {"sizes": [2, 1]}, ("immutable", "sizes", 0), 1, 2),
    ],
    ids=["true-int", "false-int", "present-null", "subtype", "ordered-facts"],
)
def test_immutable_fact_drift_is_not_normalized(
    before: dict[str, object], after: dict[str, object], path: ValuePath, expected: object, actual: object
) -> None:
    observed = [IdentityFact(EntityRef(EntityKind.CREATIVE, 1), {"name": "image"}, immutable=before)]
    replayed = [IdentityFact(EntityRef(EntityKind.CREATIVE, 101), {"name": "image"}, immutable=after)]

    with pytest.raises(CorrespondenceError, match="counterpart") as failure:
        build_correspondence(observed, replayed)

    assert any(not value_differences((path, expected, actual), difference) for difference in failure.value.differences)


def test_a_matching_name_under_the_wrong_mapped_parent_is_refused() -> None:
    order, other = EntityRef(EntityKind.ORDER, 1), EntityRef(EntityKind.ORDER, 2)
    actual_order, actual_other = EntityRef(EntityKind.ORDER, 101), EntityRef(EntityKind.ORDER, 102)
    observed = [
        IdentityFact(order, {"name": "east"}),
        IdentityFact(other, {"name": "west"}),
        IdentityFact(EntityRef(EntityKind.LINE_ITEM, 11), {"name": "slot"}, {"orderId": order}),
    ]
    replayed = [
        IdentityFact(actual_order, {"name": "east"}),
        IdentityFact(actual_other, {"name": "west"}),
        IdentityFact(EntityRef(EntityKind.LINE_ITEM, 211), {"name": "slot"}, {"orderId": actual_other}),
    ]

    with pytest.raises(CorrespondenceError, match="counterpart") as failure:
        build_correspondence(observed, replayed)

    assert failure.value.path == ("objects", "line-item", 11, "candidates")
    assert (("parents", "orderId"), actual_order, actual_other) in failure.value.differences


def test_an_unobserved_parent_reference_cannot_be_invented() -> None:
    parent, actual_parent = EntityRef(EntityKind.ORDER, 1), EntityRef(EntityKind.ORDER, 101)
    observed = [IdentityFact(EntityRef(EntityKind.LINE_ITEM, 11), {"name": "slot"}, {"orderId": parent})]
    replayed = [IdentityFact(EntityRef(EntityKind.LINE_ITEM, 211), {"name": "slot"}, {"orderId": actual_parent})]

    with pytest.raises(CorrespondenceError, match="parent") as failure:
        build_correspondence(observed, replayed)

    assert failure.value.path == ("observed", "line-item", 11, "parents", "orderId")
    assert failure.value.expected == parent and failure.value.actual is ABSENT


def test_equal_numeric_ids_of_unrelated_kinds_have_independent_counterparts() -> None:
    observed = [IdentityFact(EntityRef(kind, 1), {"name": "same"}) for kind in (EntityKind.ORDER, EntityKind.CREATIVE)]
    replayed = [
        IdentityFact(EntityRef(EntityKind.CREATIVE, 201), {"name": "same"}),
        IdentityFact(EntityRef(EntityKind.ORDER, 101), {"name": "same"}),
    ]

    result = build_correspondence(observed, replayed)

    assert result.forward[EntityRef(EntityKind.ORDER, 1)] == EntityRef(EntityKind.ORDER, 101)
    assert result.forward[EntityRef(EntityKind.CREATIVE, 1)] == EntityRef(EntityKind.CREATIVE, 201)


def test_association_identity_is_its_actual_mapped_line_creative_pair() -> None:
    line, creative = EntityRef(EntityKind.LINE_ITEM, 1), EntityRef(EntityKind.CREATIVE, 2)
    actual_line, actual_creative = EntityRef(EntityKind.LINE_ITEM, 101), EntityRef(EntityKind.CREATIVE, 202)
    association = EntityRef(EntityKind.ASSOCIATION, (1, 2))
    actual_association = EntityRef(EntityKind.ASSOCIATION, (101, 202))
    observed = [
        IdentityFact(association, {}, {"lineItemId": line, "creativeId": creative}),
        IdentityFact(line, {"externalId": "package-left"}),
        IdentityFact(creative, {"name": "image"}),
    ]
    replayed = [
        IdentityFact(actual_creative, {"name": "image"}),
        IdentityFact(actual_association, {}, {"lineItemId": actual_line, "creativeId": actual_creative}),
        IdentityFact(actual_line, {"externalId": "package-left"}),
    ]

    result = build_correspondence(observed, replayed)

    assert result.forward[association] == actual_association
    assert result.reverse[actual_association] == association


def test_schema_string_ad_unit_identifiers_are_not_numeric_longs() -> None:
    observed = [
        IdentityFact(EntityRef(EntityKind.AD_UNIT, "001"), {"name": "inventory"}),
        IdentityFact(EntityRef(EntityKind.ORDER, 1), {"name": "order"}),
    ]
    replayed = [
        IdentityFact(EntityRef(EntityKind.ORDER, 101), {"name": "order"}),
        IdentityFact(EntityRef(EntityKind.AD_UNIT, "target-unit"), {"name": "inventory"}),
    ]

    result = build_correspondence(observed, replayed)

    assert result.forward[EntityRef(EntityKind.AD_UNIT, "001")] == EntityRef(EntityKind.AD_UNIT, "target-unit")
    assert result.forward[EntityRef(EntityKind.ORDER, 1)] == EntityRef(EntityKind.ORDER, 101)


def _reference_correspondence() -> IdentityCorrespondence:
    return build_correspondence(
        [IdentityFact(EntityRef(kind, 1), {"name": "owned"}) for kind in (EntityKind.ORDER, EntityKind.CREATIVE)],
        [
            IdentityFact(EntityRef(EntityKind.CREATIVE, 201), {"name": "owned"}),
            IdentityFact(EntityRef(EntityKind.ORDER, 101), {"name": "owned"}),
        ],
    )


def test_declared_request_references_preserve_unrelated_numbers_order_and_input() -> None:
    correspondence = _reference_correspondence()
    original = ([{"orderId": 1, "width": 1}, {"creativeId": 1, "flag": False}], {"numChanges": 1})
    before = deepcopy(original)
    references = [
        ReferencePath((0, 0, "orderId"), EntityKind.ORDER),
        ReferencePath((0, 1, "creativeId"), EntityKind.CREATIVE),
    ]

    actual = rewrite_references(original, references, correspondence)

    expected = ([{"orderId": 101, "width": 1}, {"creativeId": 201, "flag": False}], {"numChanges": 1})
    assert value_differences(expected, actual) == []
    assert value_differences(before, original) == []


def test_declared_wire_id_rewrites_value_and_text_without_dropping_metadata() -> None:
    correspondence = _reference_correspondence()
    original = {
        "rval": {
            "id": {"$tag": "{selected}id", "$type": "{xsd}long", "$value": 1, "$text": "1"},
            "width": {"$value": 1, "$text": "1"},
            "$order": ["id", "width"],
        }
    }
    references = [ReferencePath(("rval", "id", "$value"), EntityKind.ORDER, ("rval", "id", "$text"))]

    actual = rewrite_references(original, references, correspondence)

    expected = deepcopy(original)
    expected["rval"]["id"]["$value"] = 101
    expected["rval"]["id"]["$text"] = "101"
    assert value_differences(expected, actual) == []
    assert value_differences(original, rewrite_references(actual, references, correspondence, reverse=True)) == []


def test_an_id_from_another_kind_is_not_a_reference_fallback() -> None:
    correspondence = build_correspondence(
        [IdentityFact(EntityRef(EntityKind.ORDER, 1), {"name": "owned"})],
        [IdentityFact(EntityRef(EntityKind.ORDER, 101), {"name": "owned"})],
    )

    with pytest.raises(CorrespondenceError, match="unresolved") as failure:
        rewrite_references({"creativeId": 1}, [ReferencePath(("creativeId",), EntityKind.CREATIVE)], correspondence)

    assert failure.value.path == ("creativeId",)
    assert failure.value.expected == EntityRef(EntityKind.CREATIVE, 1) and failure.value.actual is ABSENT


@pytest.mark.parametrize("value", [None, True, "1"], ids=["null", "boolean", "string-for-long"])
def test_a_declared_long_reference_cannot_coerce_its_input(value: object) -> None:
    correspondence = _reference_correspondence()

    with pytest.raises(CorrespondenceError, match="schema") as failure:
        rewrite_references({"orderId": value}, [ReferencePath(("orderId",), EntityKind.ORDER)], correspondence)

    assert failure.value.path == ("orderId",)
    assert type(failure.value.actual) is type(value) and failure.value.actual == value


def test_an_absent_declared_reference_stays_distinct_from_null() -> None:
    correspondence = _reference_correspondence()

    with pytest.raises(CorrespondenceError, match="missing") as failure:
        rewrite_references({}, [ReferencePath(("orderId",), EntityKind.ORDER)], correspondence)

    assert failure.value.path == ("orderId",) and failure.value.actual is ABSENT


@pytest.mark.parametrize("text", ["001", "2", None], ids=["noncanonical", "wrong-id", "missing-text"])
def test_a_paired_lexical_reference_must_describe_the_same_typed_id(text: object) -> None:
    correspondence = _reference_correspondence()
    reference = ReferencePath(("id", "$value"), EntityKind.ORDER, ("id", "$text"))

    with pytest.raises(CorrespondenceError, match="lexical") as failure:
        rewrite_references({"id": {"$value": 1, "$text": text}}, [reference], correspondence)

    assert failure.value.path == ("id", "$text")
    assert failure.value.expected == "1" and failure.value.actual == text


def test_duplicate_declarations_cannot_choose_a_kind_by_last_write() -> None:
    correspondence = _reference_correspondence()
    references = [ReferencePath(("id",), kind) for kind in (EntityKind.ORDER, EntityKind.CREATIVE)]

    with pytest.raises(CorrespondenceError, match="duplicate") as failure:
        rewrite_references({"id": 1}, references, correspondence)

    assert failure.value.path == ("id",)


def test_wire_reference_paths_share_parent_and_inventory_declarations() -> None:
    row = {
        "id": {"$value": 11, "$text": "11"},
        "orderId": {"$value": 1, "$text": "1"},
        "targeting": {
            "inventoryTargeting": {
                "targetedAdUnits": [
                    {"adUnitId": {"$value": "002", "$text": "002"}},
                    {"adUnitId": {"$value": "001", "$text": "001"}},
                ]
            }
        },
        "size": {"width": {"$value": 1, "$text": "1"}},
    }

    actual = reference_paths(EntityKind.LINE_ITEM, row)

    assert actual == (
        ReferencePath(("id", "$value"), EntityKind.LINE_ITEM, ("id", "$text")),
        ReferencePath(("orderId", "$value"), EntityKind.ORDER, ("orderId", "$text")),
        ReferencePath(
            ("targeting", "inventoryTargeting", "targetedAdUnits", 0, "adUnitId", "$value"),
            EntityKind.AD_UNIT,
            ("targeting", "inventoryTargeting", "targetedAdUnits", 0, "adUnitId", "$text"),
        ),
        ReferencePath(
            ("targeting", "inventoryTargeting", "targetedAdUnits", 1, "adUnitId", "$value"),
            EntityKind.AD_UNIT,
            ("targeting", "inventoryTargeting", "targetedAdUnits", 1, "adUnitId", "$text"),
        ),
    )


def test_plain_request_paths_use_the_same_order_user_advertiser_declarations() -> None:
    row = {"advertiserId": 7, "traffickerId": 4, "numChanges": 4}

    actual = reference_paths(EntityKind.ORDER, row, wire=False, prefix=(0, 0))

    assert actual == (
        ReferencePath((0, 0, "advertiserId"), EntityKind.ADVERTISER),
        ReferencePath((0, 0, "traffickerId"), EntityKind.USER),
    )
