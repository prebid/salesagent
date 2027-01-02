# Hand-authored feature, not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: a creative belongs to the account whose request synced it (#2924). The buyer
# is one principal with two accounts. A sync, a listing and an assignment each reach only the
# creatives of the account the request names, and a listing that names no account reaches the
# accounts the buyer holds a grant for.
#
# AdCP 3.2.7 docs/building/by-layer/L1/security.mdx :280: "Every piece of state — media buys,
# creatives, idempotency cache entries, session IDs, governance tokens — is scoped to the account
# that owns it. Cross-account reads MUST return a generic "not found" rather than leak existence."
# :284 "Bind on create — permanently associate each object (media buy, creative, session, etc.)
# with the account used on the request that created it." :285 "Verify on access — on every
# subsequent read or modification, verify the authenticated agent has access to the object's
# bound account."
#
# docs/creative/task-reference/sync_creatives.mdx :135: accepted creatives "MUST be immediately
# visible to subsequent list_creatives calls from the same account and authorized caller".
# sync-creatives-request.json /properties/account: "Account that owns these creatives."
# core/creative-filters.json /properties/accounts: "Filter creatives by owning accounts."
# The error-code enum: CREATIVE_NOT_FOUND, "Sellers MUST return this code uniformly for any
# creative_id not owned by the calling account."
#
# list-creatives-response.json creatives[].account: "Account that owns this creative".
# filters.accounts narrows the listing to the accounts it names, within the ones the request
# reaches: an account the buyer holds no grant for is not reached, so naming it matches nothing.
#
# The seller's own review reaches one creative too: the background AI review a sync queues,
# and the operator's approval in the Admin UI, each act on the creative of the account the sync
# named, never on another account's creative with the same id.
#
# A listing that names no account reads every account the buyer holds a grant for, the rule
# get_media_buys follows (get-media-buys-request.json, account: "When omitted, returns data
# across all accessible accounts"); local-request-account-scope.feature grades it for buys.
#
# Ungraded by the storyboards.
#
# Transports: a2a, mcp, rest and e2e_rest.
#
# @source repo=adcp ref=v3.2.7 path=docs/building/by-layer/L1/security.mdx
# @source repo=adcp ref=v3.2.7 path=docs/creative/task-reference/sync_creatives.mdx
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/creative/sync-creatives-request.json pointer=/properties/account
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/enums/error-code.json
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/creative-filters.json pointer=/properties/accounts
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/creative/list-creatives-response.json
Feature: A creative belongs to the account that synced it (local)

  # The sandbox row is the issue's third case: a sandbox request changes the sandbox account's
  # creative, and the production creative keeps its content.
  @T-UC-006-local-creative-account-sync @creative_account_scope
  Scenario Outline: A sync on another account of the buyer's leaves the first account's creative unchanged - <account>
    Given the buyer synced creative "cr-shared" named "First account banner" on its first account
    And the buyer holds <account>
    When the Buyer Agent syncs creative "cr-shared" named "Second account banner" on that account
    Then the response should succeed
    And the sync reports creative "cr-shared" as created
    And list_creatives on the buyer's first account reports creative "cr-shared" named "First account banner"
    And list_creatives on that account reports creative "cr-shared" named "Second account banner"

    Examples:
      | account           |
      | another account   |
      | a sandbox account |

  @T-UC-006-local-creative-account-list @creative_account_scope
  Scenario Outline: list_creatives reads the creatives of the account it names - <read>
    Given the buyer synced creative "cr-first" named "First account banner" on its first account
    And the buyer holds another account
    When the Buyer Agent lists its creatives on <read>
    Then the response should succeed
    And the listing <outcome> creative "cr-first"

    Examples:
      | read                | outcome          |
      | its first account   | includes         |
      | that account        | does not include |
      | no account it names | includes         |

  @T-UC-006-local-creative-account-list-grant-revoked @creative_account_scope
  Scenario: list_creatives naming no account does not read an account the buyer lost its grant to
    Given the buyer synced creative "cr-first" named "First account banner" on its first account
    And the buyer holds another account
    And the buyer no longer holds a grant to its first account
    When the Buyer Agent lists its creatives on no account it names
    Then the response should succeed
    And the listing does not include creative "cr-first"

  @T-UC-006-local-creative-account-filter @creative_account_scope
  Scenario Outline: filters.accounts lists the creatives of the accounts it names - <filter>
    Given the buyer synced creative "cr-first" named "First account banner" on its first account
    And the buyer holds another account
    And the seller holds an account the buyer holds no grant to
    When the Buyer Agent lists its creatives filtered to <filter>
    Then the response should succeed
    And the listing <outcome> creative "cr-first"

    Examples:
      | filter                          | outcome          |
      | its first account               | includes         |
      | that account                    | does not include |
      | the account it holds no grant to | does not include |

  @T-UC-006-local-creative-account-echo @creative_account_scope
  Scenario: Every listed creative carries the account it was synced on
    Given the buyer synced creative "cr-first" named "First account banner" on its first account
    And the buyer holds another account
    And the buyer synced creative "cr-second" named "Second account banner" on that account
    When the Buyer Agent lists its creatives on no account it names
    Then the response should succeed
    And the listing reports every creative with the account it was synced on

  # The review a sync queues (_processing._defer_ai_review) is handed the creative's whole key.
  @T-UC-006-local-creative-account-ai-review @creative_account_scope
  Scenario: The AI review a sync on another account queues leaves the first account's creative unreviewed
    Given the buyer synced creative "cr-shared" named "First account banner" on its first account
    And the buyer holds another account
    And the tenant has approval_mode "ai-powered"
    And the seller's AI reviewer runs the reviews a sync submits
    When the Buyer Agent syncs creative "cr-shared" named "Second account banner" on that account
    Then the response should succeed
    And the seller's AI reviewer reviewed creative "cr-shared" on that account, and left the one on the buyer's first account unreviewed

  # The operator's approval route names the creative by its whole key: principal, account, id.
  @T-UC-006-local-creative-account-operator-approval @creative_account_scope
  Scenario: The seller's approval of one account's creative leaves another account's creative with the same id in review
    Given the tenant has approval_mode "require-human"
    And the buyer synced creative "cr-shared" named "First account banner" on its first account
    And the buyer holds another account
    And the buyer synced creative "cr-shared" named "Second account banner" on that account
    When the seller approves creative "cr-shared" on that account
    Then list_creatives on that account reports creative "cr-shared" in status "approved"
    And list_creatives on the buyer's first account reports creative "cr-shared" in status "pending_review"

  # The review's completion webhook finds the review step through the creative's workflow mapping,
  # which names the creative by its id and its account. The first account's sync comes last, so its
  # step is the newest one for the id: a mapping read by the id alone would report it.
  @T-UC-006-local-creative-account-review-webhook @creative_account_scope
  Scenario: The review webhook for one account's creative reports that account's review step
    Given the tenant has approval_mode "require-human"
    And the buyer's syncs ask to be notified at "https://buyer.example.com/hooks/creative-review"
    And the buyer holds another account
    And the buyer synced creative "cr-shared" named "Second account banner" on that account, which the seller is reviewing
    And the buyer synced creative "cr-shared" named "First account banner" on its first account, which the seller is reviewing
    When the seller approves creative "cr-shared" on that account
    Then the review webhook reports the review step of creative "cr-shared" on that account

  # sync_creatives is strict-only, so the refused assignment takes the request's creative with it.
  @T-UC-006-local-creative-account-assign-other @creative_account_scope
  Scenario: An assignment of the first account's creative to a buy on another account is refused, and nothing is written
    Given the buyer synced creative "cr-first" named "First account banner" on its first account
    And the buyer holds another account
    And the buyer holds a media buy with a package on that account
    When the Buyer Agent syncs creative "cr-second" on that account, assigning creative "cr-first" to its package
    Then the response contains error code CREATIVE_NOT_FOUND
    And the error recovery should be "correctable"
    And list_creatives on the buyer's first account reports creative "cr-first" assigned to no package
    And list_creatives on that account lists no creative "cr-second"

  # The control for the refusal above: the same assignment, of a creative on the buy's own account.
  @T-UC-006-local-creative-account-assign-own @creative_account_scope
  Scenario: An assignment of a creative to a buy on its own account is applied
    Given the buyer holds another account
    And the buyer holds a media buy with a package on that account
    When the Buyer Agent syncs creative "cr-second" on that account, assigning creative "cr-second" to its package
    Then the response should succeed
    And list_creatives on that account reports creative "cr-second" assigned to its package
