# Written task-lifecycle.mdx, Human Approval: internal seller review is submitted.
# Pinned source derived from SDK9.3: tag commit8d1d3244b2ef33e1aeb6cfc0d332dbd79125955e.
# RFC2529 puts the human decision before execute. Product policy combinations are
# local ungraded extensions; the optional upstream lifecycle controller is ungraded.
@T-UC-002-local-product-review
Feature: Every selected product contributes to the seller's review decision

  Scenario Outline: Selected product policies determine whether sandbox booking waits for a human
    Given a valid create_media_buy request
    And the selected products have review modes "<modes>" with tenant review <tenant_review> and connection review <connection_review>
    When the Buyer Agent sends the create_media_buy request
    Then product policy returns "<status>" with the corresponding real booking effects

    Examples:
      | modes                       | tenant_review | connection_review | status    |
      | default                     | false         | false             | submitted |
      | manual                      | false         | false             | submitted |
      | confirmation_required       | false         | false             | submitted |
      | automatic                   | false         | false             | completed |
      | automatic,manual            | false         | false             | submitted |
      | manual,automatic            | false         | false             | submitted |
      | automatic                   | true          | false             | submitted |
      | automatic                   | false         | true              | submitted |

  Scenario Outline: Every selected product is validated before review aggregation
    Given a valid create_media_buy request
    And the selected products have review modes "<modes>" with tenant review <tenant_review> and connection review false
    When the Buyer Agent sends the create_media_buy request
    Then the invalid selected product at position <position> is refused before booking

    Examples:
      | modes             | tenant_review | position |
      | manual,invalid    | false         | 1        |
      | automatic,invalid | true          | 1        |
      | invalid,automatic | false         | 0        |

  Scenario Outline: Inline creatives remain in the library for valid automatic and human-review requests
    Given a valid create_media_buy request
    And the selected products have review modes "<mode>" with tenant review false and connection review false
    And the request's package carries an inline image creative in its product's format
    When the Buyer Agent sends the create_media_buy request
    Then product policy returns "<status>" with the corresponding real booking effects
    And the product-review creative library contains 1 creatives

    Examples:
      | mode      | status    |
      | automatic | completed |
      | manual    | submitted |

  Scenario: Invalid product policy refuses an inline creative before library writes
    Given a valid create_media_buy request
    And the selected products have review modes "manual,invalid" with tenant review false and connection review false
    And the request's package carries an inline image creative in its product's format
    When the Buyer Agent sends the create_media_buy request
    Then the invalid selected product at position 1 is refused before booking
    And the product-review creative library contains 0 creatives

  Scenario: Sandbox booking refuses a Broadstreet product with no target zones
    Given a valid create_media_buy request
    And the selected products have review modes "automatic" with tenant review false and connection review false
    And the selected product has no target zones
    When the Buyer Agent sends the create_media_buy request
    Then the operation should fail with error code "VALIDATION_ERROR"
    And the seller has no media buy, placement or booking receipt
