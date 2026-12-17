# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# Upstream gap: every BR-UC-003 scenario about a paused buy seeds it with the stored status
# "paused" (@T-UC-003-partition-media-buy-status). A buyer pauses a buy with
# update_media_buy `paused: true`, and this seller stores that as `is_paused` on a buy whose
# stored status stays "active"; get_media_buys then reports it "paused" (lifecycle.mdx). No
# scenario sends update_media_buy to a buy paused that way, so nothing grades whether update
# reads the buy as get_media_buys reports it. These scenarios do, with the shape and Given of
# @T-UC-003-partition-media-buy-status and a buy stored "active" and paused at buy level.
#
# Reconcile upstream in adcp-req (rows on the BR-UC-003 status partition for a buy paused at
# buy level), then retire this file. prebid/salesagent#2808.
#
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_media_buys.mdx line=17
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/update_media_buy.mdx section="Action vocabulary and field mapping"
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/specification.mdx line=762
Feature: UC-003 update_media_buy — a buy paused at buy level (local)

  # BR-UC-003's Background, unchanged: its last Given maps the label "mb_existing" to the
  # seeded buy, which is stored "active".
  Background:
    Given a Seller Agent is operational and accepting requests
    And a tenant exists with completed setup checklist
    And the Buyer is authenticated
    And the Buyer owns an existing media buy with media_buy_id "mb_existing"
    And the media buy is in "active" status

  # update_media_buy.mdx @ v3.2.7, the action table: `paused: false` is `resume`, which a
  # paused buy advertises (specification.mdx @ v3.2.7 line 762).
  @T-UC-003-local-paused-buy-resume
  Scenario: A resume of a buy paused at buy level is accepted and stored
    Given the tenant is configured for auto-approval
    And the media buy is paused at buy level
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    | paused       | false       |
    When the Buyer Agent sends the update_media_buy request
    Then the result should be accepted
    And the wire media_buy_status should be "active"
    And the stored media buy "mb_existing" is not paused at buy level

  # specification.mdx @ v3.2.7 line 762 lists `update_packages` for `paused`; a package
  # member other than its budget maps to it (update_media_buy.mdx @ v3.2.7, the action
  # table). The buy stays paused: the request does not carry `paused`.
  @T-UC-003-local-paused-buy-package-update
  Scenario: A package update of a buy paused at buy level is accepted and stored
    Given the tenant is configured for auto-approval
    And the media buy is paused at buy level
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    And the request includes 1 package update with:
    | field             | value                     |
    | package_id        | pkg_001                   |
    | budget            | 7500                      |
    | targeting_overlay | {"geo_countries": ["US"]} |
    And the package "pkg_001" exists in the media buy
    When the Buyer Agent sends the update_media_buy request
    Then the result should be success with persisted records
    And the wire media_buy_status should be "paused"
    And the stored media buy "mb_existing" is paused at buy level

  # `paused: true` is `pause`, which a paused buy does not advertise (specification.mdx
  # @ v3.2.7 line 762). update_media_buy.mdx @ v3.2.7 line 61 names ACTION_NOT_ALLOWED for an
  # action outside the buy's available_actions[], carrying `currently_available_actions` from
  # available_actions[], which this seller does not emit yet. It refuses with INVALID_STATE,
  # the code it gives every action its status does not allow (prebid/salesagent#2636's
  # reasoning); the refusal changes nothing.
  @T-UC-003-local-paused-buy-second-pause
  Scenario: A second pause of a buy paused at buy level is refused INVALID_STATE
    Given the tenant is configured for auto-approval
    And the media buy is paused at buy level
    And a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    | paused       | true        |
    When the Buyer Agent sends the update_media_buy request
    Then the buyer is refused INVALID_STATE naming the request member "media_buy_id"
    And the stored media buy "mb_existing" is paused at buy level

  # get_media_buys.mdx @ v3.2.7 line 17: "Any media buy returned by `get_media_buys` MUST be
  # reachable by every task in its `valid_actions`." The first Then pins the set get_media_buys
  # advertises for the buy, so an action added to it without a row here fails; each row then
  # sends update_media_buy the request field the action table maps that action to.
  #
  # The cancel row is NOT accepted. This seller advertises `cancel` and refuses every cancel
  # with NOT_CANCELLABLE until prebid/salesagent#1261 implements cancellation, on every status
  # (@T-UC-003-cancel-refused). update_media_buy.mdx @ v3.2.7 lets a seller reject
  # `canceled: true` with NOT_CANCELLABLE; line 17 of get_media_buys.mdx asks it to omit an
  # action it does not perform. The row records today's answer so the conflict stays visible;
  # #1261 turns it to "accepted".
  @T-UC-003-local-paused-buy-advertised-actions
  Scenario Outline: An action get_media_buys advertises for a buy paused at buy level reaches update_media_buy - <action>
    Given the tenant is configured for auto-approval
    And the media buy is paused at buy level
    And the package "pkg_001" exists in the media buy
    When the Buyer Agent reads media buy "mb_existing" back with get_media_buys
    Then the media buy "mb_existing" valid_actions set should equal [resume, cancel, update_budget, update_dates, update_packages]
    Given a valid update_media_buy request with:
    | field        | value       |
    | media_buy_id | mb_existing |
    | <member>     | <value>     |
    When the Buyer Agent sends the update_media_buy request
    Then the result should be <outcome>

    Examples:
      | action          | member   | value                                                                     | outcome                                   |
      | resume          | paused   | false                                                                     | accepted                                  |
      | update_budget   | packages | [{"package_id": "pkg_001", "budget": 7500}]                               | accepted                                  |
      | update_dates    | end_time | {60 days from now}                                                        | accepted                                  |
      | update_packages | packages | [{"package_id": "pkg_001", "targeting_overlay": {"geo_countries": ["US"]}}] | accepted                                  |
      | cancel          | canceled | true                                                                      | error "NOT_CANCELLABLE" with suggestion   |
