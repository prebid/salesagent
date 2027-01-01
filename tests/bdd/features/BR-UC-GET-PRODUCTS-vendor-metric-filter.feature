# Manual feature: which products a required_vendor_metrics filter selects. Sibling of
# BR-UC-GET-PRODUCTS-format-id-filter.feature and built the same way — the scenarios store
# REAL products rows and read the REAL wire, on every transport.

Feature: A required_vendor_metrics filter on get_products selects on the vendor metrics a product declares
  As a Buyer Agent
  I want filters.required_vendor_metrics to return only products reporting the vendor metrics I need
  So that I do not buy inventory whose measurement I cannot use

  # core/product-filters.json, on required_vendor_metrics: each entry pins a `vendor`, a
  # `metric_id`, or both. Pins within one entry are conjunctive (one declared metric must
  # satisfy all of them), and a product must satisfy EVERY entry. A product that satisfies
  # none is left out; that is a filter result, not an error. An entry pinning neither
  # member selects nothing in particular and is refused.
  #
  # The catalogue is one the pins can tell apart in both directions: two products share a
  # vendor, three share a metric_id, and one declares no vendor metrics at all, so a filter
  # that ignored either pin, or ignored the filter altogether, returns a different set.
  #
  # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/product-filters.json property=required_vendor_metrics

  Background:
    Given a tenant is configured for product discovery
    And the seller stores products declaring vendor metrics from two vendors and one declaring none

  @T-UC-GET-PRODUCTS-vendor-metric-filter-vendor-pin @vendor_metric_filter @requires_db
  Scenario: a vendor pin selects only the products declaring a metric from that vendor
    When the buyer requests products requiring vendor metrics [{"vendor": {"domain": "attention.example"}}]
    Then the buyer receives exactly the products "attention, attention_and_lift"

  @T-UC-GET-PRODUCTS-vendor-metric-filter-metric-pin @vendor_metric_filter @requires_db
  Scenario: a metric_id pin selects the products declaring that metric from any vendor
    When the buyer requests products requiring vendor metrics [{"metric_id": "attention_units"}]
    Then the buyer receives exactly the products "attention, attention_and_lift, other_vendor_same_metric"

  @T-UC-GET-PRODUCTS-vendor-metric-filter-conjunction @vendor_metric_filter @requires_db
  Scenario Outline: <rule>
    When the buyer requests products requiring vendor metrics <pins>
    Then the buyer receives exactly the products "<selected>"
    # Row 1: "attention_and_lift" declares panel.example and declares attention_units, but
    # on two DIFFERENT metrics, so pins compared separately would select it.
    # Row 2: "attention" satisfies the first entry only, so entries ORed would select it.

    Examples:
      | rule                                                  | pins                                                                                                                                      | selected                 |
      | both pins of one entry must match one declared metric | [{"vendor": {"domain": "panel.example"}, "metric_id": "attention_units"}]                                                                 | other_vendor_same_metric |
      | every entry must be satisfied                         | [{"vendor": {"domain": "attention.example"}, "metric_id": "attention_units"}, {"vendor": {"domain": "panel.example"}, "metric_id": "brand_lift"}] | attention_and_lift       |

  @T-UC-GET-PRODUCTS-vendor-metric-filter-no-match @vendor_metric_filter @requires_db
  Scenario: a filter no product satisfies returns an empty list, not an error
    When the buyer requests products requiring vendor metrics [{"vendor": {"domain": "nobody.example"}}]
    Then the buyer receives no products

  @T-UC-GET-PRODUCTS-vendor-metric-filter-empty-entry @vendor_metric_filter @requires_db
  Scenario: an entry pinning neither vendor nor metric_id is refused
    When the buyer requests products requiring vendor metrics [{}]
    Then the response contains error code INVALID_REQUEST
    And the response should indicate a correctable failure
