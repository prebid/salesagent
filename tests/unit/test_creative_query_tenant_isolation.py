"""Tenant isolation of the Creative-family queries that filter by creative_id.

After the composite PK migration (bfbf084c), creative_id is no longer unique across
tenants: two tenants can hold the same creative_id, so a query that fetches a
Creative-family row by creative_id alone can return another tenant's row.

The functions that load creatives through ``CreativeRepository`` are graded with the other
repository migrations in ``test_cross_tenant_query_isolation.py``. The two query helpers
below keep their own statements, and every one of those must pin tenant_id.
"""

import pytest

from tests.unit._architecture_helpers import classes_mapping, extract_select_calls, repo_root

#: (path, function, queries): every Creative-family query the function builds, in source
#: order, each as (model, pins tenant_id). The whole list is compared, so a query that is
#: added, removed or left without its tenant filter fails the row.
_TENANT_FILTERED = [
    (
        "src/core/database/queries.py",
        "get_creative_with_latest_review",
        [("Creative", True), ("CreativeReview", True)],
    ),
    ("src/core/database/queries.py", "get_creative_reviews", [("CreativeReview", True)]),
]


@pytest.mark.parametrize(("path", "function", "queries"), _TENANT_FILTERED)
def test_every_creative_query_scopes_by_tenant(path: str, function: str, queries: list[tuple[str, bool]]) -> None:
    """Every Creative-family query in the function filters its model's tenant_id.

    ``extract_select_calls`` resolves each query's class by import and reads the tenant filter
    off that query's own filter stages; it raises for a function the file no longer holds.
    """
    # The Creative family: every mapped class that carries creative_id, whose rows a
    # creative_id alone no longer identifies.
    found = extract_select_calls(repo_root() / path, function, models=classes_mapping("creative_id"))
    assert [(query.model, query.has_tenant_filter) for query in found] == queries, (
        f"{function}() in {path} builds {found}. Each Creative-family query must filter tenant_id: "
        f"creative_id alone matches another tenant's row."
    )
