Feature: Targeting-aware inventory discovery

  Background:
    Given a tenant is configured for product discovery
    And the seller stores a fixed "cpm" pricing option at 5.00 "USD" with parameters none

  @T-UC-GET-PRODUCTS-brief-targeting @configured_discovery @requires_db
  Scenario: Confirm a hard country and age requirement once
    When the buyer requires US delivery for ages 18 through 44 in the brief
    Then the buyer sees the confirmed country and age range
    And the buyer receives an expiring configured product

  @T-UC-GET-PRODUCTS-exact-targeting @configured_discovery @requires_db
  Scenario: Bind exact country targeting without a redundant confirmation
    When the buyer targets the US and requires country selection
    Then the buyer receives an expiring configured product
    And the response omits the targeting confirmation

  @T-UC-GET-PRODUCTS-travel-time @configured_discovery @requires_db
  Scenario: No offered product supports travel time
    When the buyer requires travel time targeting
    Then no product satisfies the required targeting support

  @T-UC-GET-PRODUCTS-open-age @configured_discovery @requires_db
  Scenario: A valid age range outside modeled inventory has zero availability
    When the buyer targets ages 101 and above without an upper bound
    Then the configured offer forecasts zero impressions
