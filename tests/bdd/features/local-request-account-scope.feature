# Hand-authored feature, not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: update_media_buy, get_media_buy_delivery and get_media_buys reach only the buys of the account
# the request names. The buyer is one principal with two accounts, and the buy is on the other one.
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
# A buy with no stored account is on none a request could name: the seller's broken record, which
# the buyer cannot repair. A request that names an account does not reach it, so it is absent, or
# not found when the request names it, exactly as a buy on another account is. A read that names
# no account reaches it ("returns data across all accessible accounts"). Named by id, it is refused
# CONFIGURATION_ERROR, terminal, naming the buy: enums/error-code.json "The deployment cannot
# produce a success artifact, so sellers MUST flip transport-level failure markers". Not named, it
# is left out and errors[] names it with the seller's terminal advisory for stored state it cannot
# serve (X_PREBID_PERSISTED_VALUE_UNRENDERABLE), and the read serves the buys it does reach:
# get_media_buy_delivery.mdx :19 "Sales agents MUST NOT refuse delivery reporting — or narrow its
# coverage". get_media_buys and get_media_buy_delivery answer the same row the same way, as
# get_media_buys answers every row it cannot render (BR-UC-019 @T-UC-019-listing-omits-unrenderable-row).
#
# Ungraded by the storyboards.
#
# Transports: a2a, mcp, rest and e2e_rest.
#
# @source repo=adcp ref=v3.2.7 path=docs/building/by-layer/L1/security.mdx
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/update_media_buy.mdx
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buy-delivery-request.json pointer=/properties/account
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buys-request.json pointer=/properties/account
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_media_buy_delivery.mdx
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

  # The update names an account (update_media_buy.mdx :231, required), so a buy with no stored account
  # is not on it. The refusal leaves the buy as it was: once it is back on its account, it reads back
  # unchanged (no read reaches it before that, since every read either names an account or refuses it).
  @T-ACCOUNT-SCOPE-update-no-stored-account @request_account_scope
  Scenario: An update of a buy with no stored account is refused as not found, and the buy keeps its budget
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created has no stored account
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response contains error code MEDIA_BUY_NOT_FOUND
    And the error recovery should be "correctable"
    Given the media buy it just created is back on the buyer's first account
    Then get_media_buys reports the media buy it just created at the budget and revision it was created with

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

  @T-ACCOUNT-SCOPE-delivery-no-stored-account @request_account_scope
  Scenario: A delivery read naming a buy with no stored account, and no account, is refused, naming the buy
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created has no stored account
    When the Buyer Agent requests delivery for the media buy it just created on no account it names
    Then the response contains error code CONFIGURATION_ERROR
    And the error recovery should be "terminal"
    And the refusal names the media buy it just created

  @T-ACCOUNT-SCOPE-delivery-no-stored-account-on-an-account @request_account_scope
  Scenario: A delivery read naming a buy with no stored account, on an account, reports the buy as not found
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created has no stored account
    When the Buyer Agent requests delivery for the media buy it just created on the buyer's first account
    Then the response should succeed
    And the delivery report covers no media buy
    And the response's errors are exactly MEDIA_BUY_NOT_FOUND for the media buy it just created

  @T-ACCOUNT-SCOPE-delivery-listing-beside-no-stored-account @request_account_scope
  Scenario: A delivery read naming an account and no buy reports that account's buys beside a buy with no stored account
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the buyer also holds a media buy with no stored account
    When the Buyer Agent requests delivery for every media buy on the buyer's first account
    Then the response should succeed
    And the delivery report covers the media buy it just created
    And the response carries no errors

  @T-ACCOUNT-SCOPE-delivery-all-accounts-beside-no-stored-account @request_account_scope
  Scenario: A delivery read naming no account and no buy reports the buys it reaches, and names the buy with no stored account
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the buyer also holds a media buy with no stored account
    When the Buyer Agent requests delivery for every media buy on no account it names
    Then the response should succeed
    And the delivery report covers the media buy it just created
    And the response's errors are exactly X_PREBID_PERSISTED_VALUE_UNRENDERABLE for the media buy with no stored account

  @T-ACCOUNT-SCOPE-list-no-stored-account @request_account_scope
  Scenario: get_media_buys naming a buy with no stored account, and no account, is refused, naming the buy
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created has no stored account
    When the Buyer Agent requests the media buy it just created from get_media_buys on no account it names
    Then the response contains error code CONFIGURATION_ERROR
    And the error recovery should be "terminal"
    And the refusal names the media buy it just created

  @T-ACCOUNT-SCOPE-list-no-stored-account-on-an-account @request_account_scope
  Scenario: get_media_buys naming a buy with no stored account, on an account, lists no media buy
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created has no stored account
    When the Buyer Agent requests the media buy it just created from get_media_buys on the buyer's first account
    Then the response should succeed
    And get_media_buys lists no media buy
    And the response carries no errors

  @T-ACCOUNT-SCOPE-list-beside-no-stored-account @request_account_scope
  Scenario: get_media_buys naming an account and no buy lists that account's buys beside a buy with no stored account
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the buyer also holds a media buy with no stored account
    When the Buyer Agent lists every media buy from get_media_buys on the buyer's first account
    Then the response should succeed
    And get_media_buys lists the media buy it just created, and no other
    And the response carries no errors

  @T-ACCOUNT-SCOPE-list-all-accounts-beside-no-stored-account @request_account_scope
  Scenario: get_media_buys naming no account and no buy lists the buys it reaches, and names the buy with no stored account
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the buyer also holds a media buy with no stored account
    When the Buyer Agent lists every media buy from get_media_buys on no account it names
    Then the response should succeed
    And get_media_buys lists the media buy it just created, and no other
    And the response's errors are exactly X_PREBID_PERSISTED_VALUE_UNRENDERABLE for the media buy with no stored account
