"""BDD binding for BR-UC-GET-PRODUCTS-vendor-metric-filter (#2986).

Which products ``filters.required_vendor_metrics`` selects, graded on the wire of every
transport. The step definitions live in
``tests/bdd/steps/domain/uc_get_products_vendor_metric_filter.py``.
"""

from __future__ import annotations

from pytest_bdd import scenarios

scenarios("features/BR-UC-GET-PRODUCTS-vendor-metric-filter.feature")
