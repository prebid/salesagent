# Generated from adcp-req @ a14db6e5894e781a8b2c577e86e1b136876e4915 on 2026-06-03T11:30:04Z (merge mode)

Feature: BR-UC-001 Discover Available Inventory
  As a Buyer (via Buyer Agent)
  I want to discover what advertising inventory matches my campaign requirements
  So that I can evaluate products and proceed to purchasing

  # Postconditions verified:
  #   POST-S1: Buyer knows what inventory matches their request (may be empty)
  #   POST-S2: Buyer can evaluate each product's pricing, formats, reporting_capabilities (delivery_measurement optional), and catalog match data
  #   POST-S3: Buyer sees products ordered by relevance to their brief (when buying_mode is brief)
  #   POST-S4: Buyer only sees products they are authorized to access (implementation-only — not in protocol)
  #   POST-S5: Buyer knows the discovery request completed successfully
  #   POST-S6: Buyer can evaluate publisher-recommended proposals with budget allocations
  #   POST-S7: Buyer knows whether more results are available and how to retrieve them
  #   POST-S8: Buyer knows whether catalog matching was applied and which items matched
  #   POST-S9: Buyer knows the status of each refinement request
  #   POST-S10: Buyer receives only the requested product fields when sparse field selection is used
  #   POST-F1: System state is unchanged (read-only operation)
  #   POST-F2: Buyer knows why the request failed
  #   POST-F3: Buyer knows how to fix the issue and retry

  Background:
    Given a Seller Agent is operational and accepting requests
    And a tenant exists with at least one product in the catalog



  @T-UC-001-main @main-flow @analysis-2026-03-09 @schema-v3.1
  Scenario: Main flow - brief mode discovery
    Given the Buyer is authenticated with a valid principal_id
    And the tenant brand_manifest_policy is "require_auth"
    And the tenant has an advertising_policy configured
    And the product catalog contains products with valid schema (format_ids, publisher_properties, pricing_options, reporting_capabilities)
    And the seller's AI ranks the catalog in reverse catalog order
    When the Buyer Agent sends a get_products request with:
    | field        | value                               |
    | buying_mode  | brief                               |
    | brief        | Display ads for tech audience Q4     |
    | brand        | {"domain": "acme.com"}              |
    Then the response status should be "completed"
    And the response should contain "products" array
    And each product should have product_id, name, format_ids, publisher_properties, pricing_options, and reporting_capabilities
    And the products should be ordered by relevance_score descending
    And each product should include brief_relevance explanation
    # LOCAL CORRECTION (mirror upstream in adcp-req): the title said "via MCP", but the
    # scenario is transport-independent and runs on every transport. The ranking Given makes
    # the order and brief_relevance observable: without a ranker, catalog order and no
    # explanation would pass "ordered by relevance" vacuously.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/product.json property=brief_relevance
    # POST-S1: Buyer knows what inventory matches their brief
    # POST-S2: Buyer can evaluate each product's pricing, formats, reporting_capabilities
    # POST-S3: Products ordered by relevance to brief
    # POST-S4: Only authorized products visible
    # POST-S5: Status is completed

  @T-UC-001-alt-wholesale @alternative @alt-wholesale @analysis-2026-03-09 @schema-v3.1
  Scenario: Wholesale mode - raw inventory access without curation
    Given the Buyer is authenticated with a valid principal_id
    And the product catalog contains products with valid schema (format_ids, publisher_properties, pricing_options, reporting_capabilities)
    And the seller's AI ranks the catalog in reverse catalog order
    When the Buyer Agent sends a get_products request with:
    | field        | value                    |
    | buying_mode  | wholesale                |
    | brand        | {"domain": "acme.com"}   |
    Then the response status should be "completed"
    And the response should contain "products" array
    And the products should NOT be ranked by relevance (catalog order)
    And the products should NOT include brief_relevance field
    And the response should NOT contain "proposals" array
    # LOCAL CORRECTION (mirror upstream in adcp-req): the two Givens after authentication
    # give the seller a ranker that would reorder a two-product catalog, so "catalog order"
    # and "no brief_relevance" can fail if wholesale mode were curated.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json property=buying_mode
    # POST-S1: Buyer knows what inventory is available
    # POST-S2: Buyer can evaluate pricing, formats, reporting_capabilities (delivery_measurement optional)
    # POST-S4: Only authorized products visible
    # POST-S5: Status is completed

  @T-UC-001-alt-refine @alternative @alt-refine @analysis-2026-03-09 @schema-v3.1
  Scenario: Refine mode - iterate on previous discovery results
    Given the Buyer is authenticated with a valid principal_id
    And a previous get_products response returned products and proposals
    When the Buyer Agent sends a get_products request with:
    | field        | value                                                           |
    | buying_mode  | refine                                                          |
    | refine       | [{"scope": "request", "ask": "more video options less display"}] |
    Then the response status should be "completed"
    And the response should contain "products" array
    And the response should contain "refinement_applied" array
    And each refinement_applied entry should have a "status" field
    # POST-S1: Buyer knows the updated inventory after refinement
    # POST-S5: Status is completed
    # POST-S9: Buyer knows the status of each refinement request

  @T-UC-001-alt-anonymous @alternative @alt-anonymous @analysis-2026-03-09 @schema-v3.1
  Scenario: Anonymous discovery - pricing suppressed
    Given the Buyer has no authentication credentials
    And the tenant brand_manifest_policy is "public"
    And the catalog also contains a product restricted to an authenticated buyer
    And the catalog also contains a product with only CPA pricing
    When the Buyer Agent sends a get_products request with:
    | field        | value                           |
    | buying_mode  | brief                           |
    | brief        | Looking for display ad inventory |
    Then the discovery result should be products prod_a_banner
    And every product should have pricing options without price values
    And no products with allowed_principal_ids restrictions should be visible
    # LOCAL CORRECTION (mirror upstream in adcp-req): get_products.mdx's Authentication
    # Behavior says "no pricing" for anonymous callers, but core/product.json requires
    # at least one option. Retain required option metadata and omit commercial values.
    # CPA requires fixed_price; a CPA-only product cannot be announced without pricing.
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx section="Authentication Behavior"
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/product.json
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/pricing-options/cpm-option.json
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/pricing-options/cpa-option.json
    # POST-S1: Buyer knows what unrestricted inventory is available
    # POST-S4: Only unrestricted products visible
    # POST-S5: Status is completed

  @T-UC-001-alt-empty @alternative @alt-empty @analysis-2026-03-09 @schema-v3.1
  Scenario: Empty results - no matching products
    Given the Buyer is authenticated with a valid principal_id
    And no products match the specified filters and brief
    When the Buyer Agent sends a get_products request with:
    | field        | value                              |
    | buying_mode  | brief                              |
    | brief        | Extremely niche product requirement |
    Then the response status should be "completed"
    And the response "products" array should be empty
    # POST-S1: Buyer knows no inventory matches (empty is valid success)
    # POST-S5: Status is completed

  @T-UC-001-incomplete @partial-completion @schema-v3.1 @analysis-2026-05-26
  Scenario: Partial completion - a scope exceeds time_budget and is reported via incomplete[]
    Given the Buyer is authenticated with a valid principal_id
    And resolving the forecast scope cannot complete within the buyer's time_budget
    When the Buyer Agent sends a get_products request with:
    | field       | value                                  |
    | buying_mode | brief                                  |
    | brief       | Display ads for tech audience Q4       |
    | time_budget | {"interval": 5, "unit": "seconds"}     |
    Then the response status should be "completed"
    And the response should contain "products" array
    And the response should contain a non-empty "incomplete" array
    And each incomplete entry should have a "scope" in ["products", "pricing", "forecast", "proposals"]
    And each incomplete entry should have a "description"
    And an incomplete entry may include an "estimated_wait" duration
    And the response should not be reported as an error
    # POST-S1: Buyer knows what inventory matches (partial)
    # POST-S5: Status is completed
    # POST-S11: Unfinished scopes signaled via incomplete[], not an error
    # INT-006 (MINIMAL guarantee) / INT-013 (SUCCESS): partial completion signaled
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-preferred-delivery-types @alternative @schema-v3.1 @analysis-2026-05-26
  Scenario: preferred_delivery_types is accepted without hard-excluding other delivery types
    Given the Buyer is authenticated with a valid principal_id
    And the catalog also holds a guaranteed US product, a guaranteed GB product and a non-guaranteed US product
    When the Buyer Agent sends a get_products request with:
    | field                   | value                       |
    | buying_mode             | brief                       |
    | brief                   | Video ads for US market     |
    | preferred_delivery_types | ["guaranteed"]             |
    Then the response status should be "completed"
    And the response should contain "products" array
    And products with other delivery types should not be excluded from the response
    # Contrast with filters.delivery_type which hard-excludes; preferred_delivery_types is a soft curation preference
    # LOCAL CORRECTION (mirror upstream in adcp-req), #2822 decision B: the pin makes the field a
    # curation signal ("signals preference for curation — the publisher may still include other
    # delivery types when they match the brief well") and sets no ordering obligation, so the
    # "ordered ahead of others" Then is removed. The seller accepts the field and excludes
    # nothing for it. The catalog Given gives the response a non-guaranteed product to keep.
    # INT-002: scope via mode/filters/catalog/property_list/preferred_delivery_types
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-required-policies @main-flow @schema-v3.1 @analysis-2026-05-26
  Scenario: required_policies filters products to those complying with every requested registry policy
    Given the Buyer is authenticated with a valid principal_id
    And the catalog also holds a product enforcing "no_political" and "coppa_safe" and a product enforcing only "no_political"
    When the Buyer Agent sends a get_products request with:
    | field            | value                              |
    | buying_mode      | brief                              |
    | brief            | Display ads for tech audience Q4   |
    | required_policies | ["no_political", "coppa_safe"]    |
    Then the response status should be "completed"
    And the response should contain "products" array
    And every returned product should comply with each requested registry policy id
    # LOCAL CORRECTION (mirror upstream in adcp-req): the catalog Given seeds a product enforcing
    # both policies, one enforcing only one, and the Background's product enforcing none, so the
    # filter has something to keep and something to drop. Compliance is read off each product's
    # enforced_policies (core/product.json: "Buyers can filter products by required policies").
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/product.json property=enforced_policies
    # INT-007: policy-compliant inventory only (incl. buyer required_policies)
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-filter-diagnostics @alternative @alt-empty @schema-v3.1 @analysis-2026-05-26
  Scenario: filter_diagnostics distinguishes filter-excluded from no-inventory on an empty result
    Given the Buyer is authenticated with a valid principal_id
    And inventory exists but every candidate is excluded by a filter
    When the Buyer Agent sends a get_products request with:
    | field       | value                                              |
    | buying_mode | brief                                              |
    | brief       | Video ads for US market                            |
    | filters     | {"delivery_type": "guaranteed", "countries": ["US"]} |
    Then the response status should be "completed"
    And the response "products" array should be empty
    And the response should NOT contain "filter_diagnostics" field
    # Observability-only and counts-only; buyer must inspect semantics before arithmetic on counts
    # LOCAL CORRECTION (mirror upstream in adcp-req), #2822 decision B: filter_diagnostics is
    # optional ("Sellers MAY populate this when meaningful narrowing occurred; buyers MAY use it
    # for triage UX without depending on its presence"). This seller does not populate it, so the
    # scenario grades the conformant path: an empty completed result with no diagnostics block.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-response.json property=filter_diagnostics
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx section="filter_diagnostics"
    # POST-S1: empty is a valid success; diagnostics disambiguate filter-excluded vs no-inventory

  @T-UC-001-alt-filtered @alternative @alt-filtered @analysis-2026-03-09 @schema-v3.1
  Scenario: Filtered discovery - structured AdCP filters applied
    Given the Buyer is authenticated with a valid principal_id
    And the catalog also holds a guaranteed US product, a guaranteed GB product and a non-guaranteed US product
    When the Buyer Agent sends a get_products request with:
    | field        | value                                              |
    | buying_mode  | brief                                              |
    | brief        | Video ads for US market                             |
    | filters      | {"delivery_type": "guaranteed", "countries": ["US"]} |
    Then the response status should be "completed"
    And the response should contain "products" array
    And every product should match the delivery_type "guaranteed"
    And every product should have countries overlapping with ["US"]
    # LOCAL CORRECTION (mirror upstream in adcp-req): the catalog Given gives each filter a product
    # to exclude. core/product.json at 3.2.7 carries no countries member, so country coverage is
    # graded by which products come back: a product declaring no countries is available everywhere.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/product-filters.json property=countries
    # POST-S1: Buyer knows what inventory matches their filters
    # POST-S2: Buyer can evaluate each product
    # POST-S5: Status is completed

  @T-UC-001-alt-paginated @alternative @alt-paginated @analysis-2026-03-09 @schema-v3.1
  Scenario: Paginated discovery - first page with more results available
    Given the Buyer is authenticated with a valid principal_id
    And the product catalog contains more products than the requested page size
    When the Buyer Agent sends a get_products request with:
    | field        | value                           |
    | buying_mode  | brief                           |
    | brief        | Display ads                     |
    | pagination   | {"max_results": 10}             |
    Then the response status should be "completed"
    And the response should contain at most 10 products
    And the response pagination should have "has_more" as true
    And the response pagination should include a "cursor" value
    # POST-S1: Buyer knows what inventory matches (partial)
    # POST-S5: Status is completed
    # POST-S7: Buyer knows more results are available and has cursor
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-alt-paginated-next @alternative @alt-paginated @analysis-2026-03-09 @schema-v3.1
  Scenario: Paginated discovery - subsequent page via cursor
    Given the Buyer is authenticated with a valid principal_id
    And a previous get_products response included a pagination cursor
    When the Buyer Agent sends a get_products request with:
    | field        | value                                          |
    | buying_mode  | brief                                          |
    | brief        | Display ads                                    |
    | pagination   | {"cursor": "<opaque_cursor>", "max_results": 10} |
    Then the response status should be "completed"
    And the response should contain the next page of products
    And the pagination should indicate whether more results exist
    # POST-S7: Buyer knows if more pages available
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-alt-paginated-last @alternative @alt-paginated @analysis-2026-03-09 @schema-v3.1
  Scenario: Paginated discovery - last page with no more results
    Given the Buyer is authenticated with a valid principal_id
    And a previous get_products response indicated more results
    When the Buyer Agent sends a get_products request with the cursor for the last page
    Then the response status should be "completed"
    And the response pagination should have "has_more" as false
    And the response pagination should NOT include a "cursor" value
    # POST-S7: Buyer knows this is the last page

  @T-UC-001-ext-pagination-cursor @extension @error
  Scenario Outline: Paginated discovery rejects a <fault> cursor
    Given the Buyer is authenticated with a valid principal_id
    And a previous get_products response included a pagination cursor
    When the Buyer Agent sends a get_products request with:
    | field       | value        |
    | buying_mode | brief        |
    | brief       | <brief>      |
    | pagination  | <pagination> |
    Then the response contains error code VALIDATION_ERROR
    And the response error field is pagination.cursor

    Examples:
      | fault            | brief       | pagination                                                                     |
      | malformed        | Display ads | {"cursor": "broken!"}                                                          |
      | empty            | Display ads | {"cursor": ""}                                                                 |
      | unknown          | Display ads | {"cursor": "0000000000000000000000000000000000000000000000000000000000000000"} |
      | query-mismatched | Video ads   | {"cursor": "<opaque_cursor>"}                                                  |

  @T-UC-001-alt-paginated-ranked @alternative @alt-paginated
  Scenario Outline: Paginated discovery preserves the first ranking when the model <change>
    Given the Buyer is authenticated with a valid principal_id
    And ranking is configured with the seller's AI in ai_config
    And a product has relevance_score 0.5
    And a second product, after it in catalog order, has relevance_score 0.9
    And the Buyer received the highest ranked product on page one
    And the ranking model <change>
    When the Buyer Agent sends a get_products request with:
    | field       | value                                           |
    | buying_mode | brief                                           |
    | brief       | Display ads                                     |
    | pagination  | {"cursor": "<opaque_cursor>", "max_results": 1} |
    Then the response status should be "completed"
    And the Buyer receives only the original second-ranked product
    And each product should include brief_relevance explanation
    And the response pagination should NOT include a "cursor" value

    Examples:
      | change          |
      | reverses scores |
      | is unavailable  |

  @T-UC-001-alt-paginated-revoked @alternative @alt-paginated
  Scenario: Paginated discovery rechecks access before returning a ranked product
    Given the Buyer is authenticated with a valid principal_id
    And ranking is configured with the seller's AI in ai_config
    And a product has relevance_score 0.5
    And a second product, after it in catalog order, has relevance_score 0.9
    And the Buyer received the highest ranked product on page one
    And the seller revoked access to the second-ranked product
    When the Buyer Agent sends a get_products request with:
    | field       | value                         |
    | buying_mode | brief                         |
    | brief       | Display ads                   |
    | pagination  | {"cursor": "<opaque_cursor>"} |
    Then the response status should be "completed"
    And the response "products" array should be empty
    And the response pagination should NOT include a "cursor" value

  @T-UC-001-ext-ranked-cursor @extension @error
  Scenario: Paginated discovery rejects a ranked cursor for another brief
    Given the Buyer is authenticated with a valid principal_id
    And ranking is configured with the seller's AI in ai_config
    And a product has relevance_score 0.5
    And a second product, after it in catalog order, has relevance_score 0.9
    And the Buyer received the highest ranked product on page one
    When the Buyer Agent sends a get_products request with:
    | field       | value                         |
    | buying_mode | brief                         |
    | brief       | Video ads                     |
    | pagination  | {"cursor": "<opaque_cursor>"} |
    Then the response contains error code VALIDATION_ERROR
    And the response error field is pagination.cursor

  @T-UC-001-alt-proposal @alternative @alt-proposal @analysis-2026-03-09 @schema-v3.1
  Scenario: Discovery with proposals - publisher-recommended media plans
    Given the Buyer is authenticated with a valid principal_id
    And the seller has proposal generation capability enabled
    When the Buyer Agent sends a get_products request with:
    | field        | value                                          |
    | buying_mode  | brief                                          |
    | brief        | Video campaign for holiday season, $50k budget  |
    | brand        | {"domain": "acme.com"}                         |
    Then the response status should be "completed"
    And the response should contain "products" array
    And the response should contain "proposals" array
    And each proposal should have proposal_id, name, and allocations
    And each allocation should reference a product_id from the products array
    And each allocation should have allocation_percentage
    And the sum of allocation_percentages within a proposal should equal 100
    # POST-S1: Buyer knows matching inventory
    # POST-S5: Status is completed
    # POST-S6: Buyer can evaluate proposals with budget allocations

  @T-UC-001-alt-catalog @alternative @alt-catalog @analysis-2026-03-09 @schema-v3.1
  Scenario: Catalog-driven discovery - typed catalog matching
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with:
    | field        | value                                                                          |
    | buying_mode  | brief                                                                          |
    | brief        | Promote our product catalog                                                    |
    | brand        | {"domain": "acme.com"}                                                         |
    | catalog      | {"type": "product", "catalog_id": "gmc-primary"}                               |
    Then the response status should be "completed"
    And the response should contain "products" array
    And the products should be the catalog, unfiltered by the buyer's catalog
    And the response should have "catalog_applied" absent or false
    # POST-S1: Buyer knows matching inventory
    # POST-S5: Status is completed
    # POST-S8: Buyer knows catalog matching was not applied
    # LOCAL CORRECTION (mirror upstream in adcp-req): the generated Thens required
    # catalog_match data on matched products and catalog_applied true, i.e. that the seller
    # implements catalog matching. The pin makes matching optional: catalog_applied is
    # "Absent or `false` if no catalog was provided or the seller does not support catalog
    # matching". This seller does not match catalogs (#2710 D3), so the conformant answer
    # is graded instead: the request is accepted, products[] is not narrowed by the
    # catalog, and catalog_applied does not claim a match that did not happen.
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx

  @T-UC-001-alt-sparse @alternative @alt-sparse @analysis-2026-03-09 @schema-v3.1
  Scenario: Sparse field selection - lightweight discovery with selected fields
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with:
    | field        | value                               |
    | buying_mode  | brief                               |
    | brief        | Display ads                         |
    | fields       | ["pricing_options", "format_ids"]    |
    Then the response status should be "completed"
    And each product should contain product_id and name (always included)
    And each product should contain pricing_options and format_ids (requested fields)
    And each product should NOT contain unrequested fields like description or channels
    # POST-S5: Status is completed
    # POST-S10: Buyer receives only requested fields

  @T-UC-001-ext-a-restricted @extension @ext-a @error @analysis-2026-03-09 @schema-v3.1
  Scenario: Extension *a - brief restricted with manual review required
    Given the Buyer is authenticated with a valid principal_id
    And the tenant has an advertising_policy with require_manual_review enabled
    And the brief content is flagged as RESTRICTED by the LLM
    When the Buyer Agent sends a get_products request with:
    | field        | value                               |
    | buying_mode  | brief                               |
    | brief        | Alcohol advertising campaign         |
    Then the operation should fail with error code "POLICY_VIOLATION"
    And the error code should be "POLICY_VIOLATION"
    And the error should include "suggestion" field
    # POST-F1: System state is unchanged
    # POST-F2: Buyer knows brief was restricted
    # POST-F3: Buyer knows how to revise
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-ext-d @extension @ext-d @error @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: Extension *d - buying mode constraint violation - <violation>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with <invalid_fields>
    Then the operation should fail with error code "INVALID_REQUEST"
    And the response error field is <field>
    And the response error issues include keyword <keyword> for field <field>
    And the error should include "suggestion" field
    # POST-F1: System state is unchanged
    # POST-F2: Buyer knows which constraint was violated
    # POST-F3: Buyer knows how to fix the request
    # LOCAL CORRECTION (mirror upstream in adcp-req): the code lines asserted VALIDATION_ERROR,
    # and the broken constraint was named only in an unread error_message column. The
    # companion rules are written in get-products-request.json's field descriptions, so a
    # request breaking one "violates schema constraints": INVALID_REQUEST in
    # enums/error-code.json (VALIDATION_ERROR is for checks "beyond schema validation").
    # The <field> column is the member the refusal names, graded on errors[0].field, and
    # <keyword> the issues[] entry for it: "required" for a missing companion, "not" for a
    # ruled-out one (present when sent, null included). The if_wholesale_feed_version row is
    # the pin's allOf[1]: that token is only valid when buying_mode is wholesale.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json pointer=/properties/brief

    # LOCAL CORRECTION (mirror upstream in adcp-req): the "missing buying_mode (v3 client)" row is
    # dropped: a request without buying_mode cannot be told apart from a pre-v3 one (this seller
    # serves major 3 only, so a client that declares major 2 is refused VERSION_UNSUPPORTED),
    # and the pin says such a request SHOULD default to 'brief'. This seller does (#2710 D1).

    Examples:
      | violation                         | invalid_fields                                                      | field                     | keyword  |
      | brief mode without brief          | buying_mode=brief, no brief field                                   | brief                     | required |
      | wholesale mode with brief         | buying_mode=wholesale, brief present                                | brief                     | not      |
      | wholesale mode with null brief    | buying_mode=wholesale, brief null                                   | brief                     | not      |
      | wholesale mode with refine        | buying_mode=wholesale, refine present                               | refine                    | not      |
      | refine mode without refine array  | buying_mode=refine, no refine array                                 | refine                    | required |
      | refine mode with brief            | buying_mode=refine, brief present, refine present                   | brief                     | not      |
      | refine mode with brief, no refine | buying_mode=refine, brief present, no refine array                  | brief                     | not      |
      | brief mode with refine            | buying_mode=brief, brief present, refine present                    | refine                    | not      |
      | brief mode with feed version      | buying_mode=brief, brief present, if_wholesale_feed_version present | if_wholesale_feed_version | not      |
      | brief mode with pricing version   | buying_mode=brief, brief present, if_pricing_version present        | if_pricing_version        | not      |
      | no mode with refine               | buying_mode absent, refine present                                  | refine                    | not      |
      | no mode with feed version         | buying_mode absent, if_wholesale_feed_version present               | if_wholesale_feed_version | not      |

  @T-UC-001-ext-d-combined @extension @ext-d @error
  Scenario: Dependency and buying mode companion violations are reported together
    # Regression: both rules in the pinned 3.2.7 get-products-request.json apply to one
    # request: /dependencies/catalog requires brand; /properties/brief forbids brief in
    # wholesale mode. No upstream storyboard grades their combined refusal (ungraded).
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with buying_mode=wholesale, brief present, catalog present, no brand
    Then the operation should fail with error code "INVALID_REQUEST"
    And the response error issues include keyword required for field brand
    And the response error issues include keyword not for field brief
    And the error should include "suggestion" field

  @T-UC-001-ext-d-required-with-dependency @extension @ext-d @error
  Scenario: A missing mode companion and a missing dependency are reported together
    # Regression: the mode's required companion is judged beside the dependency rule, so the
    # buyer is told about both. /properties/brief requires brief in brief mode;
    # /dependencies/catalog requires brand. No upstream storyboard grades it (ungraded).
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with buying_mode=brief, no brief field, catalog present, no brand
    Then the operation should fail with error code "INVALID_REQUEST"
    And the response error issues include keyword required for field brief
    And the response error issues include keyword required for field brand
    And the error should include "suggestion" field

  @T-UC-001-ext-d-required-with-forbidden @extension @ext-d @error
  Scenario: A missing refine and a forbidden brief are reported together
    # Regression: refine mode requires refine and rules out brief; both are one refusal.
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with buying_mode=refine, brief present, no refine array
    Then the operation should fail with error code "INVALID_REQUEST"
    And the response error issues include keyword not for field brief
    And the response error issues include keyword required for field refine
    And the error should include "suggestion" field

  @T-UC-001-inv-001 @invariant @BR-RULE-001 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-001 INV-1 holds - require_auth policy with authenticated caller
    Given the tenant brand_manifest_policy is "require_auth"
    And the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a valid get_products request
    Then the request should proceed to product discovery
    # INV-1 holds: policy is require_auth and request is authenticated
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-001-v @invariant @BR-RULE-001 @error @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-001 INV-1 violated - require_auth policy with unauthenticated caller
    Given the tenant brand_manifest_policy is "require_auth"
    And the Buyer has no authentication credentials
    When the Buyer Agent sends a valid get_products request
    Then the discovery result should be error AUTH_MISSING
    And the error recovery should be "correctable"
    # INV-1 violated: policy is require_auth and request is unauthenticated
    # Folds in Extension *b "authentication required but caller is anonymous"
    # (@T-UC-001-ext-b): the same tuple (require_auth, no credentials, AUTH_MISSING). The
    # resolver refuses the call before the brief is read, so ext-b's brief changed nothing.
    # Its suggestion-text assertions are dropped, because the suggestion is a function of
    # the code through CODE_TABLE.
    # LOCAL CORRECTION (mirror upstream in adcp-req): remove Extension *b, folded here.
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx section="Error Handling"
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-001-2 @invariant @BR-RULE-001 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-001 INV-2 holds - require_brand policy with brand provided
    Given the tenant brand_manifest_policy is "require_brand"
    And the Buyer is authenticated with a valid principal_id
    And the request includes brand {"domain": "acme.com"}
    When the Buyer Agent sends a valid get_products request
    Then the request should proceed to product discovery
    # INV-2 holds: policy is require_brand and brand is provided
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-001-2v @invariant @BR-RULE-001 @error @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-001 INV-2 violated - require_brand policy without brand
    Given the tenant brand_manifest_policy is "require_brand"
    And the Buyer is authenticated with a valid principal_id
    And the request does NOT include a brand field
    When the Buyer Agent sends a valid get_products request
    Then the discovery result should be error PERMISSION_DENIED
    And the error recovery should be "correctable"
    # INV-2 violated: policy is require_brand and no brand provided
    # LOCAL CORRECTION (mirror upstream in adcp-req): this seller's brand access policy
    # is implementation-only; refusal is PERMISSION_DENIED, not a schema validation error.
    # Grade the code and recovery on the wire, rather than the error's message text.
    # Folds in Extension *c "brand required but not provided" (@T-UC-001-ext-c): the same
    # tuple (require_brand, authenticated, no brand), refused at the brand check before the
    # brief is read. ext-c graded VALIDATION_ERROR, which would tell the buyer the request
    # is malformed; it is schema-valid (brand is optional) and refused by a seller policy.
    # error-handling.mdx reserves PERMISSION_DENIED "for generic seller policy rejections
    # where scope is not the right abstraction". Its suggestion-text assertions are dropped,
    # because the suggestion is a function of the code through CODE_TABLE.
    # LOCAL CORRECTION (mirror upstream in adcp-req): remove Extension *c, folded here.
    # @source repo=adcp ref=v3.2.7 path=docs/building/by-layer/L3/error-handling.mdx section="Authorization (RBAC)"
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-001-3 @invariant @BR-RULE-001 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-001 INV-3 holds - public policy allows any caller
    Given the tenant brand_manifest_policy is "public"
    And the Buyer has no authentication credentials
    When the Buyer Agent sends a valid get_products request
    Then the request should proceed to product discovery
    # INV-3 holds: policy is public, request proceeds regardless

  @T-UC-001-inv-002 @invariant @BR-RULE-002 @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: BR-RULE-002 INV-1 violated - policy enabled and brief BLOCKED
    Given the tenant has advertising_policy enabled
    And the seller's AI is configured <where>
    And the LLM evaluates the brief as BLOCKED
    When the Buyer Agent sends a get_products request with a non-compliant brief
    Then the operation should fail with error code "POLICY_VIOLATION"
    And the error code should be "POLICY_VIOLATION"
    # INV-1 violated: policy enabled and brief content is BLOCKED
    # The check runs on the seller's own AI configuration, wherever the seller stored it:
    # ai_config is the column the Admin UI writes, gemini_api_key the legacy one.
    # Folds in Extension *a "brief blocked by advertising policy" (@T-UC-001-ext-a, #2696):
    # the same outcome on the same trigger. Its suggestion-text assertions are dropped,
    # because the suggestion is a function of the code through CODE_TABLE.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples:
      | where                               |
      | in ai_config                        |
      | in the legacy gemini_api_key column |

  @T-UC-001-inv-002-2 @invariant @BR-RULE-002 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-002 INV-2 violated - RESTRICTED with manual review required
    Given the tenant has advertising_policy enabled with require_manual_review
    And the LLM evaluates the brief as RESTRICTED
    When the Buyer Agent sends a get_products request
    Then the operation should fail
    And the error code should be "POLICY_VIOLATION"
    # INV-2 violated: policy enabled, RESTRICTED with manual review required
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-002-3 @invariant @BR-RULE-002 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-002 INV-3 holds - policy disabled, check skipped
    Given the tenant has advertising_policy disabled
    And the platform has an AI credential of its own
    And the seller's AI is configured in ai_config
    And the LLM evaluates the brief as BLOCKED
    When the Buyer Agent sends a get_products request with any brief content
    Then the request should proceed to product discovery without policy check
    # INV-3 holds: policy disabled, check skipped
    # The BLOCKED verdict is what makes "without policy check" observable: had the check
    # run, the request would fail with POLICY_VIOLATION.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-002-3v @invariant @BR-RULE-002 @analysis-2026-11-23 @schema-v3.1
  Scenario Outline: BR-RULE-002 INV-3 violated - policy enabled with no usable seller AI, CONFIGURATION_ERROR
    Given the tenant has advertising_policy enabled
    And the platform has an AI credential of its own
    And the seller's AI is configured <where>
    And the LLM evaluates the brief as BLOCKED
    When the Buyer Agent sends a get_products request with any brief content
    Then the wire error CONFIGURATION_ERROR details missing_tasks should be ["advertising_policy"]
    # INV-3 violated: the seller turned checks on, and has no AI configuration of its own
    # that can run them (no API key, or one the model factory refuses to build). Checks
    # that cannot run are a policy the seller believes is enforced and is not, so the
    # advertising_policy setup task is incomplete and get_products serves nothing until
    # the operator fixes it. Owner decision recorded in #2694 and #2698; it replaces the
    # earlier reading that skipped the check here.
    # The platform's own credential is declared because the check runs on the seller's
    # credential only: the platform's key does not make the seller's setup complete.
    # The BLOCKED verdict is declared so that a check run on the platform's key would
    # fail with POLICY_VIOLATION instead of passing this scenario.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json
    #   line 137: CONFIGURATION_ERROR "The seller's deployment is misconfigured in a way that
    #   prevents handling the request -- the buyer cannot fix it, retrying will not help, and
    #   reporting to the seller's operator is the only remediation."

    Examples:
      | where                                              |
      | nowhere                                            |
      | in an ai_config row without an API key             |
      | in an ai_config the model factory refuses to build |

  @T-UC-001-inv-002-4 @invariant @BR-RULE-002 @analysis-2026-11-23 @schema-v3.1
  Scenario: BR-RULE-002 INV-4 holds - policy service unavailable, SERVICE_UNAVAILABLE
    Given the tenant has advertising_policy enabled
    And the seller's AI is configured in ai_config
    And the LLM policy service is unavailable
    When the Buyer Agent sends a get_products request with a brief
    Then the operation should fail with error code "SERVICE_UNAVAILABLE"
    # INV-4 holds: with checks on, a policy model that fails refuses the request instead
    # of returning products nobody checked (owner decision, #2694 and #2698).
    # The check runs only on the seller's own AI configuration, so the seller has one: with
    # none, the request is refused CONFIGURATION_ERROR (INV-3) and "unavailable" is never
    # reached.
    # Folds in Extension *a "policy service unavailable" (@T-UC-001-ext-a-failopen, #2696),
    # whose outcome this scenario now grades as SERVICE_UNAVAILABLE.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json
    #   line 136: SERVICE_UNAVAILABLE "Seller service is temporarily unavailable. Retry with
    #   exponential backoff. Recovery: transient."

  @T-UC-001-ext-no-policy @extension @error @BR-RULE-002 @analysis-2026-11-23 @schema-v3.1
  Scenario Outline: Extension - the tenant has saved no advertising policy, <buying_mode> mode
    Given the tenant declares no advertising policy
    When the Buyer Agent sends a get_products request in <buying_mode> buying mode
    Then the wire error CONFIGURATION_ERROR details missing_tasks should be ["advertising_policy"]
    # POST-F2: Buyer knows the seller cannot serve products until its operator saves a
    # policy. POST-F3: the recovery is terminal, the buyer reports to the seller's operator.
    # A tenant that has not saved an advertising policy serves no products, in every
    # buying mode (owner decision, #2694 and #2698).
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json
    #   line 137: CONFIGURATION_ERROR "The seller's deployment is misconfigured in a way that
    #   prevents handling the request -- the buyer cannot fix it, retrying will not help, and
    #   reporting to the seller's operator is the only remediation."

    Examples:
      | buying_mode |
      | brief       |
      | wholesale   |
      | refine      |

  @T-UC-001-inv-002-5 @invariant @BR-RULE-002 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-002 INV-5 holds - policy evaluation returns ALLOWED
    Given the tenant has advertising_policy enabled
    And the seller's AI is configured in ai_config
    And the LLM evaluates the brief as ALLOWED
    When the Buyer Agent sends a get_products request with a compliant brief
    Then the request should proceed with full product catalog
    # INV-5 holds: policy evaluation returns ALLOWED
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-002-prohibitions @invariant @BR-RULE-002 @schema-v3.1 @implementation-only
  Scenario: BR-RULE-002 - the saved prohibitions reach the policy model
    Given the tenant has advertising_policy enabled with the prohibitions:
      | list                          | entry                       |
      | prohibited_advertisers        | rival-brand.example         |
      | prohibited_categories         | saved-category-gambling     |
      | prohibited_tactics            | saved-tactic-fake-urgency   |
      | default_prohibited_categories | saved-default-category-hate |
      | default_prohibited_tactics    | saved-default-tactic-spoof  |
    And the seller's AI is configured in ai_config
    And the LLM evaluates the brief as BLOCKED only when the prompt names every saved prohibition
    When the Buyer Agent sends a get_products request with a brief
    Then the operation should fail with error code "POLICY_VIOLATION"
    # The verdict is decided inside the scripted policy model, from the prompt production
    # sent it: a prompt that names every entry above is BLOCKED, and any other prompt fails
    # the model call, which get_products answers with SERVICE_UNAVAILABLE (INV-4).
    # So POLICY_VIOLATION on the wire means each saved list reached the model.
    # advertising_policy is implementation-only (not in AdCP 3.2.7); POLICY_VIOLATION is in
    # the pinned enums/error-code.json.

  # Local scenarios (#2697): the policy an operator saves on the admin Policy page is the
  # policy get_products checks a brief against. Implementation-only: AdCP has no
  # advertising-policy object, and no storyboard grades it; POLICY_VIOLATION is in the
  # pinned error-code enum. The scripted model blocks a brief only when the policy rules it
  # is shown name the advertiser the operator saved, so a block shows the saved lists reached
  # the check, and checks saved off show the saved flag decides whether the check runs.
  @T-UC-001-inv-002-7 @invariant @BR-RULE-002 @implementation-only
  Scenario: BR-RULE-002 - get_products enforces the policy saved on the Policy page
    Given the seller's AI is configured in ai_config
    And the operator saves the Policy page with policy checks on and a prohibited advertiser of its own
    And the LLM blocks the brief only when the policy it is shown names that advertiser
    When the Buyer Agent sends a get_products request with a brief
    Then the operation should fail with error code "POLICY_VIOLATION"

  @T-UC-001-inv-002-8 @invariant @BR-RULE-002 @implementation-only
  Scenario: BR-RULE-002 - get_products skips the check when the Policy page saved it off
    Given the seller's AI is configured in ai_config
    And the operator saves the Policy page with policy checks off and a prohibited advertiser of its own
    And the LLM blocks the brief only when the policy it is shown names that advertiser
    When the Buyer Agent sends a get_products request with a brief
    Then the request should proceed to product discovery without policy check

  @T-UC-001-inv-003-2v @invariant @BR-RULE-003 @analysis-2026-03-09 @schema-v3.1 @implementation-only
  Scenario: BR-RULE-003 INV-2 violated - principal NOT in allowed list
    Given the Buyer is authenticated with a valid principal_id
    And the catalog also contains a product restricted to an authenticated buyer
    When the Buyer Agent sends a valid get_products request
    Then the discovery result should be products prod_a_banner
    # INV-2 violated: principal is NOT in allow-list (no error, product just hidden)
    # LOCAL CORRECTION (mirror upstream in adcp-req): the restricted product names another
    # principal of the tenant, and the result is graded as the products[] the buyer receives
    # (the restricted one absent, no error). The literal principal ids had no seeded principal.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-003-3 @invariant @BR-RULE-003 @analysis-2026-03-09 @schema-v3.1 @implementation-only
  Scenario: BR-RULE-003 INV-3 holds - no allowed_principal_ids restriction
    Given the Buyer is authenticated with a valid principal_id
    And the catalog also contains a product with allowed_principal_ids null
    When the Buyer Agent sends a valid get_products request
    Then the discovery result should be products prod_a_banner, prod_b_video
    # LOCAL CORRECTION (mirror upstream in adcp-req): graded as the products[] a buyer receives.
    # INV-3 holds: no restriction, visible to all
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-003-4v @invariant @BR-RULE-003 @analysis-2026-03-09 @schema-v3.1 @implementation-only
  Scenario: BR-RULE-003 INV-4 violated - anonymous request with restricted product
    Given the Buyer has no authentication credentials
    And the tenant brand_manifest_policy is "public"
    And the catalog also contains a product restricted to an authenticated buyer
    When the Buyer Agent sends a valid get_products request
    Then the discovery result should be products prod_a_banner
    # INV-4 violated: anonymous request and product has allowed_principal_ids (no error, product just hidden)
    # LOCAL CORRECTION (mirror upstream in adcp-req): graded as the products[] a buyer receives.
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx section="Authentication Behavior"

  @T-UC-001-inv-004 @invariant @BR-RULE-004 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-004 INV-1 holds - anonymous request, pricing suppressed
    Given the Buyer has no authentication credentials
    And the tenant brand_manifest_policy is "public"
    When the Buyer Agent sends a valid get_products request
    Then every product should have pricing options without price values
    # INV-1 holds: anonymous request, pricing stripped
    # LOCAL CORRECTION (mirror upstream in adcp-req): core/product.json requires at least one
    # pricing option, so suppression keeps each option's metadata and omits its price values,
    # as the bound alt-anonymous scenario grades. An empty array is not schema-valid.
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx section="Authentication Behavior"
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/product.json
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-004-2 @invariant @BR-RULE-004 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-004 INV-2 holds - authenticated request, full pricing retained
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a valid get_products request
    Then every product should retain its full pricing_options
    # INV-2 holds: authenticated request, full pricing

  @T-UC-001-inv-005 @invariant @BR-RULE-005 @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: BR-RULE-005 INV-1 violated - product below 0.1 threshold excluded
    Given the Buyer is authenticated with a valid principal_id
    And ranking is applied (brief provided, ranking prompt configured) with the seller's AI configured <where>
    And a product has relevance_score 0.05
    When the system applies AI ranking
    Then the product should be excluded from results
    # INV-1 violated: ranking applied and product scores < 0.1
    # Ranking runs on the seller's own AI configuration, wherever the seller stored it.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples:
      | where                               |
      | in ai_config                        |
      | in the legacy gemini_api_key column |

  @T-UC-001-inv-005-2 @invariant @BR-RULE-005 @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: BR-RULE-005 INV-2 holds - product at or above 0.1 threshold included
    Given the Buyer is authenticated with a valid principal_id
    And ranking is applied (brief provided, ranking prompt configured) with the seller's AI configured <where>
    And a product has relevance_score 0.15
    And a second product, after it in catalog order, has relevance_score 0.90
    When the system applies AI ranking
    Then the product should be included in results sorted by score descending
    # INV-2 holds: ranking applied and product scores >= 0.1
    # The second product makes "sorted by score descending" differ from catalog order. With
    # one product the scenario passed whether or not ranking ran at all.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples:
      | where                               |
      | in ai_config                        |
      | in the legacy gemini_api_key column |

  @T-UC-001-inv-005-3 @invariant @BR-RULE-005 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-005 INV-3 holds - no brief provided, no threshold applied
    Given the Buyer is authenticated with a valid principal_id
    And ranking is configured with the seller's AI in ai_config
    And a product has relevance_score 0.05
    When the Buyer Agent sends a get_products request in wholesale buying mode
    Then the discovery result should be products prod_a_banner
    # LOCAL CORRECTION (mirror upstream in adcp-req): the seller ranks, and would score the
    # product below 0.1, so returning it shows that no threshold ran without a brief.
    # INV-3 holds: no brief, no threshold applied
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-005-4 @invariant @BR-RULE-005 @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: BR-RULE-005 INV-4 holds - ranking cannot run, products returned unranked
    Given the Buyer is authenticated with a valid principal_id
    And the platform has an AI credential of its own
    And ranking is configured but <failure>
    And a product has relevance_score 0.05
    And a second product, after it in catalog order, has relevance_score 0.90
    When the Buyer Agent sends a get_products request with a brief
    Then products should be returned unranked with no threshold applied
    # INV-4 holds: ranking service fails, products returned unranked
    # Reading the seller's own AI configuration adds more ways ranking cannot run: a
    # configuration the model factory refuses to build, a stored row that does not parse,
    # a row naming a provider with no key, a provider endpoint that drops the connection, and
    # one whose answer the client cannot decode (an httpx2 error that google-genai and
    # pydantic-ai leave unwrapped).
    # The scores are what a model WOULD answer, so ranking that ran on any credential would
    # drop the first product (below 0.1) and the catalog order would not hold. The platform's
    # own credential is declared because a seller who configured AI that cannot run gets no
    # AI: falling back to the platform's key would still rank.

    Examples:
      | failure                                                          |
      | the AI ranking service fails                                     |
      | the seller's AI provider drops the connection                    |
      | the seller's AI provider answers a body that does not decode     |
      | the seller's ai_config is one the model factory refuses to build |
      | the seller's stored ai_config does not parse                     |
      | the seller's ai_config names a provider with no API key          |

  @T-UC-001-inv-006 @invariant @BR-RULE-006 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-006 INV-1 holds - fixed_price set, floor_price null (fixed pricing)
    Given a product has a pricing_option with fixed_price set and floor_price null
    When the system validates the pricing option
    Then the pricing option is valid (fixed pricing model)
    # INV-1 holds: fixed_price set and floor_price null
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-006-2 @invariant @BR-RULE-006 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-006 INV-2 holds - floor_price set, fixed_price null (auction pricing)
    Given a product has a pricing_option with floor_price set and fixed_price null
    When the system validates the pricing option
    Then the pricing option is valid (auction pricing model)
    # INV-2 holds: floor_price set and fixed_price null
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-006-3v @invariant @BR-RULE-006 @error @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-006 INV-3 violated - both fixed_price and floor_price set
    Given a product has a pricing_option with both fixed_price and floor_price set
    When the system validates the pricing option
    Then the pricing option is invalid (ambiguous pricing model)
    And the error should include "suggestion" field
    # INV-3 violated: both set
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-006-4v @invariant @BR-RULE-006 @error @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-006 INV-4 violated - neither fixed_price nor floor_price set
    Given a product has a pricing_option with neither fixed_price nor floor_price set
    When the system validates the pricing option
    Then the pricing option is invalid (undefined pricing)
    And the error should include "suggestion" field
    # INV-4 violated: neither set
    # NOTE: this scenario captures the salesagent CODE-enforcement facet — code still
    #       rejects neither-set (schema-vs-code gap). The v3.1 SCHEMA-layer facet, where
    #       neither-set is valid, is verified by T-UC-001-inv-006-4s below.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-006-4s @invariant @BR-RULE-006 @analysis-2026-05-25 @schema-v3.1
  Scenario: BR-RULE-006 INV-4 holds at schema layer - neither set is v3.1 schema-valid auction
    Given a product has a pricing_option with neither fixed_price nor floor_price set
    When the v3.1 schema validates the pricing option
    Then the pricing option is valid (auction-based, no explicit floor)
    # INV-4 schema layer: v3.1 relaxed neither-set to valid (auction without explicit floor);
    #   salesagent code still rejects it — see T-UC-001-inv-006-4v for the code-enforcement gap
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-006-5 @invariant @BR-RULE-006 @analysis-2026-05-25 @schema-v3.1
  Scenario: BR-RULE-006 INV-5 holds - max_bid=true on bid-based auction model
    Given a product has a bid-based auction pricing_option (cpm/cpc/cpcv/cpv/vcpm) with max_bid=true
    When the system validates the pricing option
    Then the pricing option is valid and bid_price is interpreted as the buyer ceiling
    # INV-5 holds: max_bid=true means bid_price is the buyer's ceiling, not an exact price

  @T-UC-001-inv-007 @invariant @BR-RULE-007 @analysis-2026-05-25 @schema-v3.1
  Scenario: BR-RULE-007 INV-1 holds - product has all required fields
    Given a product has >= 1 format_id, >= 1 publisher_property, >= 1 pricing_option, a delivery_measurement object, and a reporting_capabilities object
    When the system converts the product to AdCP schema
    Then the conversion should succeed
    # INV-1 holds: all required fields present (v3.1 adds reporting_capabilities; delivery_measurement no longer schema-required)
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-007-6 @invariant @BR-RULE-007 @analysis-2026-05-25 @schema-v3.1
  Scenario: BR-RULE-007 INV-6 holds - missing reporting_capabilities, minimal default applied
    Given a product has no reporting_capabilities in the database
    When the system converts the product to AdCP schema
    Then the conversion should succeed with a minimal default reporting_capabilities
    # INV-6 holds: minimal default for reporting_capabilities (parallels INV-5 delivery_measurement fallback)
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-007-5 @invariant @BR-RULE-007 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-007 INV-5 holds - missing delivery_measurement, adapter provides default
    Given a product has no delivery_measurement in the database
    When the system converts the product to AdCP schema
    Then the conversion should succeed with adapter-specific default delivery_measurement
    # INV-5 holds: adapter fallback for delivery_measurement

  @T-UC-001-inv-079 @invariant @BR-RULE-079 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-079 INV-6 holds - pre-v3 client without buying_mode defaults to brief
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with a brief and no buying_mode
    Then the request should proceed with full product catalog
    # INV-6 holds: pre-v3 backward compatibility
    # LOCAL CORRECTION (mirror upstream in adcp-req): the Givens described the request and the
    # Thens named an internal default and a "brief-mode pipeline" no wire shows. What the
    # buyer sees of the default is that the request is served as a brief: the products the
    # brief matches (here the whole catalog), not a refusal for the missing mode.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json pointer=/properties/buying_mode

  @T-UC-001-inv-084 @invariant @BR-RULE-084 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-084 INV-1 holds - catalog with brand present
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with catalog and brand
    Then the request should proceed normally
    # INV-1 holds: catalog present and brand present
    # LOCAL CORRECTION (mirror upstream in adcp-req): the Then read "the request should
    # proceed to catalog-driven discovery". The pin's dependencies make brand the only
    # condition on catalog, and get_products.mdx lets a seller that does not match catalogs
    # answer without it ("catalog_applied ... Absent or false if ... the seller does not
    # support catalog matching"), so what INV-1 grades is that the request is accepted.
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-084-2v @invariant @BR-RULE-084 @error @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-084 INV-2 violated - catalog without brand
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with catalog but no brand
    Then the operation should fail with error code "INVALID_REQUEST"
    And the response error field is brand
    And the error should include "suggestion" field
    # INV-2 violated: catalog present and brand absent
    # LOCAL CORRECTION (mirror upstream in adcp-req): the code line asserted BRAND_REQUIRED,
    # and the field was graded by message text. catalog -> brand is the pin's schema
    # "dependencies" keyword, so a request missing brand "violates schema constraints":
    # INVALID_REQUEST in enums/error-code.json. BRAND_REQUIRED is for "a billable operation
    # ... without a brand reference", and get_products bills nothing. The refusal names its
    # field, which is what tells the buyer what to add.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-084-3 @invariant @BR-RULE-084 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-084 INV-3 holds - no catalog, no dependency constraint
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request without catalog
    Then the request should proceed normally
    # INV-3 holds: no catalog, no constraint
    # LOCAL CORRECTION (mirror upstream in adcp-req): "the catalog-brand dependency should
    # not apply" is dropped. It restated the acceptance the next line grades and has no wire
    # fact of its own.

  @T-UC-001-inv-085 @invariant @BR-RULE-085 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-085 INV-1 holds - refinement_applied length matches refine array
    Given the Buyer sends a refine request with 3 entries
    When the system returns refinement_applied
    Then refinement_applied should have exactly 3 entries
    # INV-1 holds: length(refinement_applied) = length(request.refine)
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-085-2 @invariant @BR-RULE-085 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-085 INV-2 holds - positional correspondence maintained
    Given the Buyer sends a refine request with [request-scope, product-scope, proposal-scope] entries
    When the system returns refinement_applied
    Then refinement_applied[0] should correspond to the request-scope entry
    And refinement_applied[1] should correspond to the product-scope entry
    And refinement_applied[2] should correspond to the proposal-scope entry
    # INV-2 holds: positional correspondence
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-085-3 @invariant @BR-RULE-085 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-085 INV-3 holds - each entry has required status field
    Given the Buyer sends a refine request
    When the system returns refinement_applied
    Then each entry in refinement_applied should have a "status" field with value "applied", "partial", or "unable"
    # INV-3 holds: entry MUST include status
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-085-6 @invariant @BR-RULE-085 @analysis-2026-05-25 @schema-v3.1
  Scenario: BR-RULE-085 INV-6 holds - scoped entry echoes its id field
    Given the Buyer sends a refine request with a product-scoped entry and a proposal-scoped entry
    When the system returns refinement_applied
    Then the product-scoped refinement_applied entry should echo the corresponding product_id
    And the proposal-scoped refinement_applied entry should echo the corresponding proposal_id
    # INV-6 holds: scoped entry MUST echo product_id/proposal_id (v3.1 strengthened to MUST)
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-085-7 @invariant @BR-RULE-085 @analysis-2026-05-25 @schema-v3.1
  Scenario: BR-RULE-085 INV-7 holds - each entry includes scope discriminator
    Given the Buyer sends a refine request
    When the system returns refinement_applied
    Then each entry in refinement_applied should include a "scope" discriminator echoing the corresponding refine entry's scope
    # INV-7 holds: entry MUST include scope discriminator (request, product, or proposal)

  @T-UC-001-inv-086 @invariant @BR-RULE-086 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-086 INV-1 holds - valid request-scoped entry
    Given a refine entry with scope "request" and ask "more video options"
    When the system validates the refine entry
    Then the entry should be accepted as valid request-scoped refinement
    # INV-1 holds: scope=request, ask present, no id/action
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-086-8v @invariant @BR-RULE-086 @error @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-086 INV-8 violated - proposal scope with more_like_this
    Given a refine entry with scope "proposal", proposal_id "prop-456", action "more_like_this"
    When the system validates the refine entry
    Then the entry should be rejected: more_like_this not valid for proposal scope
    And the error should include "suggestion" field
    # INV-8 violated: proposal scope with more_like_this
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-086-10 @invariant @BR-RULE-086 @analysis-2026-03-09 @schema-v3.1
  Scenario: BR-RULE-086 INV-10 holds - omit action with ask provided (ask ignored)
    Given a refine entry with scope "product", product_id "prod-123", action "omit", ask "not relevant"
    When the system validates the refine entry
    Then the entry should be accepted as valid (ask is ignored for omit action)
    # INV-10 holds: ask ignored when action is omit
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-086-11 @invariant @BR-RULE-086 @analysis-2026-05-25 @schema-v3.1
  Scenario: BR-RULE-086 INV-11 holds - product/proposal action omitted defaults to include
    Given a refine entry with scope "product" and product_id "prod-123" and no action
    When the system validates the refine entry
    Then the entry should be accepted as valid with action defaulting to "include"
    # INV-11 holds: action optional for product/proposal scope, defaults to include (v3.1)

  @T-UC-001-partition-buying-mode @partition @buying_mode @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: buying_mode partition validation - <partition>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with buying_mode configuration <partition>
    Then the result should be <outcome>
    # ----------------------------------------------------------
    # brand_manifest_policy partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    # LOCAL CORRECTION (mirror upstream in adcp-req): "request proceeds to <mode> pipeline"
    # named a routing no wire shows, and the error rows graded message text. A mode sent
    # with its companions is "success"; a companion the mode requires and lacks, or rules
    # out and carries, is INVALID_REQUEST naming that companion (get-products-request.json
    # field descriptions, enums/error-code.json); refine=[] breaks refine's minItems.

    # LOCAL CORRECTION (mirror upstream in adcp-req): pre_v3_default is "success" and the
    # missing_buying_mode row is dropped; and refine_mode, a well-formed refine request,
    # is refused: refine is refused UNSUPPORTED_FEATURE naming
    # buying_mode: this seller declares no media_buy.buying_modes, so it does not offer
    # refine (#2710 D2). enums/error-code.json: UNSUPPORTED_FEATURE, "check
    # get_adcp_capabilities and remove unsupported fields".
    # The missing_buying_mode row's reason: a request without buying_mode cannot be told apart from a pre-v3 one (this seller
    # serves major 3 only, so a client that declares major 2 is refused VERSION_UNSUPPORTED),
    # and the pin says such a request SHOULD default to 'brief'. This seller does (#2710 D1).

    Examples: Valid partitions
      | partition         | outcome                          |
      | brief_mode        | success                          |
      | wholesale_mode    | success                          |
      | refine_mode       | error UNSUPPORTED_FEATURE on buying_mode with suggestion |
      | pre_v3_default    | success                          |

    Examples: Invalid partitions
      | partition                    | outcome                                       |
      # LOCAL CORRECTION (mirror upstream in adcp-req): a mode outside the pinned enum is a
      # schema violation, INVALID_REQUEST naming buying_mode; the row graded message text.
      | unknown_value                | error INVALID_REQUEST on buying_mode with suggestion |
      | brief_mode_missing_brief     | error INVALID_REQUEST on brief with suggestion |
      | brief_mode_with_refine       | error INVALID_REQUEST on refine with suggestion |
      | wholesale_with_brief         | error INVALID_REQUEST on brief with suggestion |
      | wholesale_with_refine        | error INVALID_REQUEST on refine with suggestion |
      | refine_mode_missing_refine   | error INVALID_REQUEST on refine with suggestion |
      | refine_mode_empty_refine     | error INVALID_REQUEST on refine with suggestion |
      | refine_mode_with_brief       | error INVALID_REQUEST on brief with suggestion |

  @T-UC-001-partition-brand-policy @partition @brand_manifest_policy @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: brand_manifest_policy partition validation - <partition>
    Given the tenant brand_manifest_policy is "<policy>"
    And the Buyer <authentication>
    And the request <brand>
    When the Buyer Agent sends a valid get_products request
    Then the discovery result should be <outcome>
    # LOCAL CORRECTION (mirror upstream in adcp-req): declare each row's actual policy,
    # credentials and brand presence, then grade product IDs or a wire refusal. The policy
    # names are seller configuration, not fields of the AdCP request. Every policy except
    # public needs a credential. The resolver checks the credential before the product tool
    # checks the brand, so an anonymous caller gets AUTH_MISSING with or without a brand
    # (#2593). PERMISSION_DENIED is the require_brand refusal of an authenticated caller who
    # sends no brand.
    # LOCALLY-ADDED rows (#2593): require_brand_no_auth, require_brand_neither, and
    # unknown_policy_no_auth. "flexible" stands for any stored value outside the three
    # policies; it is not public, so it needs a credential. AdCP 3.2.7 leaves anonymous
    # product discovery to the seller, and no storyboard grades it.
    # @source repo=adcp ref=v3.2.7 path=docs/building/by-layer/L2/authentication.mdx section="Public Operations (No Authentication Required)"
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx section="Authentication Behavior"
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json

    Examples:
      | partition                  | policy        | authentication                             | brand                                  | outcome                 |
      | public_policy              | public        | has no authentication credentials          | does NOT include a brand field         | products prod_a_banner  |
      | require_auth_authenticated | require_auth  | is authenticated with a valid principal_id | does NOT include a brand field         | products prod_a_banner  |
      | require_brand_with_brand   | require_brand | is authenticated with a valid principal_id | includes brand {"domain": "acme.com"}   | products prod_a_banner  |
      | require_auth_anonymous     | require_auth  | has no authentication credentials          | does NOT include a brand field         | error AUTH_MISSING      |
      | require_brand_no_brand     | require_brand | is authenticated with a valid principal_id | does NOT include a brand field         | error PERMISSION_DENIED |
      | require_brand_no_auth      | require_brand | has no authentication credentials          | includes brand {"domain": "acme.com"}   | error AUTH_MISSING      |
      | require_brand_neither      | require_brand | has no authentication credentials          | does NOT include a brand field         | error AUTH_MISSING      |
      | unknown_policy_no_auth     | flexible      | has no authentication credentials          | does NOT include a brand field         | error AUTH_MISSING      |

  @T-UC-001-partition-brief-policy @partition @brief_policy @analysis-2026-05-25 @schema-v3.1
  Scenario Outline: brief_policy partition validation - <partition>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request under <partition> conditions
    Then the result should be <outcome>
    # ----------------------------------------------------------
    # allowed_principal_ids partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Valid partitions
      | partition                      | outcome                                  |
      | policy_disabled                | request proceeds (no check performed)    |
      | policy_allowed                 | request proceeds (LLM returned ALLOWED)  |
      | policy_service_unavailable     | error: SERVICE_UNAVAILABLE               |
      | policy_requires_human_review   | plan escalated for human review (regardless of enforcement level) |

    Examples: Invalid partitions
      | partition                   | outcome                                  |
      | policy_blocked              | error: POLICY_VIOLATION                  |
      | policy_restricted_review    | error: POLICY_VIOLATION (restricted)     |

  @T-UC-001-partition-principal @partition @allowed_principal_ids @analysis-2026-03-09 @schema-v3.1 @implementation-only
  Scenario Outline: allowed_principal_ids partition validation - <partition>
    Given the Buyer <authentication>
    And the tenant brand_manifest_policy is "public"
    And the catalog also contains a product <restriction>
    When the Buyer Agent sends a valid get_products request
    Then the discovery result should be <outcome>
    # LOCAL CORRECTION (mirror upstream in adcp-req): each row declares the caller and the
    # second product's restriction, and grades the products[] the buyer receives. The
    # Background's product carries no restriction, so it is in every row.
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx section="Authentication Behavior"
    # ----------------------------------------------------------
    # anonymous_pricing partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Valid partitions
      | partition             | authentication                             | restriction                              | outcome                              |
      | unrestricted_null     | has no authentication credentials          | with allowed_principal_ids null          | products prod_a_banner, prod_b_video |
      | unrestricted_empty    | has no authentication credentials          | with an empty allowed_principal_ids list | products prod_a_banner, prod_b_video |
      | principal_in_list     | is authenticated with a valid principal_id | restricted to the Buyer                  | products prod_a_banner, prod_b_video |

    Examples: Invalid partitions
      | partition               | authentication                             | restriction                          | outcome                |
      | principal_not_in_list   | is authenticated with a valid principal_id | restricted to an authenticated buyer | products prod_a_banner |
      | anonymous_restricted    | has no authentication credentials          | restricted to an authenticated buyer | products prod_a_banner |

  @T-UC-001-partition-anon-pricing @partition @anonymous_pricing @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: anonymous_pricing partition validation - <partition>
    Given the Buyer <authentication>
    And the tenant brand_manifest_policy is "public"
    When the Buyer Agent sends a valid get_products request
    Then every product should <pricing>
    # LOCAL CORRECTION (mirror upstream in adcp-req): each row declares its caller. Anonymous
    # suppression keeps option metadata without price values, because core/product.json
    # requires at least one pricing option; "pricing_options set to []" is not schema-valid.
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx section="Authentication Behavior"
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/product.json
    # ----------------------------------------------------------
    # relevance_score partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Valid partitions
      | partition                    | authentication                             | pricing                                      |
      | authenticated_full_pricing   | is authenticated with a valid principal_id | retain its full pricing_options              |
      | anonymous_suppressed         | has no authentication credentials          | have pricing options without price values    |

  @T-UC-001-partition-relevance @partition @relevance_score @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: relevance_score partition validation - <partition>
    Given the Buyer is authenticated with a valid principal_id
    And ranking is configured with the seller's AI in ai_config
    And a product has relevance_score <score>
    When the Buyer Agent sends a get_products request in <buying_mode> buying mode
    Then the discovery result should be <outcome>
    # LOCAL CORRECTION (mirror upstream in adcp-req): each row declares the score the
    # seller's AI gives the Background's product and the request's buying_mode (only brief mode
    # sends a brief), and grades the products[] the buyer receives.
    # ----------------------------------------------------------
    # pricing_option_xor partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Valid partitions
      | partition              | score | buying_mode | outcome                |
      | above_threshold        | 0.15  | brief       | products prod_a_banner |
      | ranking_not_applied    | 0.05  | wholesale   | products prod_a_banner |

    Examples: Invalid partitions
      | partition              | score | buying_mode | outcome                |
      | below_threshold        | 0.05  | brief       | no products            |

  @T-UC-001-partition-pricing-xor @partition @pricing_option_xor @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: pricing_option_xor partition validation - <partition>
    Given a product has pricing_option configuration
    When the system validates the pricing option XOR constraint
    Then the result should be <outcome>
    # ----------------------------------------------------------
    # product_required_fields partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Valid partitions
      | partition           | outcome                |
      | fixed_pricing       | valid (fixed price)    |
      | auction_pricing     | valid (auction price)  |
      | cpa_model           | valid (CPA always fixed) |
      | auction_no_floor    | valid (v3.1 auction, no explicit floor) |
      | max_bid_ceiling     | valid (max_bid ceiling semantics) |

    Examples: Invalid partitions
      | partition           | outcome                |
      | both_set            | invalid (ambiguous)    |
      | neither_set         | invalid (undefined)    |

  @T-UC-001-partition-product-fields @partition @product_required_fields @analysis-2026-05-25 @schema-v3.1
  Scenario Outline: product_required_fields partition validation - <partition>
    Given a product in the database with specific field configuration
    When the system converts the product to AdCP schema
    Then the conversion result should be <outcome>
    # NOTE: v3.1 — delivery_measurement is no longer schema-required and `provider` is deprecated
    #       (replaced by structured `vendors`); the former missing_delivery_measurement_provider
    #       invalid partition is now valid and is covered by delivery_measurement_from_adapter.
    # ----------------------------------------------------------
    # catalog_brand_dependency partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Valid partitions
      | partition                          | outcome                              |
      | all_required_present               | conversion succeeds                  |
      | delivery_measurement_from_adapter  | conversion succeeds (adapter default)|
      | reporting_capabilities_from_default | conversion succeeds (minimal default)|
      | format_ids_from_profile            | conversion succeeds (profile resolved)|

    Examples: Invalid partitions
      | partition                              | outcome                            |
      | empty_format_ids                       | conversion fails (ValueError)      |
      | empty_publisher_properties             | conversion fails (ValueError)      |
      | empty_pricing_options                  | conversion fails (ValueError)      |

  @T-UC-001-partition-catalog-brand @partition @catalog @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: catalog brand dependency partition validation - <partition>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with <partition> field combination
    Then the result should be <outcome>
    # ----------------------------------------------------------
    # refinement_applied partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    # LOCAL CORRECTION (mirror upstream in adcp-req): the valid rows read "request proceeds
    # to ..." and the invalid row graded message text, which comes from the error-code table
    # and never names the field. Valid rows are "success"; the invalid row is the schema
    # refusal the pin's dependencies keyword makes it, INVALID_REQUEST naming brand.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json pointer=/dependencies

    Examples: Valid partitions
      | partition               | outcome |
      | catalog_with_brand      | success |
      | no_catalog_no_brand     | success |
      | no_catalog_with_brand   | success |

    Examples: Invalid partitions
      | partition               | outcome                                    |
      | catalog_without_brand   | error INVALID_REQUEST on brand with suggestion |

  @T-UC-001-partition-refinement @partition @refinement_applied @analysis-2026-05-25 @schema-v3.1
  Scenario Outline: refinement_applied partition validation - <partition>
    Given a refine mode response is being assembled
    When the refinement_applied array is in the <partition> state
    Then the response validity should be <outcome>
    # ----------------------------------------------------------
    # refine_entry partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Valid partitions
      | partition                       | outcome                                  |
      | exact_match_all_applied         | valid (all entries applied)               |
      | exact_match_mixed_status        | valid (mixed statuses)                   |
      | exact_match_all_unable          | valid (all unable with notes)            |
      | single_entry                    | valid (minimum 1:1 match)                |
      | status_only_minimal             | valid (status + required scope)          |
      | with_echo_fields                | valid (scope and id echoed)              |
      | absent_in_refine_mode           | valid (SHOULD, not MUST)                 |
      | absent_in_non_refine_mode       | valid (not applicable)                   |

    Examples: Invalid partitions
      | partition                       | outcome                                  |
      | count_mismatch_fewer            | invalid: fewer entries than refine array |
      | count_mismatch_more             | invalid: more entries than refine array  |
      | missing_status                  | invalid: status field required           |
      | invalid_status_value            | invalid: status not in enum              |
      | present_in_non_refine_mode      | invalid: unexpected in non-refine mode   |
      | missing_scope                   | invalid: scope discriminator required    |
      | missing_scoped_id               | invalid: product_id/proposal_id required for scoped entry |

  @T-UC-001-partition-refine-entry @partition @refine_entry @analysis-2026-05-25 @schema-v3.1
  Scenario Outline: refine_entry partition validation - <partition>
    Given a refine array entry is being validated
    When the entry matches the <partition> configuration
    Then the validation result should be <outcome>
    # v3.1: product_scope_missing_action is deprecated (action now optional, defaults to include) -
    #       covered by valid product_scope_action_defaulted above.
    # ----------------------------------------------------------
    # delivery_type partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Valid partitions
      | partition                          | outcome                               |
      | request_scope_typical              | valid (request-scoped with ask)       |
      | product_scope_include              | valid (product include)               |
      | product_scope_include_with_ask     | valid (product include with ask)      |
      | product_scope_omit                 | valid (product omit)                  |
      | product_scope_more_like_this       | valid (product more_like_this)        |
      | product_scope_mlt_with_ask         | valid (product MLT with ask)          |
      | product_scope_action_defaulted     | valid (action omitted, defaults to include) |
      | proposal_scope_include             | valid (proposal include)              |
      | proposal_scope_include_with_ask    | valid (proposal include with ask)     |
      | proposal_scope_omit               | valid (proposal omit)                 |
      | proposal_scope_action_defaulted    | valid (action omitted, defaults to include) |
      | proposal_scope_finalize            | valid (proposal finalize - firm pricing + hold) |
      | omit_with_ask_ignored              | valid (ask ignored for omit)          |
      | mixed_scope_array                  | valid (array with mixed scopes)       |

    Examples: Invalid partitions
      | partition                          | outcome                                     |
      | request_scope_with_product_id      | invalid: product_id forbidden for request scope |
      | request_scope_with_action          | invalid: action forbidden for request scope  |
      | request_scope_missing_ask          | invalid: ask required for request scope      |
      | request_scope_empty_ask            | invalid: ask minLength 1 violated            |
      | product_scope_missing_product_id   | invalid: product_id required for product scope |
      | product_scope_empty_product_id     | invalid: product_id minLength 1 violated     |
      | product_scope_invalid_action       | invalid: action not in product enum          |
      | proposal_scope_more_like_this      | invalid: more_like_this not for proposal     |
      | proposal_scope_missing_proposal_id | invalid: proposal_id required for proposal scope |
      | missing_scope                      | invalid: scope required                      |
      | invalid_scope                      | invalid: scope not in enum                   |
      | empty_array                        | invalid: refine array minItems 1 violated    |
      | id_not_found                       | invalid: referenced ID not found             |

  @T-UC-001-partition-delivery-type @partition @delivery_type @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: delivery_type partition validation - <partition>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with delivery_type filter <partition>
    Then the filter result should be <outcome>
    # ----------------------------------------------------------
    # channels partitions
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Valid partitions
      | partition          | outcome                              |
      | guaranteed         | only guaranteed products returned    |
      | non_guaranteed     | only non-guaranteed products returned|
      | not_provided       | all delivery types returned          |

    Examples: Invalid partitions
      | partition          | outcome                              |
      | unknown_value      | error: unknown delivery_type value   |

  @T-UC-001-partition-channels @partition @channels @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: channels partition validation - <partition>
    Given the Buyer is authenticated with a valid principal_id
    And the catalog also holds "prod_olv" declaring the channel olv
    And the catalog also holds "prod_retail_media" declaring the channel retail_media
    When the Buyer Agent sends a get_products request with channels filter <partition>
    Then the filter result should be <outcome>
    # The Background's product, prod_a_banner, declares no channels, so it offers the tenant
    # ad server's defaults (MockAdServer.default_channels: display, olv, streaming_audio,
    # social); a product that declares channels offers exactly those. A declared product
    # matched on the defaults instead would come back for display, social and streaming_audio,
    # and would not for retail_media, which no default names (GH #1532). The outcomes name the
    # exact products; their order is not graded.
    # The invalid rows break the request schema (an item outside enums/channels.json, an
    # empty array under minItems 1), which the pinned error-code enum calls INVALID_REQUEST:
    # "violates schema constraints". The storyboard step
    # media_buy_seller/product_filter_behavior get_filtered_brief_products grades the same
    # filter with a controller-seeded catalog.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/product-filters.json pointer=/properties/channels
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json pointer=/properties/filters/description
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json pointer=/enumDescriptions/INVALID_REQUEST

    Examples: Valid partitions
      | partition              | outcome                                             |
      | display                | products prod_a_banner                              |
      | olv                    | products prod_a_banner, prod_olv                    |
      | social                 | products prod_a_banner                              |
      | search                 | no products                                         |
      | ctv                    | no products                                         |
      | linear_tv              | no products                                         |
      | radio                  | no products                                         |
      | streaming_audio        | products prod_a_banner                              |
      | podcast                | no products                                         |
      | dooh                   | no products                                         |
      | ooh                    | no products                                         |
      | print                  | no products                                         |
      | cinema                 | no products                                         |
      | email                  | no products                                         |
      | gaming                 | no products                                         |
      | retail_media           | products prod_retail_media                          |
      | influencer             | no products                                         |
      | affiliate              | no products                                         |
      | product_placement      | no products                                         |
      | sponsored_intelligence | no products                                         |
      | not_provided           | products prod_a_banner, prod_olv, prod_retail_media |

    Examples: Invalid partitions
      | partition       | outcome                                          |
      | unknown_channel | error INVALID_REQUEST naming filters.channels[0] |
      | empty_array     | error INVALID_REQUEST naming filters.channels    |

  @T-UC-001-boundary-buying-mode @boundary @buying_mode @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: buying_mode boundary validation - <boundary_point>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request at boundary <boundary_point>
    Then the result should be <outcome>
    # ----------------------------------------------------------
    # brand_manifest_policy boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    # LOCAL CORRECTION (mirror upstream in adcp-req): "valid" / "invalid" named no wire fact.
    # A mode with its companions is "success"; a broken companion rule is INVALID_REQUEST
    # naming the companion (get-products-request.json field descriptions, refine minItems).
    # A well-formed refine request is refused: refine is refused UNSUPPORTED_FEATURE naming
    # buying_mode: this seller declares no media_buy.buying_modes, so it does not offer
    # refine (#2710 D2). enums/error-code.json: UNSUPPORTED_FEATURE, "check
    # get_adcp_capabilities and remove unsupported fields".
    # The "buying_mode absent, v3 client" row is dropped: a request without buying_mode cannot be told apart from a pre-v3 one (this seller
    # serves major 3 only, so a client that declares major 2 is refused VERSION_UNSUPPORTED),
    # and the pin says such a request SHOULD default to 'brief'. This seller does (#2710 D1).

    Examples: Boundary values
      | boundary_point                                                            | outcome   |
      | buying_mode='brief' with brief present (valid brief mode)                 | success |
      | buying_mode='wholesale' with no brief, no refine (valid wholesale mode)   | success |
      | buying_mode='refine' with refine=[1 entry] (valid refine mode, minItems boundary) | error UNSUPPORTED_FEATURE on buying_mode with suggestion |
      # LOCALLY-ADDED: refinement is unsupported even without brief, brand or filters.
      # AdCP 3.2.7 enums/error-code.json: UNSUPPORTED_FEATURE; no storyboard grades this refusal.
      | buying_mode='refine' without brief, brand or filters                     | error UNSUPPORTED_FEATURE on buying_mode with suggestion |
      | buying_mode absent, pre-v3 client (defaulted to brief)                    | success   |
      # LOCAL CORRECTION (mirror upstream in adcp-req): "invalid" named no wire fact; a mode
      # outside the pinned enum is INVALID_REQUEST naming buying_mode.
      | buying_mode='auction' (unknown enum value)                                | error INVALID_REQUEST on buying_mode with suggestion |
      | buying_mode='brief', brief absent (required companion missing)            | error INVALID_REQUEST on brief with suggestion |
      | buying_mode='brief', refine present (prohibited companion present)        | error INVALID_REQUEST on refine with suggestion |
      | buying_mode='wholesale', brief present (prohibited companion present)     | error INVALID_REQUEST on brief with suggestion |
      | buying_mode='wholesale', refine present (prohibited companion present)    | error INVALID_REQUEST on refine with suggestion |
      | buying_mode='refine', refine absent (required companion missing)          | error INVALID_REQUEST on refine with suggestion |
      | buying_mode='refine', refine=[] (minItems:1 boundary violation)           | error INVALID_REQUEST on refine with suggestion |
      | buying_mode='refine', brief present (prohibited companion present)        | error INVALID_REQUEST on brief with suggestion |

  @T-UC-001-boundary-brand-policy @boundary @brand_manifest_policy @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: brand_manifest_policy boundary validation - <boundary_point>
    Given the tenant brand_manifest_policy is configured
    When the Buyer Agent sends a get_products request at boundary <boundary_point>
    Then the result should be <outcome>
    # ----------------------------------------------------------
    # brief_policy boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                   | outcome   |
      | public policy (no restrictions)  | valid     |
      | require_auth + authenticated     | valid     |
      | require_auth + anonymous         | invalid   |
      | require_brand + brand present    | valid     |
      | require_brand + no brand         | invalid   |

  @T-UC-001-boundary-brief-policy @boundary @brief_policy @analysis-2026-05-25 @schema-v3.1
  Scenario Outline: brief_policy boundary validation - <boundary_point>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request at boundary <boundary_point>
    Then the result should be <outcome>
    # ----------------------------------------------------------
    # allowed_principal_ids boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                               | outcome   |
      | policy disabled                              | valid     |
      | evaluation passes                            | valid     |
      | enforcement 'must' violated                  | invalid   |
      | LLM service unavailable                      | invalid   |
      | policy requires_human_review: true           | valid     |

  @T-UC-001-boundary-principal @boundary @allowed_principal_ids @analysis-2026-03-09 @schema-v3.1 @implementation-only
  Scenario Outline: allowed_principal_ids boundary validation - <boundary_point>
    Given the Buyer <authentication>
    And the tenant brand_manifest_policy is "public"
    And the catalog also contains a product <restriction>
    When the Buyer Agent sends a valid get_products request
    Then the discovery result should be <outcome>
    # LOCAL CORRECTION (mirror upstream in adcp-req): as in the partition outline, "valid" and
    # "invalid" become the products[] the buyer receives.
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_products.mdx section="Authentication Behavior"
    # ----------------------------------------------------------
    # anonymous_pricing boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                     | authentication                             | restriction                              | outcome                              |
      | allowed_principal_ids null         | is authenticated with a valid principal_id | with allowed_principal_ids null          | products prod_a_banner, prod_b_video |
      | allowed_principal_ids empty array  | is authenticated with a valid principal_id | with an empty allowed_principal_ids list | products prod_a_banner, prod_b_video |
      | principal in allow-list            | is authenticated with a valid principal_id | restricted to the Buyer                  | products prod_a_banner, prod_b_video |
      | principal not in allow-list        | is authenticated with a valid principal_id | restricted to an authenticated buyer     | products prod_a_banner                |
      | anonymous + restricted product     | has no authentication credentials          | restricted to an authenticated buyer     | products prod_a_banner                |

  @T-UC-001-boundary-anon-pricing @boundary @anonymous_pricing @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: anonymous_pricing boundary validation - <boundary_point>
    Given the Buyer <authentication>
    And the tenant brand_manifest_policy is "public"
    When the Buyer Agent sends a valid get_products request
    Then every product should <pricing>
    # LOCAL CORRECTION (mirror upstream in adcp-req): as in the partition outline.
    # ----------------------------------------------------------
    # relevance_score boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                     | authentication                             | pricing                                   |
      | authenticated (full pricing)       | is authenticated with a valid principal_id | retain its full pricing_options           |
      | anonymous (pricing suppressed)     | has no authentication credentials          | have pricing options without price values |

  @T-UC-001-boundary-relevance @boundary @relevance_score @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: relevance_score boundary validation - <boundary_point>
    Given the Buyer is authenticated with a valid principal_id
    And ranking is configured with the seller's AI in ai_config
    And a product has relevance_score <score>
    When the Buyer Agent sends a get_products request in <buying_mode> buying mode
    Then the discovery result should be <outcome>
    # LOCAL CORRECTION (mirror upstream in adcp-req): as in the partition outline. 0.1 is
    # included and anything below it is not.
    # ----------------------------------------------------------
    # pricing_option_xor boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                               | score | buying_mode | outcome                |
      | score = 0.1 (threshold, included)            | 0.1   | brief       | products prod_a_banner |
      | score = 0.09 (just below threshold)          | 0.09  | brief       | no products            |
      | score = 0.0 (minimum)                        | 0.0   | brief       | no products            |
      | ranking not applied (no brief)               | 0.0   | wholesale   | products prod_a_banner |

  @T-UC-001-boundary-pricing-xor @boundary @pricing_option_xor @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: pricing_option_xor boundary validation - <boundary_point>
    Given a product has pricing_option configuration
    When the system validates the pricing option at boundary <boundary_point>
    Then the result should be <outcome>
    # v3.1 (BR-RULE-006): "neither present" split into two boundaries — schema-valid
    #   (auction without explicit floor) vs salesagent code enforcement (still rejects, gap).
    #   max_bid=true on bid-based models (cpm/cpc/cpcv/cpv/vcpm): bid_price = buyer ceiling.
    # ----------------------------------------------------------
    # product_required_fields boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                                   | outcome   |
      | fixed_price only (valid fixed)                   | valid     |
      | floor_price only (valid auction)                 | valid     |
      | both present (mutually exclusive)                | invalid   |
      | neither present, v3.1 schema (auction, no floor) | valid     |
      | neither present, salesagent code enforcement     | invalid   |
      | max_bid=true on bid-based auction model          | valid     |

  @T-UC-001-boundary-product-fields @boundary @product_required_fields @analysis-2026-05-25 @schema-v3.1
  Scenario Outline: product_required_fields boundary validation - <boundary_point>
    Given a product in the database with specific field configuration
    When the system converts the product at boundary <boundary_point>
    Then the conversion result should be <outcome>
    # v3.1: boundary "delivery_measurement without provider field" is deprecated
    #       (provider optional/deprecated → now schema-valid); omitted from active rows.
    # ----------------------------------------------------------
    # catalog_brand_dependency boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                                                    | outcome   |
      | all arrays with 1 item + delivery_measurement + reporting_capabilities present | valid |
      | format_ids empty (0 items)                                        | invalid   |
      | publisher_properties empty (0 items)                              | invalid   |
      | pricing_options empty (0 items)                                   | invalid   |
      | delivery_measurement absent from DB, adapter provides default     | valid     |
      | reporting_capabilities absent from DB, code provides minimal default | valid  |

  @T-UC-001-boundary-catalog-brand @boundary @catalog @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: catalog brand dependency boundary validation - <boundary_point>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request at boundary <boundary_point>
    Then the result should be <outcome>
    # ----------------------------------------------------------
    # refinement_applied boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    # LOCAL CORRECTION (mirror upstream in adcp-req): "valid" / "invalid" named no wire
    # fact. "valid" is "success"; "invalid" is the refusal the pin's dependencies keyword
    # makes it, INVALID_REQUEST naming brand.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json pointer=/dependencies

    Examples: Boundary values
      | boundary_point                                                       | outcome   |
      | catalog present + brand present (both provided)                      | success   |
      | catalog absent + brand absent (neither provided)                     | success   |
      | catalog absent + brand present (brand alone)                         | success   |
      | catalog present + brand absent (dependency violation)                | error INVALID_REQUEST on brand with suggestion |
      | catalog present + brand with domain only (minimal brand-ref)         | success   |
      | catalog present + brand with domain and brand_id (full brand-ref)    | success   |

  @T-UC-001-boundary-refinement @boundary @refinement_applied @analysis-2026-05-25 @schema-v3.1
  Scenario Outline: refinement_applied boundary validation - <boundary_point>
    Given a refine mode response is being validated
    When the refinement_applied array is at boundary <boundary_point>
    Then the validity should be <outcome>
    # ----------------------------------------------------------
    # refine_entry boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                                                             | outcome   |
      | 1 refine entry, 1 refinement_applied entry (minimum valid pair)            | valid     |
      | 3 refine entries, 3 refinement_applied entries (multi-entry exact match)    | valid     |
      | 3 refine entries, 2 refinement_applied entries (fewer than expected)        | invalid   |
      | 1 refine entry, 2 refinement_applied entries (more than expected)           | invalid   |
      | 0 refinement_applied entries for N refine entries (empty array)             | invalid   |
      | status='applied' (ask fully fulfilled)                                     | valid     |
      | status='partial' (ask partially fulfilled)                                 | valid     |
      | status='unable' (ask could not be fulfilled)                               | valid     |
      | status missing from entry (required field absent)                          | invalid   |
      | status='rejected' (unknown enum value)                                     | invalid   |
      | scope + product_id echoed from product refine entry (cross-validation present) | valid  |
      | scope omitted from entry (v3.1: required discriminator — invalid)           | invalid   |
      | product-scoped entry omits product_id (v3.1: required when scope='product') | invalid   |
      | scope='campaign' (unknown enum value)                                      | invalid   |
      | refinement_applied present in refine mode response (SHOULD)                | valid     |
      | refinement_applied absent in refine mode response (SHOULD, not MUST — allowed) | valid |
      | refinement_applied absent in brief mode response (correct — not applicable)    | valid |
      | refinement_applied present in brief mode response (unexpected)             | invalid   |
      | status='partial' with notes (recommended practice)                         | valid     |
      | status='partial' without notes (allowed but not recommended)               | valid     |
      | status='unable' with notes (recommended practice)                          | valid     |
      | status='applied' without notes (typical — no explanation needed)           | valid     |

  @T-UC-001-boundary-refine-entry @boundary @refine_entry @analysis-2026-05-25 @schema-v3.1
  Scenario Outline: refine_entry boundary validation - <boundary_point>
    Given a refine array entry is being validated
    When the entry is at boundary <boundary_point>
    Then the validation result should be <outcome>
    # ----------------------------------------------------------
    # delivery_type boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                                                    | outcome   |
      | ask at minLength (1 char)                                         | valid     |
      | ask empty string (0 chars)                                        | invalid   |
      | product_id at minLength (1 char)                                  | valid     |
      | product_id empty string (0 chars)                                 | invalid   |
      | refine array with 1 entry (at minItems)                           | valid     |
      | refine array with 0 entries (below minItems)                      | invalid   |
      | request scope with only scope+ask (no extra fields)               | valid     |
      | request scope with scope+ask+product_id (extra field)             | invalid   |
      | request scope with scope+ask+action (extra field)                 | invalid   |
      | product action=include                                            | valid     |
      | product action=omit                                               | valid     |
      | product action=more_like_this                                     | valid     |
      | product action=replace (unknown)                                  | invalid   |
      | proposal action=include                                           | valid     |
      | proposal action=omit                                              | valid     |
      | proposal action=finalize                                          | valid     |
      | proposal action=more_like_this (not in proposal enum)             | invalid   |
      | product action absent (defaults to include)                       | valid     |
      | proposal action absent (defaults to include)                      | valid     |
      | scope=request                                                     | valid     |
      | scope=product                                                     | valid     |
      | scope=proposal                                                    | valid     |
      | scope=campaign (unknown)                                          | invalid   |
      | scope absent                                                      | invalid   |
      | omit action with ask present (ask ignored)                        | valid     |
      | ask absent on product include (optional field omitted)            | valid     |

  @T-UC-001-boundary-delivery-type @boundary @delivery_type @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: delivery_type boundary validation - <boundary_point>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with delivery_type at boundary <boundary_point>
    Then the filter result should be <outcome>
    # ----------------------------------------------------------
    # channels boundaries
    # ----------------------------------------------------------
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Boundary values
      | boundary_point                           | outcome   |
      | guaranteed (first enum value)            | valid     |
      | non_guaranteed (last enum value)         | valid     |
      | Not provided (no delivery type filter)   | valid     |
      | Unknown string not in enum               | invalid   |

  @T-UC-001-boundary-channels @boundary @channels @analysis-2026-03-09 @schema-v3.1
  Scenario Outline: channels boundary validation - <boundary_point>
    Given the Buyer is authenticated with a valid principal_id
    When the Buyer Agent sends a get_products request with channels at boundary <boundary_point>
    Then the filter result should be <outcome>

    Examples: Boundary values
      | boundary_point                           | outcome   |
      | display (first enum value)               | valid     |
      | product_placement (last enum value)      | valid     |
      | Not provided (no channel filter)         | valid     |
      | Unknown string not in enum               | invalid   |
      | Empty array                              | invalid   |

  @T-UC-001-nfr-001 @nfr @nfr-001 @analysis-2026-03-09 @schema-v3.1
  Scenario: NFR-001 - Security hardening on product discovery
    Given an untyped exception is raised inside the dispatched skill's business logic
    When the Buyer Agent sends a get_products request with a brief
    Then the error is compliant with the AdCP error spec
    And the response is an error with code "INTERNAL_ERROR" and no raw exception text
    # LOCAL CORRECTION (mirror upstream in adcp-req): the generated scenario sent a generic
    # request under "the Seller Agent enforces security hardening" and asserted three Thens
    # no wire can grade ("validated against schema before processing", "authentication
    # checked before any data access", "no internal system details should leak"). The one
    # obligation the pin states is the last: transport-errors.mdx Security Considerations,
    # "Implementations MUST NOT include: Internal service names, hostnames, or IP addresses;
    # Database error text ...". It is graded through the wire-safety steps
    # (tests/bdd/steps/domain/security_wire_safety.py): an untyped fault carrying a fake DSN
    # inside get_products reaches the buyer with none of its text anywhere in the envelope,
    # the fault pinned by type in the boundary log. This scenario replaces the hand-authored
    # BR-SECURITY-001 feature, which graded the same fault the same way.
    # The graded obligation is that no-leak scan, NOT the error code: AdCP 3.2.7 defines no
    # generic INTERNAL_ERROR ("The catalog has no generic `INTERNAL_ERROR` code by design",
    # error-handling.mdx). "INTERNAL_ERROR" is this seller's own CODE_TABLE code for an
    # untyped fault and is EXCLUDED from the upstream mirror: adcp-req should state only that
    # the error carries none of the fault's internal text.
    # @source repo=adcp ref=v3.2.7 path=docs/building/operating/transport-errors.mdx

  @T-UC-001-nfr-002 @nfr @nfr-002 @analysis-2026-03-09 @schema-v3.1
  Scenario: NFR-002 - Prompt injection defense for brief and refine.ask
    Given the Seller Agent enforces prompt injection defense
    When the Buyer Agent sends a get_products request with a brief containing injection attempts
    Then the brief should be sanitized before passing to the LLM
    And the system should not execute injected instructions
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-nfr-003 @nfr @nfr-003 @analysis-2026-03-09 @schema-v3.1
  Scenario: NFR-003 - Audit logging for product discovery
    Given the tenant has advertising_policy enabled
    And the seller's AI is configured in ai_config
    And the LLM evaluates the brief as ALLOWED
    When the Buyer Agent sends a get_products request with a compliant brief
    Then the request should be logged with timestamp, principal_id, and request parameters
    And the response should be logged with status and product count
    And policy check results should be logged (operation: policy_check)
    # LOCAL CORRECTION (mirror upstream in adcp-req): the Given read "the Seller Agent has
    # audit logging enabled", which no seller state expresses (every get_products call writes
    # its audit row), and nothing ran the policy check the third Then reads. The Givens now
    # enable the advertising policy on the seller's own AI with an ALLOWED verdict, so a
    # policy_check row exists, and the When sends the brief that verdict answers to. "Request
    # parameters" is the summary the get_products row records (brief_length, has_filters,
    # has_brand), not the request verbatim. Audit logging is implementation-only: no AdCP
    # obligation, and no storyboard grades it.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-nfr-004 @nfr @nfr-004 @analysis-2026-03-09 @schema-v3.1
  Scenario: NFR-004 - Response latency SLA for product discovery
    Given the Seller Agent has latency SLA requirements
    When the Buyer Agent sends a get_products request
    Then the response should be returned within the configured SLA threshold
    And LLM calls (policy check, ranking) should have timeout guards
    And external calls (property list, signals agents) should have timeout guards

  @T-UC-001-sandbox-happy @invariant @br-rule-209 @sandbox
  Scenario: Sandbox account receives simulated products with sandbox flag
    Given the Buyer is authenticated with a valid principal_id
    And the request targets a sandbox account
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | brief                            |
    | brief       | Display ads for tech audience Q4 |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And the response should contain "products" array
    And the response should include sandbox equals true
    And no real billing records should have been created
    # BR-RULE-209 INV-1: inputs validated same as production
    # BR-RULE-209 INV-2: real ad platform calls suppressed
    # BR-RULE-209 INV-3: real billing suppressed
    # BR-RULE-209 INV-4: response includes sandbox: true
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-sandbox-production @invariant @br-rule-209 @sandbox
  Scenario: Production account response does not include sandbox flag
    Given the Buyer is authenticated with a valid principal_id
    And the request targets a production account
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | brief                            |
    | brief       | Display ads for tech audience Q4 |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And the response should contain "products" array
    And the response should not include a sandbox field
    # BR-RULE-209 INV-5: production account -> sandbox absent
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-sandbox-validation @invariant @br-rule-209 @sandbox
  Scenario: Sandbox account with invalid input returns real validation error
    Given the Buyer is authenticated with a valid principal_id
    And the request targets a sandbox account
    When the Buyer Agent sends a get_products request with:
    | field       | value     |
    | buying_mode | brief     |
    Then the response should indicate a validation error
    And the error should be a real validation error, not simulated
    And the error should include a suggestion for how to fix the issue
    # BR-RULE-209 INV-7: sandbox validation errors are real
    # POST-F3: suggestion field present
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-boundary-sandbox-response @boundary @sandbox @schema-v3.1
  Scenario Outline: sandbox response flag boundary validation - <boundary_point>
    Given the Buyer is authenticated with a valid principal_id
    When the get_products response is assembled at boundary <boundary_point>
    Then the sandbox-flag result should be <outcome>
    # v3.1: sandbox response-flag boundaries for get_products. Cross-operation sandbox boundaries
    #       (list_accounts filter, sync_accounts request item, capability declaration, media-buy
    #       budget) belong to UC-010 (get_adcp_capabilities) and UC-011 (list/sync_accounts) features.

    Examples: Boundary values
      | boundary_point                                     | outcome |
      | sandbox: true in response (sandbox account)        | valid   |
      | sandbox absent in response (production account)    | valid   |
      | sandbox: false in response (explicit production)   | valid   |

  @T-UC-001-v31-collection-product @v3.1 @collection @schema-v3.1
  Scenario: Product references a publisher-declared collection with kind and cadence
    Given the Buyer is authenticated with a valid principal_id
    And the publisher's adagents.json declares a collection with collection_id "ny-times-daily" and kind "publication" and cadence "daily"
    And a product references this collection via a collection selector
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | brief                            |
    | brief       | Display ads for tech audience Q4 |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And the response should contain "products" array
    And the matched product should include a collection reference resolvable to collection_id "ny-times-daily"
    And the resolved collection should have kind "publication"
    And the resolved collection should have cadence "daily"
    # POST-S1, POST-S2: Buyer can evaluate inventory in the context of its recurring container
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-collection-status-ended @v3.1 @collection @collection-status
  Scenario: Collection with status "ended" is surfaced with status indicator
    Given the Buyer is authenticated with a valid principal_id
    And the publisher declares a collection with status "ended"
    And a product references this ended collection
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | wholesale                        |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And any product referencing the ended collection should expose collection.status equal to "ended"
    # G36: ended collection visibility behavior is observable to the buyer
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-limited-series @v3.1 @collection @limited-series
  Scenario: Limited-series collection declares total_installments and bounded run
    Given the Buyer is authenticated with a valid principal_id
    And the publisher declares a collection with a limited_series block specifying total_installments 8 starts "2026-09-01T00:00:00Z" and ends "2026-10-27T00:00:00Z"
    And a product references this limited-series collection
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | brief                            |
    | brief       | Tentpole sponsorship for Q4 limited series |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And the matched product's collection should include limited_series with total_installments 8
    And the limited_series.starts should be "2026-09-01T00:00:00Z"
    And the limited_series.ends should be "2026-10-27T00:00:00Z"
    # POST-S1, POST-S2: Buyer can evaluate bounded inventory windows
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-collection-distribution-cross-platform @v3.1 @collection @collection-distribution
  Scenario: Collection distribution carries platform-specific identifiers across publishers
    Given the Buyer is authenticated with a valid principal_id
    And the publisher declares a collection with a distribution entry for publisher_domain "youtube.com" with identifier type "youtube_channel_id" and value "UCabc123"
    And the same collection declares a distribution entry for publisher_domain "spotify.com" with identifier type "spotify_collection_id" and value "spfy_xyz"
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | wholesale                        |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And the matched product's collection.distribution should include both publisher_domain entries
    And each distribution entry should carry at least one identifier with a typed value
    # POST-S1, POST-S8: Buyer can correlate the same logical collection across sellers
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-deadline-policy-applied @v3.1 @collection @deadline-policy
  Scenario: Collection deadline policy applies default lead times to installments
    Given the Buyer is authenticated with a valid principal_id
    And a collection declares a deadline_policy with booking_lead_days 7 and cancellation_lead_days 3 and material_stages "draft" lead_days 14 and "final" lead_days 7
    And a product references this collection and exposes upcoming installments without explicit deadlines
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | brief                            |
    | brief       | Pre-roll for upcoming episodes   |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And each installment should derive its booking_deadline from scheduled_at minus 7 days
    And each installment should derive its draft_material_deadline from scheduled_at minus 14 days
    And booking_lead_days should be greater than or equal to cancellation_lead_days
    # POST-S1, POST-S2: Buyer can evaluate when material is due relative to airing
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-deadline-policy-business-days @v3.1 @collection @deadline-policy
  Scenario: Deadline policy with business_days_only counts business days only
    Given the Buyer is authenticated with a valid principal_id
    And a collection declares a deadline_policy with booking_lead_days 5 and business_days_only true
    And the installment scheduled_at falls on a Monday
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | brief                            |
    | brief       | Newsletter sponsorship           |
    | brand       | {"domain": "acme.com"}           |
    Then the booking_deadline should be calculated using business days (Monday-Friday) only
    And weekends should be excluded from the lead-time computation
    # G41: business-day calendar semantics are exercised
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-installment-override-deadline @v3.1 @collection @deadline-policy
  Scenario: Installment with explicit deadlines overrides the collection deadline policy
    Given the Buyer is authenticated with a valid principal_id
    And a collection declares a deadline_policy with booking_lead_days 7
    And one installment of that collection declares an explicit booking_deadline
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | wholesale                        |
    | brand       | {"domain": "acme.com"}           |
    Then the override installment should use its explicit booking_deadline value
    And other installments without explicit deadlines should fall back to the collection deadline_policy
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-placement-definition-reuse @v3.1 @placement-definition
  Scenario: Product reuses a placement_id registered in adagents.json placement_definitions
    Given the Buyer is authenticated with a valid principal_id
    And the publisher's adagents.json declares a placement_definition with placement_id "homepage-banner" scoped to property_tags including "premium"
    And a product references placement_id "homepage-banner"
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | brief                            |
    | brief       | Display ads for tech audience Q4 |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And the matched product's placement_id "homepage-banner" should resolve to the registered placement_definition
    And the resolved placement_definition should expose its registered property_tags and format_ids
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-placement-definition-anyof @v3.1 @placement-definition @schema-anyof
  Scenario Outline: placement-definition anyOf(property_ids, property_tags) - <case>
    Given the publisher's adagents.json declares a placement_definition with placement_id "p1"
    And the placement_definition has <scoping_present>
    When the seller validates the adagents.json placement_definition
    Then the placement_definition should be <validity>
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples:
      | case               | scoping_present                       | validity |
      | property_ids only  | property_ids ["prop-1"]               | valid    |
      | property_tags only | property_tags ["premium"]             | valid    |
      | both present       | property_ids ["prop-1"] and property_tags ["premium"] | valid    |
      | neither present    | no property_ids and no property_tags  | invalid  |

  @T-UC-001-v31-seller-agent-ref @v3.1 @seller-agent-ref @federation
  Scenario: Federated product exposes a seller_agent_ref with agent_url
    Given the Buyer is authenticated with a valid principal_id
    And a product is served by a federated seller agent with agent_url "https://agent.acme.example"
    And the property publisher's adagents.json lists "https://agent.acme.example" in authorized_agents
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | wholesale                        |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And the federated product should expose a seller_agent_ref with agent_url "https://agent.acme.example"
    And the agent_url should use the https scheme
    And the seller_agent_ref should not populate the reserved id slot
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-seller-agent-ref-not-authorized @v3.1 @seller-agent-ref @federation
  Scenario: Seller agent reference not in authorized_agents is rejected as seller_not_authorized
    Given the Buyer is authenticated with a valid principal_id
    And a product declares seller_agent_ref.agent_url "https://rogue-psatest.com"
    And the property publisher's adagents.json does NOT list "https://rogue-psatest.com" in authorized_agents
    When the seller validates the product
    Then the seller should reject the seller_agent_ref with error code "seller_not_authorized"
    And the URL comparison should use AdCP canonicalization rules rather than byte equality
    # G40: URL canonicalization and seller_not_authorized error shape are exercised
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-genre-taxonomy-iab @v3.1 @collection @genre-taxonomy
  Scenario: Collection declares iab_content_3.0 genre_taxonomy with taxonomy IDs
    Given the Buyer is authenticated with a valid principal_id
    And a collection declares genre_taxonomy "iab_content_3.0" and genre values "IAB1-1" and "IAB1-2"
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | brief                            |
    | brief       | News content sponsorship          |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And the resolved collection's genre_taxonomy should be "iab_content_3.0"
    And each genre value should be a valid identifier within the declared taxonomy
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-genre-taxonomy-custom @v3.1 @collection @genre-taxonomy
  Scenario: Collection with custom genre_taxonomy uses free-form values
    Given the Buyer is authenticated with a valid principal_id
    And a collection declares genre_taxonomy "custom" and genre values "publisher-pop-culture" and "publisher-deep-dive"
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | wholesale                        |
    | brand       | {"domain": "acme.com"}           |
    Then the response status should be "completed"
    And the resolved collection's genre_taxonomy should be "custom"
    And genre values should be passed through verbatim without taxonomy validation
    # G38: taxonomy validation is conditional on the declared taxonomy
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-production-quality-tiers @v3.1 @collection @production-quality
  Scenario Outline: Collection production_quality maps to OpenRTB content.prodq - <quality>
    Given a collection declares production_quality "<quality>"
    When a buyer requests products referencing that collection
    Then the resolved collection.production_quality should equal "<quality>"
    And the OpenRTB content.prodq value should equal <openrtb_prodq>
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples:
      | quality      | openrtb_prodq |
      | professional | 1             |
      | prosumer     | 2             |
      | ugc          | 3             |

  @T-UC-001-v31-collection-relationship @v3.1 @collection @collection-relationship
  Scenario: Related collections expose typed relationships
    Given a collection "after-show" declares a related_collections entry with collection_id "main-show" and relationship "spinoff"
    When the Buyer Agent sends a get_products request with:
    | field       | value                            |
    | buying_mode | wholesale                        |
    | brand       | {"domain": "acme.com"}           |
    Then the resolved collection.related_collections should include collection_id "main-show" with relationship "spinoff"
    And the relationship value should be one of "spinoff", "companion", "sequel", "prequel", or "crossover"
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-v31-collection-cadence-partition @v3.1 @collection @partition
  Scenario Outline: collection-cadence partition validation - <cadence>
    Given a collection declares cadence "<cadence>"
    When the seller validates the collection schema
    Then the cadence value should be <validity>
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples:
      | cadence    | validity |
      | daily      | valid    |
      | weekly     | valid    |
      | monthly    | valid    |
      | seasonal   | valid    |
      | event      | valid    |
      | irregular  | valid    |
      | hourly     | invalid  |
      | quarterly  | invalid  |

  @T-UC-001-v31-distribution-identifier-types @v3.1 @collection @collection-distribution @partition
  Scenario Outline: distribution-identifier-type partition validation - <id_type>
    Given a collection_distribution entry uses identifier type "<id_type>"
    When the seller validates the collection-distribution schema
    Then the identifier type should be <validity>
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples:
      | id_type               | validity |
      | apple_podcast_id      | valid    |
      | spotify_collection_id | valid    |
      | youtube_channel_id    | valid    |
      | imdb_id               | valid    |
      | gracenote_id          | valid    |
      | eidr_id               | valid    |
      | domain                | valid    |
      | facebook_page_id      | invalid  |
      | x_handle              | invalid  |

  @T-UC-001-v31-publisher-identifier-types @v3.1 @publisher-identifier @partition
  Scenario Outline: publisher-identifier-types partition validation - <id_type>
    Given a publisher identity declares identifier type "<id_type>"
    When the seller validates the publisher identifier
    Then the identifier type should be <validity>

    Examples:
      | id_type   | validity |
      | tag_id    | valid    |
      | duns      | valid    |
      | lei       | valid    |
      | seller_id | valid    |
      | gln       | valid    |
      | iso6166   | invalid  |
      | ein       | invalid  |

  @T-UC-001-storyboard-proposal-finalize-action @schema-v3.1 @v3.1 @proposal @refine @finalize-action
  Scenario: Proposal finalize action transitions proposal_status from draft to committed
    Given a previous get_products response returned a proposal with proposal_status "draft"
    And the buyer holds the proposal_id captured from that response
    When the Buyer Agent sends get_products with buying_mode "refine" and a refine entry with scope "proposal", proposal_id, and action "finalize"
    Then the response should contain "proposals" array
    And the finalized proposal's proposal_status should be "committed"
    And the finalized proposal should carry an "expires_at" timestamp for the inventory hold window
    And the finalized proposal should carry firm pricing rather than indicative pricing
    And the finalized proposal may carry an insertion_order with an io_id for downstream create_media_buy acceptance
    # proposal_finalize storyboard: full proposal lifecycle through get_products
    #   brief -> proposals (draft, indicative pricing)
    #   refine (scope=proposal, ask=...) -> updated proposal (still draft)
    #   refine (scope=proposal, action=finalize) -> committed (firm pricing, expires_at)
    # The finalize action is the protocol's commitment trigger -- before this, pricing
    # is indicative; after, the seller holds inventory until expires_at.
    # proposal_finalize: action=finalize is the commitment trigger; pricing transitions from indicative to firm
    # @source repo=adcp ref=v3.2.14 path=static/compliance/source/protocols/media-buy/scenarios/proposal_finalize.yaml

  @T-UC-001-storyboard-finalize-uses-refine-vocabulary @schema-v3.1 @v3.1 @proposal @refine @finalize-action
  Scenario: Finalize action is encoded as a refine entry with action "finalize" (vocabulary lock)
    Given a refine entry with scope "proposal", a proposal_id, and action "finalize"
    When the system validates the refine entry
    Then the entry should be accepted as valid (ask is ignored for finalize action)
    # The protocol expresses proposal finalization through the existing refine vocabulary
    # rather than introducing a separate finalize endpoint. The refine entry uses
    # scope=proposal, the captured proposal_id, and action=finalize; ask is ignored
    # for the finalize action (mirrors the existing INV-10 pattern for omit action).
    # proposal_finalize: vocabulary lock -- finalize is expressed via the existing refine grammar

  @T-UC-001-inv-210 @invariant @BR-RULE-210 @v3.1 @federation @schema-v3.1
  Scenario: BR-RULE-210 INV-3 holds - canonical agent_url matches an authorized agent
    Given a get_products response references a product sold by a different seller via seller-agent-ref
    And the reference's agent_url canonicalizes to an entry in the publisher's adagents.json authorized_agents[].url
    When the system resolves the seller agent reference
    Then the seller agent reference should be accepted as authorized
    # INV-3 holds: canonical agent_url matches authorized_agents entry
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

  @T-UC-001-inv-210-reject @invariant @BR-RULE-210 @error @v3.1 @federation @schema-v3.1
  Scenario Outline: BR-RULE-210 seller-agent-ref rejected - <condition>
    Given a get_products response references a product via seller-agent-ref
    When the seller agent reference is in the <condition> state
    Then the federation reference should be rejected with "seller_not_authorized"
    And the error should include a "suggestion" field
    # INV-1 (uncanonicalizable), INV-2 (no match), INV-4 (non-https), INV-5 (missing url), INV-6 (id slot) -> seller_not_authorized
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-products-request.json

    Examples: Rejection conditions
      | condition                                                             |
      | agent_url not canonicalizable (malformed authority / raw non-ToASCII host) |
      | canonical agent_url matches no authorized_agents[].url entry          |
      | agent_url uses http:// scheme against an https:// authorized entry    |
      | required agent_url absent from the reference                          |
      | reserved id slot populated by the sender (agent_url is sole authority)|

  @T-UC-001-boundary-agent-url @boundary @agent_url @v3.1 @federation @schema-v3.1
  Scenario Outline: agent_url canonicalization boundary validation - <boundary_point>
    Given a get_products response references a product via seller-agent-ref
    When the agent_url is at boundary <boundary_point>
    Then the federation authorization result should be <outcome>

    Examples: Boundary values
      | boundary_point                                                       | outcome   |
      | agent_url canonicalizes to a registered authorized_agents[].url      | valid     |
      | uppercase scheme + explicit default port canonicalizes to registered form | valid |
      | correctly ToASCII-normalized IDN host matches registered A-label     | valid     |
      | canonical form present in registry but for a different property      | invalid   |
      | http:// caller against https:// registered entry                    | invalid   |
      | scheme other than https://                                          | invalid   |
      | malformed authority / non-ToASCII host / IPv6 zone id                | invalid   |
      | reserved id slot populated                                          | invalid   |
      | agent_url absent                                                    | invalid   |
