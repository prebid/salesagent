# Broadstreet vendor response contract. Its campaign ID and field casing are internal
# to this adapter. The existing required campaign_id check grades seller configuration.
Feature: A Broadstreet campaign must have an ID before creative placement

  @T-UC-002-local-creative-kind-broadstreet-campaign-missing-id @extension @creative
  Scenario Outline: An accepted vendor response without a campaign ID stops booking
    Given a valid create_media_buy request
    And the account exists and is active
    And the Broadstreet seller books this product in zone "301" for advertiser "<advertiser>"
    And the package references the buyer's approved "display_300x250_html" creative "cr-html" whose only asset is html "<div>creative</div>"
    When the Buyer Agent sends the create_media_buy request
    Then Broadstreet receives only the campaign creation request
    And the response contains error code CONFIGURATION_ERROR
    And the response error field is campaign_id

    Examples:
      | advertiser | vendor response |
      | 790        | absent ID       |
      | 791        | null ID         |

  @T-UC-002-local-creative-kind-broadstreet-campaign-present-id @extension @creative
  Scenario Outline: Broadstreet places the creative under the campaign it returned
    Given a valid create_media_buy request
    And the account exists and is active
    And the Broadstreet seller books this product in zone "301" for advertiser "<advertiser>"
    And the package references the buyer's approved "display_300x250_html" creative "cr-html" whose only asset is html "<div>creative</div>"
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    And Broadstreet receives a placement on campaign "<campaign>" after creating its advertisement

    Examples:
      | advertiser | campaign | vendor response          |
      | 789        | 501      | string under id          |
      | 792        | 0        | numeric zero under id    |
      | 793        | 502      | numeric ID under Id      |
