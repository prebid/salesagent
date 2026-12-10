Feature: Approval settings follow the seller's stored connection

  Background:
    Given an admin user is authenticated for tenant "bdd_admin_tenant"

  @T-ADMIN-CONNECTION-REVIEW-001
  Scenario Outline: Saving business rules updates the selected Google Ad Manager connection
    Given the seller with the "<key>" connection has its approval requirement switched off
    When the settings page posts the business rules form by fetch with:
      | field                 | value |
      | human_review_required | on    |
    Then the page returns status 200
    And the tenant and GAM connection both require review
    When the operator changes the order name template by JSON without a review setting
    Then the page returns status 200
    And the tenant and GAM connection both require review
    When the settings page posts the business rules form by fetch with:
      | field               | value           |
      | order_name_template | {campaign_name} |
    Then the page returns status 200
    And the tenant and GAM connection both allow automatic approval

    Examples:
      | key               |
      | google_ad_manager |
      | gam               |

  @T-ADMIN-CONNECTION-REVIEW-002
  Scenario: Saving the connection document preserves the seller's approval requirement
    Given this tenant has a configured Mock adapter
    When the settings page posts the business rules form by fetch with:
      | field                 | value |
      | human_review_required | on    |
    Then the page returns status 200
    And the tenant and Mock connection both require review
    When the operator saves the delivery simulation settings
    Then the page returns status 200
    And the tenant and Mock connection both require review
    And the saved connection uses the requested delivery profile
