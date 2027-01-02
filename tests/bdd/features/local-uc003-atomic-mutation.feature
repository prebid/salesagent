# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# Upstream gap: no BR-UC-003 scenario sends more than one change in a request — two package
# budgets, or a package budget beside the campaign's paused — and reads the outcome back, and
# none refuses a request after part of it has reached the ad server. The pin's
# total_budget_redistribution storyboard reads two package budgets back through
# get_media_buys, but it drives a media-buy-level total_budget, which this seller does not
# implement. These scenarios grade the transaction boundary itself: a request that changes
# several things is stored as a whole, and a request refused part-way stores none of it.
#
# The ad server is told about each change one call at a time (one per package change, then
# the campaign pause), so the refusal scenario fails the second call. Any write the ad server
# made for the first call may stand there; what the seller records and serves back must not.
#
# Reconcile upstream in adcp-req (multi-change and refused-midway rows on the BR-UC-003
# transaction boundary), then retire this file. prebid/salesagent#2647.
#
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/update_media_buy.mdx section="Compatibility transaction boundary"
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/update_media_buy.mdx line=274
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/revision
Feature: UC-003 update_media_buy — one request is one atomic mutation (local)

  # BR-UC-003's Background, unchanged: its last Given maps the label "mb_existing" to the
  # seeded buy.
  Background:
    Given a Seller Agent is operational and accepting requests
    And a tenant exists with completed setup checklist
    And the Buyer is authenticated
    And the Buyer owns an existing media buy with media_buy_id "mb_existing"
    And the media buy is in "active" status

  # update_media_buy.mdx @ v3.2.7 line 25: "One `update_media_buy` request is one atomic
  # mutation." Line 274: "Every mutating update increments `revision` and returns the new
  # value in the success response." The pin does not say by how much one request moves it.
  @T-UC-003-local-atomic-two-package-budgets @post-s1 @post-s2
  Scenario: one update that changes two packages' budgets stores both, and get_media_buys serves them
    Given the tenant is configured for auto-approval
    And the media buy "mb_existing" is in "active" status with packages "pkg_001" and "pkg_002"
    And package "pkg_001" holds a budget of 5000 and is not paused
    And package "pkg_002" holds a budget of 5000 and is not paused
    And the media buy "mb_existing" is at revision 7
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    And the request updates these packages, in order:
    | package_id | field  | value |
    | pkg_001    | budget | 6000  |
    | pkg_002    | budget | 7000  |
    When the Buyer Agent sends the update_media_buy request
    Then the response status should be "completed"
    And the response should include "revision" with an integer value of at least 8
    And the response's affected_packages are exactly "pkg_001, pkg_002"
    And the ad server received "update_package_budget" for packages "pkg_001, pkg_002"
    And the ad server was handed package "pkg_001" at budget 6000
    And the ad server was handed package "pkg_002" at budget 7000
    And every update the ad server was handed carried the buy's stored packages
    When the Buyer Agent reads media buy "mb_existing" back with get_media_buys
    Then get_media_buys reports package "pkg_001" with budget 6000
    And get_media_buys reports package "pkg_002" with budget 7000
    And get_media_buys reports media buy "mb_existing" at a revision greater than 7

  # The same boundary across the two levels a payload can carry: package budget and campaign
  # pause ("budget, targeting, catalog, pause, and billing changes in the same payload",
  # update_media_buy.mdx @ v3.2.7). The campaign pause is applied last.
  @T-UC-003-local-atomic-budget-and-campaign-pause @post-s1 @post-s2
  Scenario: one update that changes a package budget and the campaign's paused stores the budget, and get_media_buys serves it
    Given the tenant is configured for auto-approval
    And package "pkg_001" holds a budget of 5000 and is not paused
    And the media buy "mb_existing" is at revision 7
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    | paused       | true        |
    And the request includes 1 package update with:
    | field      | value   |
    | package_id | pkg_001 |
    | budget     | 6000    |
    When the Buyer Agent sends the update_media_buy request
    Then the response status should be "completed"
    And the response should include "revision" with an integer value of at least 8
    When the Buyer Agent reads media buy "mb_existing" back with get_media_buys
    Then get_media_buys reports package "pkg_001" with budget 6000
    And get_media_buys reports media buy "mb_existing" at a revision greater than 7

  # The same boundary across a package's library creatives and another package's inline
  # creatives (update_media_buy.mdx @ v3.2.7 line 29: "No package, assignment, library
  # creative, or MediaBuy field from the rejected update may change", the same unit read
  # the other way). Every package's creatives are applied before any budget, in request
  # order, so pkg_001's assignment replacement is written before pkg_002's inline creatives
  # are synced. That sync reads the seller's format catalogue, and a catalogue read on a
  # session of its own ended the update's transaction, rolling back pkg_001's replacement
  # while the rest of the request was stored (#2647). The budget is what moves the
  # revision: an assignment write alone does not.
  @T-UC-003-local-atomic-assignments-and-inline-creatives @post-s1 @post-s2
  Scenario: one update that replaces a package's library creatives and uploads another package's inline creatives stores both
    Given the tenant is configured for auto-approval
    And the media buy "mb_existing" is in "active" status with packages "pkg_001" and "pkg_002"
    And package "pkg_001" holds a budget of 5000 and is not paused
    And package "pkg_002" holds a budget of 5000 and is not paused
    And an earlier update assigned library creative "cr_library_before" to package "pkg_001"
    And the Buyer's library holds the approved display creative "cr_library_after"
    And the media buy "mb_existing" is at revision 7
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    And the request updates these packages, in order:
    | package_id | field                | value            |
    | pkg_001    | creative_assignments | cr_library_after |
    | pkg_001    | budget               | 6000             |
    | pkg_002    | creatives            | inline-cr-002    |
    When the Buyer Agent sends the update_media_buy request
    Then the response status should be "completed"
    When the Buyer Agent reads media buy "mb_existing" back with get_media_buys
    Then the package "pkg_001" should report creative approvals for exactly ["cr_library_after"]
    And the package "pkg_002" should report creative approvals for exactly ["inline-cr-002"]
    And get_media_buys reports package "pkg_001" with budget 6000
    And get_media_buys reports media buy "mb_existing" at a revision greater than 7

  # update_media_buy.mdx @ v3.2.7, Compatibility transaction boundary: "The seller validates
  # the complete post-update state before applying any field. [...] No package, assignment,
  # library creative, or MediaBuy field from the rejected update may change." pkg_001's pause
  # reaches the ad server first; pkg_002's budget is refused there. The refusal is the ad
  # server's transient failure, SERVICE_UNAVAILABLE (enums/error-code.json), and the seller
  # stores nothing of the request: the pause, the budget and the revision all read back as
  # they were.
  @T-UC-003-local-atomic-refused-midway @post-f1 @post-f2 @post-f3
  Scenario: an update the ad server refuses after its first change stores none of the request
    Given the tenant is configured for auto-approval
    And the media buy "mb_existing" is in "active" status with packages "pkg_001" and "pkg_002"
    And package "pkg_001" holds a budget of 5000 and is not paused
    And package "pkg_002" holds a budget of 5000 and is not paused
    And the media buy "mb_existing" is at revision 7
    And the ad server refuses the "update_package_budget" update
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    And the request updates these packages, in order:
    | package_id | field  | value |
    | pkg_001    | paused | true  |
    | pkg_002    | budget | 7000  |
    When the Buyer Agent sends the update_media_buy request
    Then the operation should fail with error code "SERVICE_UNAVAILABLE"
    And the ad server received the updates "pause_package, update_package_budget"
    And the ad server was handed package "pkg_002" at budget 7000
    And every update the ad server was handed carried the buy's stored packages
    And list_tasks reports the Buyer Agent's one update_media_buy task as "failed"
    When the Buyer Agent reads media buy "mb_existing" back with get_media_buys
    Then get_media_buys reports package "pkg_001" with paused false
    And get_media_buys reports package "pkg_002" with budget 5000
    And the media buy "mb_existing" revision should be 7

  # A campaign-level paused change is the one call the ad server is told about when nothing
  # else changes: paused true pauses the whole buy, paused false resumes it
  # (media-buy/update-media-buy-request.json `paused`: "Pause/resume the entire media buy
  # (true = paused, false = active)", v3.2.7). The ad server's own record of the call is read
  # back, so a seller that answers completed without telling the ad server fails here. The
  # update's task is completed too, never left working (#1041): list-tasks-response.json
  # carries each task's status (enums/task-status.json).
  @T-UC-003-local-campaign-paused-reaches-ad-server @post-s1
  Scenario Outline: a campaign-level paused change reaches the ad server - <change>
    Given the tenant is configured for auto-approval
    And the media buy "mb_existing" exists with status "<status>"
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    | paused       | <paused>    |
    When the Buyer Agent sends the update_media_buy request
    Then the response status should be "completed"
    And the ad server received the updates "<action>"
    And every update the ad server was handed carried the buy's stored packages
    And list_tasks reports the Buyer Agent's one update_media_buy task as "completed"

    Examples:
      | change | status | paused | action           |
      | pause  | active | true   | pause_media_buy  |
      | resume | paused | false  | resume_media_buy |

  # The ad server failing the campaign pause is its transient failure, SERVICE_UNAVAILABLE
  # (enums/error-code.json, v3.2.7), and the buy stays as it was.
  @T-UC-003-local-campaign-pause-refused @post-f1
  Scenario: a campaign pause the ad server refuses is answered SERVICE_UNAVAILABLE
    Given the tenant is configured for auto-approval
    And the media buy "mb_existing" exists with status "active"
    And the ad server refuses the "pause_media_buy" update
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    | paused       | true        |
    When the Buyer Agent sends the update_media_buy request
    Then the response contains error code SERVICE_UNAVAILABLE
    When the Buyer Agent reads media buy "mb_existing" back with get_media_buys
    Then get_media_buys reports media buy "mb_existing" with status "active"

  # update_media_buy.mdx (v3.2.7) refuses updates to a buy in a terminal state (`completed`,
  # `rejected`, `canceled`) with INVALID_STATE. The refusal comes before any change reaches the
  # ad server, so a package change or a campaign pause of a terminal buy hands it nothing.
  @T-UC-003-local-terminal-package-update-reaches-no-ad-server @post-f1
  Scenario Outline: a package budget update of a <status> buy is refused before the ad server
    Given the tenant is configured for auto-approval
    And the media buy is in "<status>" status
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    And the request includes 1 package update with:
    | field      | value   |
    | package_id | pkg_001 |
    | budget     | 6000    |
    And the package "pkg_001" exists in the media buy
    When the Buyer Agent sends the update_media_buy request
    Then the operation should fail with error code "INVALID_STATE"
    And the ad server received no update call

    Examples:
      | status    |
      | rejected  |
      | canceled  |
      | completed |

  @T-UC-003-local-terminal-pause-reaches-no-ad-server @post-f1
  Scenario Outline: a campaign pause of a <status> buy is refused before the ad server
    Given the tenant is configured for auto-approval
    And the media buy is in "<status>" status
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    | paused       | true        |
    When the Buyer Agent sends the update_media_buy request
    Then the operation should fail with error code "INVALID_STATE"
    And the ad server received no update call

    Examples:
      | status    |
      | rejected  |
      | canceled  |
      | completed |
