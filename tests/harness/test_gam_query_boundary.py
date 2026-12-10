"""The finite stand-in query grammar must never ignore unsupported input."""

import pytest
from googleads import ad_manager

from tests.helpers.gam_client import SoapObject, stub_gam_client


@pytest.mark.parametrize("direction", ["DESC", "desc", "dEsC"])
def test_accepted_descending_direction_orders_the_actual_rows(direction: str) -> None:
    client = stub_gam_client(line_items=[SoapObject(id=value) for value in (2, 1)])
    statement = ad_manager.StatementBuilder().Where("id IN (1,2)").OrderBy("id", ascending=False).ToStatement()
    statement["query"] = statement["query"].replace("DESC", direction)
    page = client.GetService("LineItemService").getLineItemsByStatement(statement)
    assert [row["id"] for row in page["results"]] == [2, 1]


@pytest.mark.parametrize(
    "query",
    [
        "WHERE id IN (1,garbage)",
        "WHERE id IN (1,,2)",
        "WHERE id IN (1 2)",
        "WHERE id IN ()",
        "WHERE id = 1 ORDER BY id DESC garbage",
        "WHERE id = 1 LIMIT 1 garbage",
        "WHERE id = 1 OFFSET 0 garbage",
        "WHERE id = 1 ORDER BY id ASC LIMIT 1 OFFSET 0 garbage",
        "WHERE id = 1 OFFSET 0 LIMIT 1",
    ],
)
def test_unsupported_query_tokens_are_refused_instead_of_ignored(query: str) -> None:
    client = stub_gam_client(line_items=[SoapObject(id=value) for value in (1, 2)])
    with pytest.raises(NotImplementedError):
        client.GetService("LineItemService").getLineItemsByStatement({"query": query})


@pytest.mark.parametrize("populated", [False, True])
@pytest.mark.parametrize("query", ["WHERE unmodeledField = 1", "WHERE id IN (1,2) ORDER BY unmodeledField"])
def test_unknown_fields_are_refused_even_when_a_fixture_happens_to_carry_them(populated: bool, query: str) -> None:
    client = stub_gam_client(line_items=[SoapObject(id=1, unmodeledField=1)] if populated else [])
    with pytest.raises(NotImplementedError):
        client.GetService("LineItemService").getLineItemsByStatement({"query": query})


@pytest.mark.parametrize("populated", [False, True])
def test_supported_binding_in_list_and_paging_still_work(populated: bool) -> None:
    client = stub_gam_client(line_items=[SoapObject(id=value) for value in (3, 1, 2)] if populated else [])
    page = client.GetService("LineItemService").getLineItemsByStatement(
        {
            "query": "WHERE id IN (:first, 2, 3) ORDER BY id ASC LIMIT 1 OFFSET 1",
            "values": [{"key": "first", "value": {"value": 1, "xsi_type": "NumberValue"}}],
        }
    )
    assert [row["id"] for row in page["results"]] == ([2] if populated else [])
    assert page["totalResultSetSize"] == (3 if populated else 0)
    assert page["startIndex"] == 1


@pytest.mark.parametrize("populated", [False, True])
def test_unmodeled_delete_association_action_is_refused_before_any_mutation(populated: bool) -> None:
    from copy import deepcopy

    client = stub_gam_client()
    service = client.GetService("LineItemCreativeAssociationService")
    if populated:
        service.createLineItemCreativeAssociations([{"lineItemId": 1, "creativeId": 2}])
    before = deepcopy(client.created_objects)
    statement = ad_manager.StatementBuilder().Where("lineItemId = 1").ToStatement()
    with pytest.raises(NotImplementedError):
        service.performLineItemCreativeAssociationAction({"xsi_type": "DeleteLineItemCreativeAssociations"}, statement)
    assert client.created_objects == before
