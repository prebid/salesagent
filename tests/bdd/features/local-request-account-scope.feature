# Hand-authored feature, not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: update_media_buy and get_media_buy_delivery reach only the buys of the account
# the request names, and a get_media_buy_delivery or get_media_buys read that names no account
# reaches only the accounts the buyer holds a grant for. The buyer is one principal with two
# accounts, and the buy is on the other one.
# sync_creatives' half is in local-uc006-gam-assignment-trafficking.feature
# (@T-UC-006-local-gam-assignment-outside-the-requests-account).
#
# AdCP 3.2.7 docs/building/by-layer/L1/security.mdx :280: "Every piece of state — media buys,
# creatives, idempotency cache entries, session IDs, governance tokens — is scoped to the account
# that owns it. Cross-account reads MUST return a generic "not found" rather than leak existence",
# and "the `account` on the request is what billing relationship the call is acting on. Isolation
# requires both checks." :286 "the body MUST NOT distinguish "unauthorized" from "not found"".
#
# update_media_buy.mdx :231 defines the request's `account`, required, as the "Account that owns
# this media buy", and :847 gives a buy it cannot find MEDIA_BUY_NOT_FOUND. get_media_buy_delivery
# takes an optional `account`, "Filter delivery data to a specific account. When omitted, returns
# data across all accessible accounts." A buy on another account than the one given is not found,
# in errors[] beside the buys that are.
#
# The seller also picks its ad server by the request's account, so an update naming a production
# account for a buy on a sandbox one would reach the live ad server, which
# docs/media-buy/advanced-topics/sandbox.mdx :232 forbids.
#
# Ungraded by the storyboards.
#
# Transports: a2a, mcp, rest and e2e_rest.
#
# @source repo=adcp ref=v3.2.7 path=docs/building/by-layer/L1/security.mdx
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/update_media_buy.mdx
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buy-delivery-request.json pointer=/properties/account
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/enums/error-code.json
Feature: A request reaches only the media buys of the account it names (local)

  Background:
    Given a valid create_media_buy request with packages
    And the account exists and is active

  @T-ACCOUNT-SCOPE-update @request_account_scope
  Scenario Outline: An update of a buy outside the account it names is refused, and the buy keeps its budget - <buy>
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given <the buy's account>
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response contains error code <code>
    And the error recovery should be "<recovery>"
    And get_media_buys reports the media buy it just created at the budget and revision it was created with

    Examples:
      | buy               | the buy's account                                                              | code                | recovery    |
      | another account   | the media buy it just created is on another account of the buyer's             | MEDIA_BUY_NOT_FOUND | correctable |
      | a sandbox account | the media buy it just created is on another account of the buyer's, a sandbox  | MEDIA_BUY_NOT_FOUND | correctable |

  # The control for the rows above: the same buy, updated on the account it is on.
  @T-ACCOUNT-SCOPE-update-own-account @request_account_scope
  Scenario: An update naming the account its buy is on is applied
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created is on another account of the buyer's
    And the request names the account of the media buy it just created
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response should succeed
    And get_media_buys reports the media buy it just created with its first package at budget 1500

  @T-ACCOUNT-SCOPE-delivery-other-account @request_account_scope
  Scenario: A delivery read naming another account reports the buy as not found
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created is on another account of the buyer's
    When the Buyer Agent requests delivery for the media buy it just created on the buyer's first account
    Then the response should succeed
    And the delivery report covers no media buy
    And the response's errors are exactly MEDIA_BUY_NOT_FOUND for the media buy it just created

  @T-ACCOUNT-SCOPE-delivery-listing @request_account_scope
  Scenario: A delivery read naming an account and no buy reports only that account's buys
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created is on another account of the buyer's
    When the Buyer Agent requests delivery for every media buy on the buyer's first account
    Then the response should succeed
    And the delivery report covers no media buy

  # The control for the listing above: the same listing, on the account the buy is on, reports it.
  @T-ACCOUNT-SCOPE-delivery-listing-own-account @request_account_scope
  Scenario: A delivery read naming the buy's own account and no buy reports the buy
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created is on another account of the buyer's
    When the Buyer Agent requests delivery for every media buy on the buy's account
    Then the response should succeed
    And the delivery report covers the media buy it just created

  @T-ACCOUNT-SCOPE-delivery-reached @request_account_scope
  Scenario Outline: A delivery read naming the buy's own account, or none, reports the buy - <account>
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created is on another account of the buyer's
    When the Buyer Agent requests delivery for the media buy it just created on <account>
    Then the response should succeed
    And the delivery report covers the media buy it just created

    Examples:
      | account              |
      | the buy's account    |
      | no account it names  |

  # A request that names no account reaches the buys on every account the buyer can access:
  # get-media-buys-request.json and get-media-buy-delivery-request.json (3.2.7), `account`: "When
  # omitted, returns data across all accessible accounts". Access is the buyer's grant to the
  # account, which a request naming the account is checked against too, so a buy on an account
  # the buyer no longer holds a grant for is not reached, as if it did not exist. The
  # "no account it names" row above, and the get_media_buys control below, are the same reads
  # with the grant in place.
  # @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buys-request.json pointer=/properties/account
  @T-ACCOUNT-SCOPE-delivery-grant-revoked @request_account_scope
  Scenario: A delivery read naming no account does not reach a buy on an account the buyer lost its grant to
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created is on another account of the buyer's
    And the buyer no longer holds a grant to the account of the media buy it just created
    When the Buyer Agent requests delivery for the media buy it just created on no account it names
    Then the response should succeed
    And the delivery report covers no media buy
    And the response's errors are exactly MEDIA_BUY_NOT_FOUND for the media buy it just created

  @T-ACCOUNT-SCOPE-list-no-account @request_account_scope
  Scenario: A get_media_buys read naming no account reports a buy on another account the buyer holds a grant to
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created is on another account of the buyer's
    When the Buyer Agent reads the media buy it just created with get_media_buys, naming no account
    Then the response should succeed
    And get_media_buys reports the media buy it just created

  @T-ACCOUNT-SCOPE-list-grant-revoked @request_account_scope
  Scenario: A get_media_buys read naming no account does not reach a buy on an account the buyer lost its grant to
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created is on another account of the buyer's
    And the buyer no longer holds a grant to the account of the media buy it just created
    When the Buyer Agent reads the media buy it just created with get_media_buys, naming no account
    Then the response should succeed
    And get_media_buys reports no media buy
