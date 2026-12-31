# Generated from adcp-req @ 5967bbda117667537ac193ba00aced716e4e0b7c on 2026-08-18T19:09:26Z (merge mode)

Feature: BR-UC-019 Query Media Buys
  As a Buyer (Human or AI Agent)
  I want to query the current state of my media buys
  So that I can monitor campaign status, check creative approvals, and assess delivery pacing

  # Postconditions verified:
  #   POST-S1: Buyer knows the current status of each matching media buy (v3.1 MediaBuyStatus: pending_creatives, pending_start, active, paused, completed, rejected, canceled)
  #   POST-S2: Buyer knows the package-level details for each media buy (budget, bid_price, product, flight dates, paused state)
  #   POST-S3: Buyer knows the creative approval state for each package (pending_review, approved, rejected with reason)
  #   POST-S4: Buyer knows the near-real-time delivery metrics per package when snapshots were requested and available
  #   POST-S5: Buyer knows why a snapshot is unavailable when requested but not returned
  #   POST-S6: Buyer can correlate results via v3.1 lifecycle handles (revision, valid_actions, history, cancellation, echoed account/invoice_recipient)
  #   POST-F1: Buyer knows the operation failed
  #   POST-F2: Buyer knows what went wrong (error explains the failure)
  #   POST-F3: Buyer knows how to recover (error includes recovery classification)

  Background:
    Given a Seller Agent is operational and accepting requests
    And the Buyer is authenticated
    And the principal "buyer-001" exists in the tenant database







  @T-UC-019-main @main-flow
  Scenario: Query media buys with default filters
    Given the principal "buyer-001" owns media buy "mb-001" with start_date "2026-03-01" and end_date "2026-03-31"
    And today is "2026-03-15"
    When the Buyer Agent sends a get_media_buys request with no filters
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001" with status "active"
    And each media buy should include package-level details with budget, bid_price, product_id, flight dates, and paused state
    And each package should include creative approval state when creatives are assigned
    And each media buy should include buyer_campaign_ref for correlation
    # POST-S1: Status computed from flight dates
    # POST-S2: Package-level details present
    # POST-S3: Creative approval state present
    # POST-S6: buyer_campaign_ref present for correlation

  @T-UC-019-envelope-status @envelope @schema @v3-1
  Scenario: A get_media_buys response carries the spec-required envelope status
    # HAND-EDITED, and the COMMENT form deliberately rather than the @hand-edited tag.
    # This scenario currently has an upstream twin in adcp-req, so the pair classifies
    # NO-OP and is preserved — the marker changes nothing today. It exists for the day
    # the twin is removed upstream: without it the pair becomes `target is None` and
    # compile_bdd.py:1028 classifies LEGACY-DELETE, silently dropping this PR's principal
    # envelope oracle on a regeneration nobody is watching. Measured against the real
    # adcp-req checkout: with the twin stripped, the scenario is DELETED from the merged
    # output, not failed.
    #
    # The tag form would earn the same marker and break the present: local tags are
    # compared by _tags_match_ignoring_id, so an extra @hand-edited desynchronises
    # legacy.tags from target.tags and flips a clean NO-OP into NEEDS-SEMANTIC-MERGE on
    # EVERY regeneration. The tag is right for a scenario with no twin -- see
    # @T-UC-019-listing-omits-unrenderable-row and
    # @T-UC-019-confirmed-at-null-survives-exclude-none, cited by TAG rather than by
    # line because this very comment shifted both of them when it was inserted;
    # it is wrong for this one. Same marker, opposite correct form, decided by whether a
    # twin exists.
    Given the principal "buyer-001" owns media buy "mb-001" with start_date "2026-03-01" and end_date "2026-03-31"
    And today is "2026-03-15"
    When the Buyer Agent sends a get_media_buys request with no filters
    Then the response envelope carries status completed
    And the response is compliant with the get_media_buys spec
    # core/protocol-envelope.json marks `status` REQUIRED on every task response
    # envelope, and get-media-buys-response.json composes that branch via a top-level
    # allOf — so the requirement reaches this response through composition rather
    # than by being spelled out on it. That is exactly how it went missing in a
    # real implementation: the response type declared no status at all and no
    # transport noticed, because nothing graded the composed branch.

  @T-UC-019-main-filter-ids @main-flow @filtering
  Scenario: Query media buys by specific media_buy_ids
    Given the principal "buyer-001" owns media buys "mb-001", "mb-002", and "mb-003"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001", "mb-003"]
    Then the response is compliant with the get_media_buys spec
    And the response should include media buys "mb-001" and "mb-003"
    And the response should not include media buy "mb-002"
    # POST-S1: Status present for each requested buy

  @T-UC-019-main-snapshot @main-flow @snapshot
  Scenario: Query media buys with delivery snapshots requested and available
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And the ad platform adapter supports realtime reporting
    And snapshot data is available for package "pkg-001"
    When the Buyer Agent sends a get_media_buys request with include_snapshot true
    Then the response is compliant with the get_media_buys spec
    And package "pkg-001" should include a snapshot
    And the snapshot should include as_of, staleness_seconds, impressions, and spend
    # POST-S4: Near-real-time delivery metrics present per package

  @T-UC-019-main-no-results @main-flow
  Scenario: Query returns empty results when principal has no matching media buys
    Given an authenticated principal "buyer-001" who owns no media buys
    When the Buyer Agent sends a get_media_buys request with no filters
    Then the response is compliant with the get_media_buys spec
    And the response should include an empty media_buys array
    And no error should be present in the response
    # POST-S1: Empty result is valid (no matching buys)

  @T-UC-019-ext-a @extension @ext-a @error
  Scenario: Authentication required - identity missing from request
    Given the Buyer has no authentication credentials
    When the Buyer Agent sends a get_media_buys request without authentication
    Then the error is compliant with the AdCP error spec
    And the operation should fail with error code "AUTH_MISSING"
    And the error should include a "recovery" field indicating correctable failure
    And the error should include a "suggestion" field
    # POST-F1: Buyer knows the operation failed
    # POST-F2: Error explains authentication is missing
    # POST-F3: Recovery classification indicates how to fix

  # REMOVED: "Principal ID missing - identity resolved but principal_id absent".
  #
  # It asked for an identity that is resolved and carries no principal, answered with an
  # empty media_buys array and an errors[] entry coded "principal_id_missing". Three
  # independent reasons, each checkable:
  #
  # 1. The state is unconstructible. get_media_buys declares ResolvedIdentity
  #    (src/core/tools/media_buy_list.py:147), on which the principal is not optional, so
  #    "resolved but without a principal" is not a state the boundary can hand a tool. The
  #    harness said so directly: the Given failed constructing Principal with
  #    principal_id=None, and the run reported it as MISCLASSIFIED strict-xfail — wiring
  #    dormancy recorded as a production gap.
  # 2. The code is not in the protocol. adcp 3.1.1 enums/error-code.json declares 92 codes,
  #    none containing "PRINCIPAL", and every one is upper snake case; "principal_id_missing"
  #    is neither a member nor the shape of a member. No site under src/ emits it.
  # 3. The shape contradicts the pin. An empty array beside an advisory is a success
  #    document; the two refusals the pin defines for this situation carry recoveries that
  #    forbid reading them that way — AUTH_INVALID is terminal, AUTH_MISSING correctable.
  #
  # The real behaviour it was reaching for is graded, on every transport, by the principal
  # scoping boundary outline below: a presented credential that resolves to no principal is
  # refused hard with AUTH_INVALID, and no credential at all with AUTH_MISSING.
    # POST-F3: Buyer can infer corrective action

  # REMOVED: "Principal not found - principal_id not in registry".
  #
  # It is the same state as the principal scoping boundary row "credentials presented but
  # not resolvable" — a credential that verifies against no principal row — and asked for
  # the opposite answer: a compliant get_media_buys response, an empty media_buys array,
  # and an errors[] entry coded "principal_not_found". Both halves contradict adcp 3.1.1.
  #
  # 1. The code is not in the protocol. enums/error-code.json declares 92 codes, none
  #    containing "PRINCIPAL", and every one is upper snake case. No site under src/
  #    emits "principal_not_found".
  # 2. The shape contradicts the pin's own recovery. The refusal the pin defines for a
  #    presented-and-rejected credential is AUTH_INVALID with recovery "terminal" and the
  #    suggestion "do NOT auto-retry"; an empty array beside an advisory is a success
  #    document, which a buyer may legitimately retry and reconcile against.
  # 3. The Given could only reach that shape by injecting a fabricated identity into the
  #    request kwargs, bypassing the resolver — the simulated-identity path this epic
  #    removed with the IMPL transport.
  #
  # The behaviour it was reaching for is graded, on every transport, by the principal
  # scoping boundary outline below.

  @T-UC-019-ext-d @extension @ext-d @error
  Scenario: Request validation failed - invalid parameter values
    Given the Buyer is authenticated
    When the Buyer Agent sends a get_media_buys request with invalid parameter types
    Then the error is compliant with the AdCP error spec
    And the operation should fail with error code "INVALID_REQUEST"
    And the error message should include field-level validation details
    And the error should include a "recovery" field indicating correctable failure
    And the error should include a "suggestion" field
    # POST-F1: Buyer knows the operation failed
    # POST-F2: Error identifies which fields failed validation
    # POST-F3: Per-field details enable targeted correction

  @T-UC-019-ext-e @extension @ext-e
  Scenario: A request carrying an account is accepted and scoped to it
    Given the Buyer is authenticated
    # The account must RESOLVE, or this scenario cannot grade what it names. The seller
    # resolves the account a request carries before running the tool, so an unseeded id
    # fails with ACCOUNT_NOT_FOUND -- a correct answer to a different question.
    And the Buyer has access to an account
    When the Buyer Agent sends a get_media_buys request with that account_id
    Then the response is compliant with the get_media_buys spec
    And the response should succeed
    # get-media-buys-request.json declares `account` as an optional property, so a
    # buyer sending one is conformant and the seller must accept it. Every other tool
    # that declares the field accepts it -- it is REQUIRED on create_media_buy,
    # update_media_buy and sync_creatives, and optional-and-accepted on
    # get_media_buy_delivery, get_products, get_task_status, list_tasks,
    # list_creatives and list_accounts. get_media_buys was the only refusal.

  @T-UC-019-partition-status @partition @status
  Scenario Outline: Status computation from flight dates - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" whose flight window starts <start> and ends <end>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should have status "<expected_status>"
    # The window is relative to the run date and no clock is pinned, for the reason
    # given on the boundary outline below: a patched datetime never reaches a server
    # running in its own container, so an absolute window graded the calendar rather
    # than the partition.
    # BR-RULE-150: Status computed from relationship between today and flight dates
    # RETIRED (T-UC-019-partition-status-invalid): "Status computation with missing dates".
    # Verified against AdCP 3.1 GA (spec pin v3.1-04f59d2d5): the core media-buy object
    # (dist/schemas/2.5.0/core/media-buy.json) has NO date fields — flight dates are
    # per-package — and `status` is REQUIRED, always emitted from the persisted status
    # column (never computed FROM dates; dates only REFINE a serving window). A media
    # buy with "missing dates" is therefore not a spec-level state. It is also
    # schema-impossible: MediaBuy.start_date/end_date are NOT NULL, so a dateless buy
    # cannot be persisted and get_media_buys can never receive one. This partition was a
    # phantom (its error was synthesized test-side; production was never invoked), so it
    # is retired rather than wired. The latent crash it implied (date compare vs a NULL
    # edge) is fixed defensively in resolve_canonical_status (returns the persisted
    # status, no TypeError). Retired at the source, so the merge does not re-add it.

    Examples: Valid partitions
      | partition                    | start        | end          | expected_status |
      | active_refined_pending_start | in 14 days   | in 30 days   | pending_start   |
      | active_refined_in_flight     | 14 days ago  | in 16 days   | active          |
      | active_refined_completed     | 31 days ago  | 1 day ago    | completed       |
      | single_day_flight            | today        | today        | active          |

  # The flight window is stated RELATIVE to the day the test runs, and the scenario
  # pins no clock. An absolute window obliges the scenario to patch production's
  # datetime, which reaches production only while it shares the test process: over
  # e2e_rest the server runs in its own container on the real clock, so the patch was
  # inert and every row was judged against the calendar instead of against the
  # boundary it names. Three rows then "passed" merely because the real date had
  # drifted past a fixed 2026-03 window, and the other four could not pass at all.
  # Offsets need no clock, so each boundary is graded identically on every transport.
  @T-UC-019-boundary-status @boundary @status
  Scenario Outline: Status computation boundary - <boundary_point>
    Given the principal "buyer-001" owns media buy "mb-001" whose flight window starts <start> and ends <end>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should have status "<expected_status>"
    # BR-RULE-150: Boundary test at flight date transition points

    Examples: Boundary values
      | boundary_point                                            | start        | end          | expected_status |
      | persisted='active', day before start                      | in 1 day     | in 17 days   | pending_start   |
      | persisted='active', start day itself                      | today        | in 16 days   | active          |
      | persisted='active', end day itself                        | 16 days ago  | today        | active          |
      | persisted='active', day after end                         | 17 days ago  | 1 day ago    | completed       |
      | persisted='active', start==end==today                     | today        | today        | active          |
      | persisted='active', start==end, day before                | in 1 day     | in 1 day     | pending_start   |
      | persisted='active', start==end, day after                 | 1 day ago    | 1 day ago    | completed       |

  @T-UC-019-inv-150-4 @invariant @BR-RULE-150
  Scenario: INV-4 holds - start_time takes precedence over start_date
    Given the principal "buyer-001" owns media buy "mb-001" with start_date in 3 days, end_date in 19 days, and start_time 2 days ago
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should have status "active"
    # The timestamp places the buy in flight; the date alone would yield pending_start.
    # Both edges have a multi-day margin around the real UTC date on every transport.

  @T-UC-019-inv-150-5 @invariant @BR-RULE-150
  Scenario: INV-5 holds - end_time takes precedence over end_date
    Given the principal "buyer-001" owns media buy "mb-001" with start_date 16 days ago, end_date 3 days ago, and end_time in 3 days
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should have status "active"
    # The timestamp keeps the buy in flight; the date alone would yield completed.
    # A future end_time also prevents the live scheduler from completing this seed
    # between the Given and When (#2503), which could mask a broken read-time resolver.
    # Date-column precedence is a seller storage invariant, ungraded by the storyboard;
    # AdCP 3.2.7 enums/media-buy-status.json defines active as currently running.

  @T-UC-019-partition-status-filter @partition @status_filter
  Scenario Outline: Default status filter behavior - <partition>
    Given the principal "buyer-001" owns media buys in various statuses
    When the Buyer Agent sends a get_media_buys request with <filter_config>
    Then the response is compliant with the get_media_buys spec
    And <expected_behavior>
    # No clock is pinned. The "various statuses" seed builds each window as an offset
    # from the REAL date, so the query evaluates status against the same day the seed
    # used on every transport. Pinning a clock here did the opposite of what its note
    # claimed: the patch never reached a server in its own container, so over e2e_rest
    # all three windows sat in the past and every buy read "completed" -- which made
    # the "completed" and "all seven" rows pass for a reason that had nothing to do
    # with status_filter.
    # BR-RULE-151: Status filter defaults and validation

    Examples: Valid partitions
      | partition           | filter_config                                                                                                  | expected_behavior                                                |
      | null_default_no_ids | no status_filter and no media_buy_ids                                                                          | only media buys with status "active" are returned                |
      | single_status       | status_filter "completed"                                                                                      | only media buys with status "completed" are returned             |
      | multiple_statuses   | status_filter ["active", "pending_start"]                                                                      | media buys with either status are returned                       |
      | all_statuses        | all seven v3.1 status values in status_filter                                                                  | media buys in any status are returned                            |

  @T-UC-019-partition-status-filter-invalid @partition @status_filter @error
  Scenario Outline: Invalid status filter values - <partition>
    Given the Buyer is authenticated
    When the Buyer Agent sends a get_media_buys request with <invalid_filter>
    Then the error is compliant with the AdCP error spec
    And the operation should fail with error code "<error_code>"
    And the error should include a "suggestion" field
    And the error field should contain "status_filter"
    # BR-RULE-151: Invalid status filter rejected.
    # Both partitions violate a SCHEMA CONSTRAINT rather than a business rule:
    # get-media-buys-request.json types status_filter as oneOf [MediaBuyStatus,
    # array of MediaBuyStatus with minItems 1], so an out-of-enum value and an
    # empty array both fail the schema. The pin maps that to INVALID_REQUEST
    # ("malformed, missing required fields, or violates schema constraints"),
    # not VALIDATION_ERROR (which is scoped to rules BEYOND schema validation).
    # WHICH parameter failed travels on error.field; the suggestion is derived
    # from the code and cannot name the offending value (#1753).

    Examples: Invalid partitions
      | partition              | invalid_filter                      | error_code       |
      | unknown_status_value   | status_filter "expired"             | INVALID_REQUEST  |
      | empty_array            | status_filter as empty array []     | INVALID_REQUEST  |

  @T-UC-019-boundary-status-filter @boundary @status_filter
  Scenario Outline: Status filter boundary - <boundary_point>
    Given the principal "buyer-001" owns media buys in various statuses
    When the Buyer Agent sends a get_media_buys request with <filter_config>
    Then the response is compliant with the get_media_buys spec
    And <expected_behavior>
    # No clock is pinned; the seed anchors on the real date (see the partition
    # scenario above for why pinning one silently degraded this outline on e2e_rest).
    # BR-RULE-151: Boundary test for status filter

    Examples: Boundary values
      | boundary_point                              | filter_config                                          | expected_behavior                                               |
      | status_filter omitted, media_buy_ids omitted| no status_filter                                       | only media buys with status "active" are returned               |
      | status_filter omitted, media_buy_ids non-empty | no status_filter and media_buy_ids ["mb-active","mb-completed"]   | every matching buy returned regardless of status                |
      | single valid enum value                     | status_filter "active"                                 | only media buys with status "active" are returned               |
      | array with one valid value                  | status_filter ["completed"]                            | only media buys with status "completed" are returned            |
      | array with all seven enum values            | all seven v3.1 status values in status_filter          | media buys in any status are returned                           |
      | empty array                                 | status_filter as empty array []                        | error "INVALID_REQUEST" with suggestion                     |
      | removed enum value `pending_activation`     | status_filter "pending_activation"                     | error "INVALID_REQUEST" with suggestion             |
      | array with mix of valid and unknown values  | status_filter ["active", "expired"]                    | error "INVALID_REQUEST" with suggestion             |

  @T-UC-019-partition-approval @partition @approval_status
  Scenario Outline: Creative approval status mapping - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" has a creative assignment with creative_id "<creative_id>"
    And the creative "<creative_id>" has internal status "<internal_status>" <extra_condition>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the creative approval for "<creative_id>" should have approval_status "<expected_approval>"
    And <rejection_check>
    # BR-RULE-152: Internal creative status mapped to AdCP protocol enum

    Examples: Valid partitions
      | partition                | creative_id | internal_status | extra_condition                              | expected_approval | rejection_check                                     |
      | approved_creative        | cr-001      | approved        | and no rejection_reason in data              | approved          | rejection_reason should be absent                   |
      | rejected_with_reason     | cr-002      | rejected        | and rejection_reason "Image too dark"        | rejected          | rejection_reason should be "Image too dark"         |
      | rejected_without_reason  | cr-003      | rejected        | and no rejection_reason in data              | rejected          | rejection_reason should be absent |
      | pending_review_explicit  | cr-004      | submitted       | and no rejection_reason in data              | pending_review    | rejection_reason should be absent                   |
      | pending_review_catchall  | cr-005      | processing      | and no rejection_reason in data              | pending_review    | rejection_reason should be absent                   |
    # The three extra_condition cells that were EMPTY now name the state their own
    # rejection_check column grades. An empty cell rendered the Given as
    # `... has internal status "approved" ` with a trailing space, and a parse-parser field
    # matches no empty string, so that line bound NO step definition: three of the five rows
    # were dormant while reading as graded. Naming the condition is also the stronger
    # scenario -- a row that asserts "rejection_reason should be absent" should say that its
    # creative has none, rather than leaving it to whatever the factory defaults to.

  # RETIRED SCENARIO: T-UC-019-partition-approval-invalid, "Creative approval mapping -
  # no_creative_found (silent skip)" (BR-RULE-152 INV-4). It asked for a package whose
  # creative assignment names a creative that does not exist, and for get_media_buys to
  # leave that creative out of creative_approvals.
  #
  # The pin does not state that obligation. get-media-buys-response.json describes
  # packages[].creative_approvals as "Approval status for each creative assigned to this
  # package", and get_media_buys.mdx lists it as "Array of creative approval states". Both
  # speak only about creatives that are assigned, so the pin has no rule for an assignment
  # whose creative is missing.
  #
  # This seller cannot reach that state either. creative_assignments carries a composite
  # ForeignKeyConstraint (creative_id, tenant_id, principal_id) -> creatives with no
  # ondelete (src/core/database/models.py), so that row can't be inserted, and the creative
  # can't be deleted while an assignment still points at it. The scenario's own Given had
  # to seed cr-999 and then assert that it existed, which is the opposite of what the step
  # text says. Its Then then found cr-999 in the approvals, which is correct for an
  # assigned creative. The every-assigned-creative obligation the pin does state is graded
  # by @T-UC-019-partition-approval and @T-UC-019-boundary-approval above.
  # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/packages/items/properties/creative_approvals
  # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_media_buys.mdx

  @T-UC-019-boundary-approval @boundary @approval_status
  Scenario Outline: Creative approval status boundary - <boundary_point>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" has a creative assignment with creative_id "cr-001"
    And the creative "cr-001" has <creative_condition>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-152: Boundary test for approval status mapping

    Examples: Boundary values
      | boundary_point                                    | creative_condition                             | expected_outcome                                                             |
      | creative.status exactly 'approved'                | internal status "approved"                     | approval_status should be "approved"                                         |
      | creative.status exactly 'rejected'                | internal status "rejected" with rejection data | approval_status should be "rejected" with rejection_reason                   |
      | creative.status exactly 'rejected' with no data   | internal status "rejected" and empty data       | approval_status should be "rejected" with null rejection_reason              |
      | creative.status is empty string                   | internal status ""                             | approval_status should be "pending_review"                                   |
      | creative.status is null                           | internal status "null"                         | approval_status should be "pending_review"                                   |
      | creative.status is 'APPROVED' (case mismatch)    | internal status "APPROVED"                     | approval_status should be "pending_review"                                   |
    # `internal status "null"` is QUOTED. The cell is the literal four-character string
    # "null" -- what a NOT NULL status column can actually hold -- and production's
    # _map_creative_status treats it as unrecognized, hence pending_review; the sibling
    # Given `package "<pkg>" has a creative with internal status "<status>"` records the
    # same convention. Unquoted, the line matched no step definition at all, which stayed
    # invisible for as long as an earlier Given aborted the scenario before it ran.
    #
    # The row `creative not found for assignment / a nonexistent creative_id` is DELETED.
    # It asked for an assignment referencing a creative row that does not exist, and
    # creative_assignments carries a composite ForeignKeyConstraint
    # (creative_id, tenant_id, principal_id) -> creatives with no ondelete, so that state
    # can neither be created nor arise. Its sibling scenario for BR-RULE-152 INV-4
    # (T-UC-019-partition-approval-invalid) is retired too, for the same reason; the note
    # where it stood, above, records that the pin states no rule for that state.

  @T-UC-019-inv-152-5 @invariant @BR-RULE-152
  Scenario: INV-5 holds - rejection_reason absent when not rejected
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" has a creative with internal status "approved"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the creative approval should have approval_status "approved"
    And rejection_reason should be absent
    # BR-RULE-152 INV-5: rejection_reason is absent when approval_status is not rejected

  # LOCAL EDIT (2026-12-22): no registered adapter declares supports_realtime_reporting false: GAM and
  # the mock both report in real time, and Kevel, the adapter that did not, was removed with the other
  # adapters (#2523). The "does not support realtime reporting" row grades the SNAPSHOT_UNSUPPORTED
  # branch for the adapter that returns with Kevel's own pull request, through a stand-in ad server
  # that declares the capability off; no seller today can reach that state.
  @T-UC-019-partition-snapshot @partition @include_snapshot
  Scenario Outline: Snapshot availability - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And <adapter_condition>
    When the Buyer Agent sends a get_media_buys request with <snapshot_request>
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-153: Snapshot availability depends on adapter capability

    Examples: Valid partitions
      | partition                          | adapter_condition                                                | snapshot_request           | expected_outcome                                                                                |
      | snapshot_not_requested             | the ad platform adapter exists                                   | include_snapshot false      | no snapshot or snapshot_unavailable_reason on any package                                        |
      | snapshot_supported_and_available   | the adapter supports realtime reporting and data is available    | include_snapshot true       | package "pkg-001" should include a snapshot with as_of and impressions                           |
      | snapshot_supported_but_unavailable | the adapter supports realtime reporting but no data for pkg-001  | include_snapshot true       | package "pkg-001" should have snapshot_unavailable_reason "SNAPSHOT_TEMPORARILY_UNAVAILABLE"     |
      | snapshot_unsupported               | the adapter does not support realtime reporting                  | include_snapshot true       | package "pkg-001" should have snapshot_unavailable_reason "SNAPSHOT_UNSUPPORTED"                 |

  # LOCAL EDIT (2026-12-22): the "adapter does not support realtime" row grades the SNAPSHOT_UNSUPPORTED
  # branch for the adapter that returns with Kevel's own pull request (see @T-UC-019-inv-153-3).
  @T-UC-019-boundary-snapshot @boundary @include_snapshot
  Scenario Outline: Snapshot availability boundary - <boundary_point>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And <adapter_condition>
    When the Buyer Agent sends a get_media_buys request with <snapshot_request>
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-153: Boundary test for snapshot behavior

    Examples: Boundary values
      | boundary_point                                                           | adapter_condition                                                | snapshot_request           | expected_outcome                                                                             |
      | include_snapshot omitted (defaults to false)                             | the ad platform adapter exists                                   | no include_snapshot param  | no snapshot or snapshot_unavailable_reason on any package                                     |
      | include_snapshot explicitly false                                        | the ad platform adapter exists                                   | include_snapshot false      | no snapshot or snapshot_unavailable_reason on any package                                     |
      | include_snapshot true, adapter supports, snapshot returned               | the adapter supports realtime reporting and data is available    | include_snapshot true       | package "pkg-001" should include a snapshot                                                  |
      | include_snapshot true, adapter supports, snapshot null for a package     | the adapter supports realtime reporting but no data for pkg-001  | include_snapshot true       | snapshot_unavailable_reason "SNAPSHOT_TEMPORARILY_UNAVAILABLE"                                |
      | include_snapshot true, adapter does not support realtime                 | the adapter does not support realtime reporting                  | include_snapshot true       | snapshot_unavailable_reason "SNAPSHOT_UNSUPPORTED"                                            |
      | include_snapshot true, all packages have snapshot                        | the adapter supports realtime reporting and data is available | include_snapshot true       | all packages should include snapshots                                                        |
      | include_snapshot true, mixed — some packages have snapshot, some do not  | the adapter supports reporting, data for pkg-001 but not pkg-002 | include_snapshot true       | pkg-001 has snapshot, pkg-002 has SNAPSHOT_TEMPORARILY_UNAVAILABLE                           |

  # LOCAL ADDITION: how the seller reads the snapshots it answers. One get_media_buys reads them
  # from the ad server in one batch, naming every package of every buy it lists by the line item
  # the package was booked as. A second read, a package left out or named twice, or a dropped
  # line item fails the Then. The ad server answers no data: the Then grades the read, and the
  # live stack's own ad server realizes that one on e2e_rest.
  @T-UC-019-local-snapshot-one-batch @include_snapshot @BR-RULE-153
  Scenario: Snapshot read - the ad server is asked once, for every package with its line item
    Given the principal "buyer-001" owns media buy "mb-001" with packages "pkg-001" and "pkg-002"
    And the principal "buyer-001" owns media buy "mb-002" with package "pkg-003"
    And package "pkg-001" is booked as ad server line item "li-001"
    And package "pkg-002" is booked as ad server line item "li-002"
    And package "pkg-003" is booked as ad server line item "li-003"
    And the ad platform adapter supports realtime reporting
    When the Buyer Agent sends a get_media_buys request with include_snapshot true
    Then the response is compliant with the get_media_buys spec
    And the ad server was asked for snapshots once, for every stored package with its line item, including:
      | media_buy | package | line_item |
      | mb-001    | pkg-001 | li-001    |
      | mb-001    | pkg-002 | li-002    |
      | mb-002    | pkg-003 | li-003    |

  @T-UC-019-inv-153-5 @invariant @BR-RULE-153
  Scenario: INV-5 holds - snapshot includes required fields when returned
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And the ad platform adapter supports realtime reporting
    And snapshot data is available for package "pkg-001"
    When the Buyer Agent sends a get_media_buys request with include_snapshot true
    Then the response is compliant with the get_media_buys spec
    And the snapshot for package "pkg-001" should include "as_of" timestamp
    And the snapshot should include "staleness_seconds" integer
    And the snapshot should include "impressions" count
    And the snapshot should include "spend" amount
    # BR-RULE-153 INV-5: Required snapshot fields verified

  @T-UC-019-partition-principal @partition @principal_id
  Scenario Outline: Principal scoping - <partition>
    Given <principal_setup>
    When the Buyer Agent sends a get_media_buys request
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-154: Principal scoping and tenant isolation

    Examples: Valid partitions
      | partition                      | principal_setup                                                                    | expected_outcome                                            |
      | principal_with_media_buys      | an authenticated principal "buyer-001" who owns 3 media buys                       | the response should include 3 media buys                    |
      | principal_with_no_media_buys   | an authenticated principal "buyer-002" who owns no media buys                      | the response should include an empty media_buys array       |

  @T-UC-019-boundary-principal @boundary @principal_id
  Scenario Outline: Principal scoping boundary - <boundary_point>
    Given <principal_setup>
    When the Buyer Agent sends a get_media_buys request
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-154: Boundary test for principal resolution
    #
    # Three rows were corrected here, against adcp 3.1.1 enums/error-code.json.
    #
    # Two demanded "an authenticated identity with no principal_id" answered with a SOFT
    # AUTH_MISSING and an empty media_buys array. Both halves contradict the pin. Its
    # AUTH_MISSING description reads "No credentials were presented. Sellers MUST return
    # this code when no Authorization header was included in the request", so a caller who
    # HAS presented a credential is never AUTH_MISSING; that is the row below on no
    # authentication context. And the state itself is unconstructible: get_media_buys is a
    # protected tool whose implementation declares ResolvedIdentity
    # (src/core/tools/media_buy_list.py:147), on which the principal is not optional, so the
    # resolver refuses such a caller before the tool runs rather than serving it an empty
    # array. Those two rows described the tenant-admin-token credential class this epic
    # removed, where a token authenticated without naming a buyer.
    #
    # The third demanded a SOFT AUTH_INVALID with an empty array for a credential naming an
    # unknown principal. The code is right and the shape is not: the pin gives AUTH_INVALID
    # recovery "terminal" with the suggestion "do NOT auto-retry", and a terminal refusal is
    # not an empty success. The three collapse into one row: a presented credential that
    # resolves to no principal is refused, hard, before any database access.

    Examples: Boundary values
      | boundary_point                          | principal_setup                                                       | expected_outcome                                                                                                          |
      | valid principal with multiple media buys | an authenticated principal "buyer-001" who owns 5 media buys         | the response should include 5 media buys scoped to buyer-001                                                              |
      | valid principal with zero media buys    | an authenticated principal "buyer-002" who owns no media buys         | the response should include an empty media_buys array                                                                     |
      | credentials presented but not resolvable | a presented credential that resolves to no principal                  | hard error code "AUTH_INVALID" raised before any DB access                                                                |
      | identity not resolved (no auth)         | no authentication context                                             | hard error code "AUTH_MISSING" raised before any DB access                                                                |

  @T-UC-019-inv-154-tenant @invariant @BR-RULE-154
  Scenario: INV-1 and INV-5 hold - two-layer isolation prevents cross-principal access
    Given an authenticated principal "buyer-001" who owns media buy "mb-001"
    And an authenticated principal "buyer-002" who owns media buy "mb-002"
    When "buyer-001" sends a get_media_buys request
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001"
    And the response should not include media buy "mb-002"
    # BR-RULE-154 INV-1: Database scoped to tenant
    # BR-RULE-154 INV-5: Results filtered to principal only

  @T-UC-019-inv-150-1 @invariant @BR-RULE-150
  Scenario: INV-1 holds - pre-flight media buy has pending_start status
    Given the principal "buyer-001" owns media buy "mb-001" with start_date "2026-04-01" and end_date "2026-04-30"
    And today is "2026-03-15"
    When the Buyer Agent sends a get_media_buys request with status_filter "pending_start"
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001" with status "pending_start"
    # BR-RULE-150 INV-1: today < start_date yields pending_start.
    # CORRECTED to AdCP 3.1 enums/media-buy-status.json @ v3.1-04f59d2d5: pre-flight is pending_start
    # ("ready to serve, waiting for its flight date"); "pending_activation" is not a 3.1 wire value.

  @T-UC-019-inv-150-2 @invariant @BR-RULE-150
  Scenario: INV-2 holds - in-flight media buy has active status
    Given the principal "buyer-001" owns media buy "mb-001" whose flight window starts 14 days ago and ends in 16 days
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001" with status "active"
    # BR-RULE-150 INV-2: start_date <= today <= end_date yields active

  @T-UC-019-inv-150-3 @invariant @BR-RULE-150
  Scenario: INV-3 holds - post-flight media buy has completed status
    Given the principal "buyer-001" owns media buy "mb-001" with start_date "2026-02-01" and end_date "2026-02-28"
    And today is "2026-03-15"
    When the Buyer Agent sends a get_media_buys request with status_filter "completed"
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001" with status "completed"
    # BR-RULE-150 INV-3: today > end_date yields completed

  @T-UC-019-inv-151-1 @invariant @BR-RULE-151
  Scenario: INV-1 holds - default filter returns only active media buys
    Given the principal "buyer-001" owns active media buy "mb-001" and completed media buy "mb-002"
    When the Buyer Agent sends a get_media_buys request with no status_filter
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001"
    And the response should not include media buy "mb-002"
    # No clock is pinned. The seed builds both windows around the REAL date, so the
    # query evaluates status against the same day the seed used -- on a server in its
    # own container as well as in-process, which a patched datetime never reached.
    # BR-RULE-151 INV-1: null status_filter defaults to {active}

  @T-UC-019-inv-151-4 @invariant @BR-RULE-151 @error
  Scenario: INV-4 violated - unknown status value rejected
    Given the Buyer is authenticated
    When the Buyer Agent sends a get_media_buys request with status_filter "expired"
    Then the error is compliant with the AdCP error spec
    And the operation should fail with error code "INVALID_REQUEST"
    And the error field should contain "status_filter"
    And the error should include a "suggestion" field
    # BR-RULE-151 INV-4: Unknown status value rejected with suggestion

  @T-UC-019-inv-152-1 @invariant @BR-RULE-152
  Scenario: INV-1 holds - approved creative maps to approved
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" has a creative with internal status "approved"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the creative approval should have approval_status "approved"
    # BR-RULE-152 INV-1: approved maps to approved

  @T-UC-019-inv-152-2 @invariant @BR-RULE-152
  Scenario: INV-2 holds - rejected creative maps to rejected with reason
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" has a creative with internal status "rejected" and rejection_reason "Text overlaps safe zone"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the creative approval should have approval_status "rejected"
    And the rejection_reason should be "Text overlaps safe zone"
    # BR-RULE-152 INV-2: rejected maps to rejected with reason

  @T-UC-019-inv-152-3 @invariant @BR-RULE-152
  Scenario: INV-3 holds - unrecognized internal status maps to pending_review
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" has a creative with internal status "in_review"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the creative approval should have approval_status "pending_review"
    # BR-RULE-152 INV-3: Catch-all maps unknown status to pending_review

  @T-UC-019-inv-153-1 @invariant @BR-RULE-153
  Scenario: INV-1 holds - no snapshot fields when not requested
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And the ad platform adapter exists
    When the Buyer Agent sends a get_media_buys request with include_snapshot false
    Then the response is compliant with the get_media_buys spec
    And package "pkg-001" should not have a snapshot field
    And package "pkg-001" should not have a snapshot_unavailable_reason field
    And the ad server received no snapshot read
    # BR-RULE-153 INV-1: Snapshot not requested means no snapshot fields
    # LOCAL EDIT (2026-12-31): an ad server that exists and would answer a snapshot, so "no
    # snapshot fields" alone would pass a seller that reads one and drops it; the last Then grades
    # the read itself.

  # LOCAL EDIT (2026-12-22): no registered adapter declares supports_realtime_reporting false: GAM and
  # the mock both report in real time, and Kevel, the adapter that did not, was removed with the other
  # adapters (#2523). The "does not support realtime reporting" rows grade the SNAPSHOT_UNSUPPORTED
  # branch for the adapter that returns with Kevel's own pull request, through a stand-in ad server
  # that declares the capability off; no seller today can reach that state.
  @T-UC-019-inv-153-3 @invariant @BR-RULE-153 @error
  Scenario: INV-3 holds - unsupported adapter sets SNAPSHOT_UNSUPPORTED for all packages
    Given the principal "buyer-001" owns media buy "mb-001" with packages "pkg-001" and "pkg-002"
    And the ad platform adapter does not support realtime reporting
    When the Buyer Agent sends a get_media_buys request with include_snapshot true
    Then the response is compliant with the get_media_buys spec
    And package "pkg-001" should have snapshot_unavailable_reason "SNAPSHOT_UNSUPPORTED"
    And package "pkg-002" should have snapshot_unavailable_reason "SNAPSHOT_UNSUPPORTED"
    And the response's errors carry no X_PREBID_PERSISTED_VALUE_UNRENDERABLE
    # BR-RULE-153 INV-3: All packages get SNAPSHOT_UNSUPPORTED
    # Locally added: the buy reached its ad server, which reports no realtime delivery. A buy that
    # reached none answers SNAPSHOT_UNSUPPORTED too, with the seller's persisted-value advisory;
    # its absence tells the two apart.

  @T-UC-019-inv-153-4 @invariant @BR-RULE-153
  Scenario: INV-4 holds - temporarily unavailable when adapter supports but no data
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And the ad platform adapter supports realtime reporting
    And no snapshot data is available for package "pkg-001"
    When the Buyer Agent sends a get_media_buys request with include_snapshot true
    Then the response is compliant with the get_media_buys spec
    And package "pkg-001" should have snapshot_unavailable_reason "SNAPSHOT_TEMPORARILY_UNAVAILABLE"
    # BR-RULE-153 INV-4: Package without data gets TEMPORARILY_UNAVAILABLE

  @T-UC-019-inv-150-6 @invariant @BR-RULE-150 @schema-v3.1
  Scenario: INV-6 holds - persisted active with is_paused true returns paused (override)
    Given the principal "buyer-001" owns media buy "mb-001" with persisted status "active" and is_paused true
    And media buy "mb-001" has start_date "2026-03-01" and end_date "2026-03-31"
    And today is "2026-03-15"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should have status "paused"
    # BR-RULE-150 INV-6: is_paused=true overrides the flight-window refinement to paused
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-150-7 @invariant @BR-RULE-150 @schema-v3.1
  Scenario Outline: INV-7 holds - terminal persisted status passes through unchanged
    Given the principal "buyer-001" owns media buy "mb-001" with persisted status "<persisted>"
    And media buy "mb-001" has start_date "2026-03-01" and end_date "2026-03-31"
    And today is "2026-03-15"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should have status "<expected>"
    # BR-RULE-150 INV-7: terminal lifecycle states pass through; no flight-window refinement
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

    Examples:
      | persisted | expected  |
      | paused    | paused    |
      | completed | completed |
      | rejected  | rejected  |
      | canceled  | canceled  |

  @T-UC-019-inv-150-8 @invariant @BR-RULE-150 @schema-v3.1
  Scenario Outline: INV-8 holds - pre-serving persisted states map to their pending status
    Given the principal "buyer-001" owns media buy "mb-001" with persisted status "<persisted>"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should have status "<expected>"
    # BR-RULE-150 INV-8: pre-serving persisted states map to their pending status; no flight refinement.
    # CORRECTED to AdCP 3.1 enums/media-buy-status.json @ v3.1-04f59d2d5: a draft buy has no creatives
    # assigned, so it is pending_creatives ("approved but has no creatives"), NOT pending_start
    # ("ready to serve, waiting for its flight date"). pending / pending_approval are pre-serving
    # ready states -> pending_start.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

    Examples:
      | persisted        | expected          |
      | draft            | pending_creatives |
      | pending          | pending_start     |
      | pending_approval | pending_start     |

  @T-UC-019-inv-150-9 @invariant @BR-RULE-150 @schema-v3.1
  Scenario: INV-9 holds - persisted failed maps to rejected
    Given the principal "buyer-001" owns media buy "mb-001" with persisted status "failed"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should have status "rejected"
    # BR-RULE-150 INV-9: persisted 'failed' has no v3.1 wire equivalent; maps to closest terminal 'rejected'
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-150-10 @invariant @BR-RULE-150 @schema-v3.1
  Scenario Outline: INV-10 holds - pending_creatives and pending_start pass through unchanged
    Given the principal "buyer-001" owns media buy "mb-001" with persisted status "<persisted>"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should have status "<persisted>"
    # BR-RULE-150 INV-10: pending_creatives/pending_start pass through; no flight refinement
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json
    # RETIRED SCENARIO (T-UC-019-inv-150-11): "unknown persisted status defaults to
    # active then flight-refines". It graded the defensive default-to-active path, and
    # that path is deleted.
    #
    # The default was not merely redundant, it was harmful. An unmapped persisted
    # status was reported to the buyer as a SERVING buy, and — once the commitment
    # vocabulary was made fail-closed — with no confirmed_at to go with it. The pinned
    # item schema forbids exactly that pair (confirmed_at is [string, null] with an
    # allOf/if guard that rejects null when status is "active"), so honouring INV-11
    # meant publishing a document that fails its own schema. The scenario passed only
    # because its Then checks the status field alone.
    #
    # Per the owner ruling in the remediation plan's ALTERATIONS section, a closed
    # vocabulary is enforced where values ENTER: MediaBuyRepository now refuses a status
    # outside PersistedMediaBuyStatus at all four write doors (update_status,
    # update_fields, create_from_request, create), so an unmapped value cannot be
    # persisted and the reader no longer has to invent a meaning for one.
    #
    # The obligation this scenario was reaching for — an unmapped status never yields a
    # nonsense buyer-visible state — is graded against a real write in
    # tests/integration/test_media_buy_revision_confirmation.py::
    # test_an_unrecognised_status_is_refused_at_the_write_boundary, and every value the
    # column CAN hold is swept through the projection by
    # tests/unit/test_media_buy_status_consistency.py.
    #
    # BR-RULE-150 INV-11 was reconciled at the source (adcp-req 86a4cde) and
    # regenerated: the invariant as written mandated a defensive default the pinned
    # response schema cannot represent, and now states the enforced refusal instead.

    Examples:
      | persisted         |
      | pending_creatives |
      | pending_start     |

  @T-UC-019-inv-150-11 @invariant @BR-RULE-150 @schema-v3.1
  Scenario: INV-11 holds - an unknown persisted status is refused, never defaulted
    Given the principal "buyer-001" owns media buy "mb-001" with persisted status "legacy_state" and is_paused false
    And media buy "mb-001" has start_date "2026-03-01" and end_date "2026-03-31"
    And today is "2026-03-15"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the error is compliant with the AdCP error spec
    And the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR"
    # BR-RULE-150 INV-11: a persisted status outside the closed vocabulary is a defect in
    # the seller's own store. It is refused at the write boundary, and if one reaches a
    # read it is surfaced as CONFIGURATION_ERROR / recovery terminal — never interpreted.
    #
    # This previously mandated the opposite: default the unknown value to "active" and
    # flight-refine it. That is not defensible against the pinned item schema — "active"
    # with a null confirmed_at fails the allOf/if guard — and it publishes a lifecycle
    # claim about a state nobody defined. A defensive default here is how an undefined
    # status reaches the buyer as a serving buy.

  @T-UC-019-inv-151-5 @invariant @BR-RULE-151 @schema-v3.1
  Scenario: INV-5 holds - status_filter omitted AND media_buy_ids supplied applies no implicit filter
    Given the principal "buyer-001" owns media buy "mb-001" with status "active"
    And the principal "buyer-001" owns media buy "mb-002" with status "completed"
    And the principal "buyer-001" owns media buy "mb-003" with status "canceled"
    When the Buyer Agent sends a get_media_buys request with no status_filter and media_buy_ids ["mb-001","mb-002","mb-003"]
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001"
    And the response should include media buy "mb-002"
    And the response should include media buy "mb-003"
    # BR-RULE-151 INV-5: explicit media_buy_ids suppresses the implicit {active} default

  # LOCAL ADDITION, the other half of BR-RULE-151 INV-5: media_buy_ids suppresses only the
  # IMPLICIT filter. get-media-buys-request.json status_filter: "Defaults to ["active"] when
  # media_buy_ids is omitted. When media_buy_ids is provided, no implicit status filter is
  # applied." An explicit status_filter still applies, so a named buy in another status is
  # left out.
  # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-request.json pointer=/properties/status_filter
  # Graded by the storyboard step filter_media_buys (media_buy_ids with status_filter ["paused"]).
  # @source repo=adcp ref=v3.2.14 path=dist/compliance/3.2.14/protocols/media-buy/scenarios/read_filter_behavior.yaml pointer=/phases/0/steps/0
  @T-UC-019-local-ids-with-explicit-status-filter @invariant @BR-RULE-151 @schema-v3.1
  Scenario: media_buy_ids with an explicit status_filter leaves out a named buy in another status
    Given the principal "buyer-001" owns media buy "mb-001" with status "active"
    And the principal "buyer-001" owns media buy "mb-002" with status "completed"
    When the Buyer Agent sends a get_media_buys request naming media_buy_ids ["mb-001","mb-002"] and status_filter "active"
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001" with status "active"
    And the response should not include media buy "mb-002"

  @T-UC-019-partition-history @partition @include_history @schema-v3.1
  Scenario Outline: include_history partitions - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with <history_state>
    When the Buyer Agent sends a get_media_buys request with <request_form>
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-289: include_history bounded 0..1000; default 0; history[] absent unless > 0.
    # The bounds and default are the REQUEST's (get-media-buys-request.json); the absence
    # and min(N, available) most-recent-first are the response's.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-request.json pointer=/properties/include_history
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/history

    Examples: Valid partitions
      | partition                       | history_state                                 | request_form                          | expected_outcome                                                                                |
      | omitted_default                 | 3 history entries                             | no include_history parameter         | each media buy entry should omit the history field                                              |
      | zero_explicit                   | 3 history entries                             | include_history 0                    | each media buy entry should omit the history field                                              |
      | monitoring_range                | 8 history entries                             | include_history 5                    | the history array should contain 5 entries most recent first                                    |
      | max_boundary                    | 12 history entries                            | include_history 1000                 | the history array should contain 12 entries most recent first                                   |
      | more_requested_than_available   | 12 history entries                            | include_history 50                   | the history array should contain 12 entries most recent first                                   |

  @T-UC-019-boundary-history @boundary @include_history @schema-v3.1
  Scenario Outline: include_history boundary - <boundary_point>
    Given the principal "buyer-001" owns media buy "mb-001" with 10 history entries
    When the Buyer Agent sends a get_media_buys request with <request_form>
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-289: get-media-buys-request.json types include_history {"type": "integer",
    # "minimum": 0, "maximum": 1000, "default": 0}, so 1001, -1 and 5.5 each violate a
    # schema constraint -- and enums/error-code.json gives every schema-constraint
    # violation one code: INVALID_REQUEST, "Request is malformed, missing required fields,
    # or violates schema constraints". VALIDATION_ERROR is the other bucket, "invalid
    # field values or violates business rules BEYOND schema validation", so the
    # non-integer row is INVALID_REQUEST like its two siblings.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-request.json pointer=/properties/include_history
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json

    Examples: Boundary values
      | boundary_point                                 | request_form                 | expected_outcome                                                                   |
      | include_history omitted                        | no include_history parameter | the history field should be absent on each media buy entry                         |
      | include_history = 0 (lower bound inclusive)    | include_history 0            | the history field should be absent on each media buy entry                         |
      | include_history = 1                            | include_history 1            | the history array should contain 1 entry                                           |
      | include_history = 1000 (upper bound inclusive) | include_history 1000         | the history array should contain 10 entries (min of include_history and available) |
      | include_history = 1001                         | include_history 1001         | error code "INVALID_REQUEST" with suggestion mentioning range "[0, 1000]"          |
      | include_history = -1                           | include_history -1           | error code "INVALID_REQUEST" with suggestion mentioning range "[0, 1000]"          |
      | include_history = 5.5 (non-integer)            | include_history 5.5          | error code "INVALID_REQUEST" with suggestion mentioning integer                    |

  @T-UC-019-inv-289-3 @invariant @BR-RULE-289 @schema-v3.1
  Scenario: INV-3 holds - response returns min(include_history, available) most recent entries
    Given the principal "buyer-001" owns media buy "mb-001" with 12 history entries created over time
    When the Buyer Agent sends a get_media_buys request with include_history 5
    Then the response is compliant with the get_media_buys spec
    And the response media buy "mb-001" history array should contain 5 entries
    And the history entries should be ordered most recent first
    # BR-RULE-289 INV-3: min(include_history, available) most recent first
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-289-5 @invariant @BR-RULE-289 @schema-v3.1
  Scenario: INV-5 holds - history entries are append-only and byte-identical across queries
    Given the principal "buyer-001" owns media buy "mb-001" with a history entry at revision 3
    When the Buyer Agent sends two get_media_buys requests with include_history 10 at times t1 and t2
    Then the response is compliant with the get_media_buys spec
    And the entry at revision 3 from the t1 response should be byte-identical to the entry at revision 3 from the t2 response
    # BR-RULE-289 INV-5: sellers MUST NOT modify or delete previously emitted entries
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-289-6 @invariant @BR-RULE-289 @schema-v3.1
  Scenario: INV-6 holds - history entry actor is derived from authentication context
    Given the principal "buyer-001" owns media buy "mb-001"
    And buyer "buyer-001" performs an update that creates a history entry
    When the Buyer Agent sends a get_media_buys request with include_history 5
    Then the response is compliant with the get_media_buys spec
    And the new history entry actor should reflect the authenticated identity "buyer-001"
    And the actor value should not be derived from any caller-supplied field
    # BR-RULE-289 INV-6: actor derived from auth context; never caller-provided
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-289-9 @invariant @BR-RULE-289 @schema-v3.1
  Scenario: INV-9 holds - package-targeted history entries carry package_id
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And a history entry was created for action "package_paused" targeting package "pkg-001"
    And a separate history entry was created for action "updated_budget" at the media-buy level
    When the Buyer Agent sends a get_media_buys request with include_history 5
    Then the response is compliant with the get_media_buys spec
    And the package_paused entry should have package_id "pkg-001"
    And the updated_budget entry should omit package_id
    # BR-RULE-289 INV-9: package-targeted entries carry package_id; buy-level entries omit it

  @T-UC-019-partition-valid-actions @partition @valid_actions @schema-v3.1
  Scenario Outline: valid_actions per status - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with returned wire status "<status>"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" valid_actions set should equal <expected_actions>
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/update-media-buy-request.json pointer=/properties/new_packages
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

    Examples: Valid partitions
      | partition                  | status            | expected_actions                                                                          |
      | pending_creatives_actions  | pending_creatives | [cancel, update_budget, update_dates, update_packages, sync_creatives]                    |
      | pending_start_actions      | pending_start     | [cancel, update_budget, update_dates, update_packages]                                    |
      | active_actions             | active            | [pause, cancel, update_budget, update_dates, update_packages]                             |
      | paused_actions             | paused            | [resume, cancel, update_budget, update_dates]                                             |
      | terminal_empty             | completed         | []                                                                                        |

  @T-UC-019-boundary-valid-actions @boundary @valid_actions @schema-v3.1
  Scenario Outline: valid_actions boundary - status=<status>
    Given the principal "buyer-001" owns media buy "mb-001" with returned wire status "<status>"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And every value in media buy "mb-001" valid_actions should be drawn from the media-buy-valid-action enum
    And the action set should match the state-machine table for status "<status>"
    # BR-RULE-290: every value is a member of enums/media-buy-valid-action.json AS PINNED --
    # read from the pin, not restated here. It has 24 members; four of the coarse ones this
    # seller emits (update_budget, update_dates, update_packages, sync_creatives) are in its
    # x-deprecated-enum-values, retained for 3.x compatibility. valid_actions itself is
    # deprecated in favour of available_actions[] ("Sellers SHOULD populate both during the
    # 3.x deprecation window").
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/media-buy-valid-action.json
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/valid_actions

    Examples: Boundary values
      | status            |
      | pending_creatives |
      | pending_start     |
      | active            |
      | paused            |
      | completed         |
      | rejected          |
      | canceled          |

  @T-UC-019-inv-290-3 @invariant @BR-RULE-290 @schema-v3.1
  Scenario: INV-3 holds - active status includes pause and excludes resume
    Given the principal "buyer-001" owns media buy "mb-001" with returned wire status "active"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" valid_actions should include "pause"
    And the media buy "mb-001" valid_actions should not include "resume"
    # BR-RULE-290 INV-3: active -> pause yes, resume no
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-290-4 @invariant @BR-RULE-290 @schema-v3.1
  Scenario: INV-4 holds - paused status includes resume and excludes pause/update_packages/add_packages
    Given the principal "buyer-001" owns media buy "mb-001" with returned wire status "paused"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" valid_actions should include "resume"
    And the media buy "mb-001" valid_actions should not include "pause"
    And the media buy "mb-001" valid_actions should not include "update_packages"
    And the media buy "mb-001" valid_actions should not include "add_packages"
    # BR-RULE-290 INV-4: paused -> resume yes; pause/update_packages/add_packages no
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-290-5 @invariant @BR-RULE-290 @schema-v3.1
  Scenario Outline: INV-5 holds - terminal statuses emit empty valid_actions array (not omitted)
    Given the principal "buyer-001" owns media buy "mb-001" with returned wire status "<terminal_status>"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should include a valid_actions field
    And the media buy "mb-001" valid_actions should be an empty array
    # BR-RULE-290 INV-5: terminal statuses -> valid_actions = [] (positive end-of-lifecycle signal)

    Examples:
      | terminal_status |
      | completed       |
      | rejected        |
      | canceled        |

  @T-UC-019-partition-revision @partition @revision @schema-v3.1
  Scenario Outline: revision partitions - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with <revision_state>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" revision should be <expected>
    # BR-RULE-291: revision >= 1, per-buy monotonic counter
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

    Examples: Valid partitions
      | partition         | revision_state                                                       | expected               |
      | just_created      | persisted revision 1 and no subsequent writes                        | 1                      |
      | after_writes      | persisted revision 5 after four state-changing writes                | 5                      |
      | idempotent_reads  | persisted revision 7 and no intervening writes between two reads     | 7 on both reads        |

  @T-UC-019-boundary-revision @boundary @revision @schema-v3.1
  Scenario Outline: revision boundary - <boundary_point>
    Given the principal "buyer-001" owns media buy "mb-001" with <revision_state>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-291: the pinned item schema types revision {"type":"integer","minimum":1}
    # and lists it in the item's `required`, so a buy whose persisted revision is
    # below that minimum is NOT publishable — the seller must not put it on the wire.
    # The two defective rows grade that refusal by the code the buyer receives:
    # CONFIGURATION_ERROR / terminal — see the note under this outline.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json
    # WHY THE TWO DEFECTIVE ROWS NAME CONFIGURATION_ERROR (T-UC-019-boundary-revision)
    # The obligation is that a media buy whose persisted revision is below the pinned
    # minimum is NEVER published to the buyer — and that the refusal names the code the
    # pin's own enumMetadata selects for it.
    #
    # Production used to reject the defective value at the response-model boundary and
    # let the boundary translate the Pydantic failure to VALIDATION_ERROR / recovery
    # "correctable". By the pin (enums/error-code.json) that tells the BUYER to "review
    # error details and fix field values" for a defect in the SELLER's store — data the
    # buyer does not own, cannot fix, and would retry unboundedly. The read path now
    # refuses it as AdCPPersistedStateError -> CONFIGURATION_ERROR / "terminal", whose
    # metadata says to surface it to a human at the seller and MUST NOT auto-retry.
    #
    # The earlier text demanded code "SCHEMA_VIOLATION", which is not in the pinned
    # error-code enum at all — it is conformance-runner vocabulary, never a wire code,
    # so no conforming seller could have emitted it and no grader could have caught
    # its absence. Corrected at the source (adcp-req 86a4cde) and regenerated.
    # RETIRED ROW (T-UC-019-boundary-revision): "revision absent" — a persisted store
    # missing revision (defective seller). Unreachable at BOTH layers, so wiring it
    # would have graded a state no seller running this code can produce:
    #   - persistence: MediaBuy.revision is Integer, nullable=False, default=1,
    #     server_default='1' (src/core/database/models.py:975) with no CHECK constraint —
    #     a row with no revision cannot be written or migrated in.
    #   - wire: GetMediaBuysMediaBuy.revision is a bare `int` (src/core/tools/
    #     media_buy_list.py:47), never None, so the key cannot be omitted from the
    #     response either.
    # The two REACHABLE defective values (0 and -1) stay above and DO grade the
    # schema minimum — retiring this row deletes no coverage. Contrast the
    # confirmed_at outline below, where "missing" IS reachable (nullable column) and
    # is therefore rewritten rather than retired. Retired at the source, so the merge
    # does not re-add it.

    Examples: Boundary values
      | boundary_point                   | revision_state                                  | expected_outcome                                                              |
      | revision = 1 (minimum inclusive) | persisted revision 1                            | the media buy "mb-001" revision should be 1                                   |
      | revision = 0                     | persisted revision 0 (defective seller)         | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | revision = -1                    | persisted revision -1 (defective seller)        | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |

  @T-UC-019-listing-omits-unrenderable-row @hand-edited @boundary @revision @schema-v3.1
  Scenario: An unfiltered listing omits a row it cannot render and names it
    Given the principal "buyer-001" owns media buy "mb-good" with persisted revision 1
    And the principal "buyer-001" owns media buy "mb-broken" with persisted revision 0 (defective seller)
    When the Buyer Agent sends a get_media_buys request with no filters
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-good"
    And the response should not include media buy "mb-broken"
    And the response errors should name the omitted media buy "mb-broken"
    And response.errors[] should carry exactly 1 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    # HAND-EDITED, pending the bulk upstream copy to adcp-req. Authored here rather than
    # upstream by owner ruling; the @hand-edited marker keeps compile_bdd.py --merge from
    # classifying it LEGACY-DELETE in the meantime. Expected, not stray.
    #
    # The sibling T-UC-019-boundary-revision grades the OTHER half of the same policy:
    # when the buyer NAMES the defective row in media_buy_ids, the read refuses with
    # CONFIGURATION_ERROR (ruling R-M1) rather than answering "no such media buy". This
    # row grades the unfiltered listing, where refusing would deny a tenant every buy
    # they own over one corrupt row. Request shape is the discriminator — see
    # _buyer_named_rows in src/core/tools/media_buy_list.py.
    #
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json
    # Verified at that ref AND in the installed SDK's 3.1/ tree, which is what
    # validate_against_pinned_schema reads: media_buys[].revision is
    # {"type":"integer","minimum":1} and sits in the item's `required`, so persisted 0
    # is unpublishable; and `errors` is a top-level sibling of `media_buys`, so a
    # partial listing carrying an advisory is a legal document rather than a
    # compromise this seller invented.

  @T-UC-019-inv-291-1 @invariant @BR-RULE-291 @schema-v3.1
  Scenario: INV-1 holds - every returned media buy has revision integer >= 1
    Given the principal "buyer-001" owns 3 media buys
    When the Buyer Agent sends a get_media_buys request
    Then the response is compliant with the get_media_buys spec
    And every returned media buy should include an integer revision field
    And every revision should be >= 1
    # BR-RULE-291 INV-1: revision is always present, integer, minimum 1
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-291-4 @invariant @BR-RULE-291 @schema-v3.1
  Scenario: INV-4 holds - two reads with no intervening write return the same revision
    Given the principal "buyer-001" owns media buy "mb-001" with persisted revision 4
    And no state-changing writes occur between two reads
    When the Buyer Agent sends a get_media_buys request at time t1
    And the Buyer Agent sends a get_media_buys request at time t2 (t1 < t2)
    Then the response is compliant with the get_media_buys spec
    And the revision at t1 should equal the revision at t2
    # BR-RULE-291 INV-4: no intervening write -> revision unchanged across reads
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-291-5 @invariant @BR-RULE-291 @schema-v3.1
  Scenario: INV-5 holds - intervening successful write monotonically increases revision
    Given the principal "buyer-001" owns media buy "mb-001" with persisted revision 4
    When the Buyer Agent sends a get_media_buys request at time t1
    And one successful update_media_buy lands between t1 and t2
    And the Buyer Agent sends a get_media_buys request at time t2
    Then the response is compliant with the get_media_buys spec
    And the revision at t2 should be strictly greater than the revision at t1
    # BR-RULE-291 INV-5: every successful state-changing write increments revision by at least 1

  @T-UC-019-inv-confirmed-at-present @invariant @confirmed_at @schema-v3.1
  Scenario: confirmed_at present - every returned media buy carries an ISO 8601 timestamp set at creation
    Given the principal "buyer-001" owns media buy "mb-001" that was successfully created at "2026-05-01T12:00:00Z"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should include a confirmed_at field
    And the confirmed_at value should be the ISO 8601 timestamp "2026-05-01T12:00:00Z"
    # POST-S6 / INT-006: confirmed_at is set when the buy transitions out of pre-create state and is exposed on every read
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-confirmed-at-stable @invariant @confirmed_at @schema-v3.1
  Scenario: confirmed_at stable across subsequent reads - timestamp does not drift with later writes
    Given the principal "buyer-001" owns media buy "mb-001" with confirmed_at "2026-05-01T12:00:00Z"
    When the Buyer Agent sends a get_media_buys request at time t1
    And one successful update_media_buy lands between t1 and t2
    And the Buyer Agent sends a get_media_buys request at time t2
    Then the response is compliant with the get_media_buys spec
    And the confirmed_at at t1 should equal "2026-05-01T12:00:00Z"
    And the confirmed_at at t2 should equal "2026-05-01T12:00:00Z"
    # POST-S6 / INT-006: confirmed_at reflects the original confirmation moment; revision updates do not rewrite it
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-partition-confirmed-at @partition @confirmed_at @schema-v3.1
  Scenario Outline: confirmed_at - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with <buy_state>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # POST-S6 / INT-006: confirmed_at presence and ISO 8601 shape
    # RETIRED ROW (T-UC-019-partition-confirmed-at): "confirmed_at_missing_on_buy",
    # briefly rewritten as "confirmed_at_null_column_on_active_buy". Both spellings are
    # gone, and the second one is why this note is long: it was a correct rewrite of a
    # backwards row, retired one lane later because the state it graded stopped
    # existing.
    #
    # "STOPPED EXISTING" IS NOW MEASURED, not asserted. It was written unchecked, and a
    # factory build (MediaBuyFactory.build(status="active", confirmed_at=None)) proves
    # only that the TEST HARNESS can construct the state — a different population from
    # the one this claim is about. Production measured directly:
    #   - two src/ writers of MediaBuy.status, both in repositories/media_buy.py, and
    #     both followed by _stamp_confirmation_if_needed
    #   - ZERO core-DML writes to media_buys anywhere in src/, so nothing bypasses the
    #     ORM stamp
    #   - MediaBuy.__init__ refuses a preset confirmed_at, so a row cannot be born
    #     stamped-wrong
    #   - the backfill migration matches lower(status), so the later lowercase
    #     normalisation cannot strand a row, and its COALESCE(approved_at, created_at)
    #     predicate is always satisfied because created_at is NOT NULL with a default
    # So a seller running this code cannot produce a committed buy with a null
    # confirmed_at. The limit: that covers src/ and the migration chain AS THEY STAND,
    # not a future core-DML status write — the write-seam guard's GUARDED_FIELDS does
    # not include `status`.
    #
    # The original demanded SCHEMA_VIOLATION for an active buy with a null
    # confirmed_at. That graded a BUG's presence: the pinned item schema
    # (media-buy/get-media-buys-response.json) types confirmed_at [string, null] and
    # requires the key, with an allOf/if guard forbidding null only when status is
    # "active" — so the row passed only if a schema-invalid document shipped. It was
    # rewritten to assert the opposite: a schema-valid document carrying a real
    # timestamp, which is what the read-time resolver owed the buyer.
    #
    # That resolver is now DELETED. Per the owner ruling recorded in the remediation
    # plan's ALTERATIONS section, legacy data is corrected by migration rather than by
    # a compatibility path in code: existing rows were backfilled, the repository
    # stamps at every write, and the test factory stamps for confirmed statuses. So an
    # active buy with a null confirmed_at is no longer producible — by production or by
    # a fixture — and the row joins "revision absent" as premise-impossible.
    #
    # The OBLIGATION it carried is not retired and is not weakened. That an active buy
    # reaches the buyer with a non-null confirmed_at is graded by the envelope-status
    # scenario above, which validates the whole document against the same pinned schema
    # and so fires the same allOf/if guard, and by the repository's own stamp tests.
    # What is gone is only the premise. Retired at the source, so the merge does not
    # re-add it.
    #
    # RETIRED ROW: "confirmed_at_not_iso8601" (persisted confirmed_at
    # "2026-05-01 12:00:00", no T, no TZ). Unreachable: the column is
    # DateTime(timezone=True) (models.py:981) and the wire value is a Pydantic
    # datetime, so a non-ISO string can neither be persisted nor round-trip to the
    # response — no seller running this code can emit it. Reconcile both upstream in
    # adcp-req so --merge does not re-add them.

    Examples: Valid partitions
      | partition                       | buy_state                                                  | expected_outcome                                                                                  |
      | confirmed_buy_carries_timestamp | a successful create stamping confirmed_at "2026-05-01T12:00:00Z" | the media buy "mb-001" confirmed_at should equal "2026-05-01T12:00:00Z"                          |
      | confirmed_at_includes_timezone  | confirmed_at "2026-05-01T12:00:00+00:00"                   | the media buy "mb-001" confirmed_at should be an ISO 8601 string with a timezone designator       |


  @T-UC-019-partition-package-creative-deadline @partition @creative_deadline @schema-v3.1
  Scenario Outline: package creative_deadline - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And media buy "mb-001" carries <buy_state>
    And package "pkg-001" carries <package_state>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # POST-S2 / INT-002: package-level creative_deadline; when absent, the buy-level creative_deadline applies
    # get_media_buys.mdx lists media_buys[].creative_deadline as "Creative upload deadline
    # (ISO 8601)" and packages[].creative_deadline as "Per-package creative deadline (ISO
    # 8601). When absent, the media buy's creative_deadline applies." Neither is in its
    # item's `required`, so every Valid row is a schema-legal document.
    #
    # THE INVALID ROWS MOVED. They asked for the whole request to be refused with
    # CONFIGURATION_ERROR when the stored package creative_deadline is not a date-time,
    # citing the ruling under T-UC-019-boundary-revision. That ruling covers a REQUIRED
    # field (revision), which has no legal absent rendering. packages[].creative_deadline
    # is OPTIONAL, so the policy for it is the blob rule: the package renders without the
    # field and errors[] carries one X_PREBID_PERSISTED_VALUE_UNRENDERABLE advisory naming it.
    # The "next Friday" row is now the creative_deadline row of
    # @T-UC-019-blob-degraded-package-field, which grades exactly that.
    #
    # The integer row (1747094400) is gone. The blob rule resolves a stored value through
    # the pinned field type, and an integer epoch resolves to a valid instant, which the
    # response then carries as an ISO 8601 string. The wire document is schema-valid, so
    # the pin gives no defect to report for it.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/packages/items/properties/creative_deadline
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/creative_deadline
    # @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_media_buys.mdx

    Examples: Valid partitions
      | partition                                  | buy_state                                            | package_state                                            | expected_outcome                                                                                                                                                |
      | package_level_creative_deadline_set        | buy creative_deadline "2026-04-15T00:00:00Z"        | package creative_deadline "2026-04-10T00:00:00Z"        | the package "pkg-001" creative_deadline should equal "2026-04-10T00:00:00Z" and override the buy-level value                                                    |
      | package_level_absent_inherits_from_buy     | buy creative_deadline "2026-04-15T00:00:00Z"        | no package creative_deadline                              | the package "pkg-001" creative_deadline should be omitted and the effective deadline should be the buy-level "2026-04-15T00:00:00Z"                              |
      | both_levels_absent_is_legal                | no buy creative_deadline                              | no package creative_deadline                              | the media buy "mb-001" should omit creative_deadline and the package "pkg-001" should omit creative_deadline (no error)                                          |
      | package_level_set_buy_level_absent         | no buy creative_deadline                              | package creative_deadline "2026-04-10T00:00:00Z"        | the package "pkg-001" creative_deadline should equal "2026-04-10T00:00:00Z" and the buy-level field should be omitted                                            |

  @T-UC-019-inv-package-creative-deadline-inheritance @invariant @creative_deadline @schema-v3.1
  Scenario: package creative_deadline overrides buy-level when set, otherwise inherits
    Given the principal "buyer-001" owns media buy "mb-001" with creative_deadline "2026-04-15T00:00:00Z"
    And media buy "mb-001" has package "pkg-001" with creative_deadline "2026-04-10T00:00:00Z"
    And media buy "mb-001" has package "pkg-002" with no creative_deadline
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the package "pkg-001" creative_deadline should equal "2026-04-10T00:00:00Z"
    And the package "pkg-002" creative_deadline should be omitted
    And the effective deadline for "pkg-002" should be the buy-level "2026-04-15T00:00:00Z"
    # POST-S2 / INT-002: package-level value overrides; absence inherits from buy

  @T-UC-019-partition-cancellation @partition @cancellation @schema-v3.1
  Scenario Outline: cancellation block - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with <buy_state>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-292: the response schema says the block is "Present only when status is
    # 'canceled'", and media-buy-status.json's canceled member says "Check
    # cancellation.canceled_by", so a canceled buy carries it; required {canceled_at,
    # canceled_by}; optional reason<=500; additionalProperties false.
    # THE INVALID ROWS NAME CONFIGURATION_ERROR, by the ruling recorded under
    # T-UC-019-boundary-revision: a value in the SELLER's store that the pinned response
    # schema refuses is never published, and the refusal is the pin's code for a seller-side
    # defect the buyer cannot fix -- CONFIGURATION_ERROR, recovery terminal. They used to
    # name SCHEMA_VIOLATION, which is not in enums/error-code.json at the pin. A row whose
    # premise was the seller EMITTING an invalid value (rather than storing one) is gone:
    # it needed production patched to set up, and the pin's obligation it stood for -- the
    # document is schema-valid -- is the first Then of every row.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/cancellation
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/media-buy-status.json

    Examples: Valid partitions
      | partition                     | buy_state                                                                                              | expected_outcome                                                                                                  |
      | buy_canceled_minimal          | status canceled and cancellation {canceled_at:'2026-05-01T12:00:00Z', canceled_by:'buyer'}            | the media buy "mb-001" should include a cancellation block with canceled_by "buyer"                                |
      | buy_canceled_with_reason      | status canceled and cancellation {canceled_at:'2026-05-01T12:00:00Z', canceled_by:'seller', reason:'Policy violation'} | the media buy "mb-001" cancellation should include reason "Policy violation"                                 |
      | package_canceled_individually | status active and packages[2].canceled true with package cancellation {canceled_at:..., canceled_by:'buyer'} | the media buy "mb-001" should omit cancellation at buy level and packages[2] should carry a cancellation block |
      | buy_canceled_packages_silent  | status canceled and per-package cancellation blocks omitted                                            | the media buy "mb-001" buy-level cancellation should be present and per-package cancellation blocks should be absent |
      | not_canceled                  | status active                                                                                          | the media buy "mb-001" should not carry a cancellation block                                                       |

    Examples: Invalid partitions
      | partition              | buy_state                                                                                        | expected_outcome                                                                 |
      | missing_required_field | status canceled and cancellation {canceled_at:'2026-05-01T12:00:00Z'} (canceled_by missing)      | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | invalid_canceled_by    | status canceled and cancellation {canceled_at:'2026-05-01T12:00:00Z', canceled_by:'operator'}    | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | additional_property    | status canceled and cancellation {canceled_at:..., canceled_by:'buyer', refund_status:'pending'} | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |

  @T-UC-019-boundary-cancellation @boundary @cancellation @schema-v3.1
  Scenario Outline: cancellation boundary - <boundary_point>
    Given the principal "buyer-001" owns media buy "mb-001" with <buy_state>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-292: boundary - reason length, terminal-flag toggle, additionalProperties
    # THE INVALID ROWS NAME CONFIGURATION_ERROR, by the ruling recorded under
    # T-UC-019-boundary-revision: a value in the SELLER's store that the pinned response
    # schema refuses is never published, and the refusal is the pin's code for a seller-side
    # defect the buyer cannot fix -- CONFIGURATION_ERROR, recovery terminal. They used to
    # name SCHEMA_VIOLATION, which is not in enums/error-code.json at the pin. A row whose
    # premise was the seller EMITTING an invalid value (rather than storing one) is gone:
    # it needed production patched to set up, and the pin's obligation it stood for -- the
    # document is schema-valid -- is the first Then of every row.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/cancellation

    Examples: Boundary values
      | boundary_point                                          | buy_state                                                                                  | expected_outcome                                                                  |
      | status=canceled, block present with required fields     | status canceled and cancellation {canceled_at:'2026-05-01T12:00:00Z', canceled_by:'buyer'} | the media buy "mb-001" cancellation block with required fields should be accepted |
      | status=canceled, block present with reason at 500 chars | status canceled and cancellation reason exactly 500 characters                             | the media buy "mb-001" cancellation reason should be accepted                     |
      | status=canceled, block present with reason at 501 chars | status canceled and cancellation reason exactly 501 characters                             | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR"  |
      | status=active, no block                                 | status active                                                                              | the media buy "mb-001" should not carry a cancellation block                      |
      | package canceled=true, block present                    | status active and packages[1].canceled true with cancellation                              | the packages[1] should carry a cancellation block                                 |
      | canceled_by='operator'                                  | status canceled and cancellation canceled_by 'operator' (not in enum)                      | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR"  |

  @T-UC-019-inv-292-1 @invariant @BR-RULE-292 @schema-v3.1
  Scenario: INV-1 holds - canceled status MUST carry cancellation block
    Given the principal "buyer-001" owns media buy "mb-001" with status "canceled" and persisted cancellation metadata
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should include a cancellation block
    And the cancellation block should include canceled_at and canceled_by
    # BR-RULE-292 INV-1: status==canceled -> cancellation block MUST be present
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-292-2 @invariant @BR-RULE-292 @schema-v3.1
  Scenario: INV-2 holds - non-canceled status MUST NOT carry cancellation block
    Given the principal "buyer-001" owns media buy "mb-001" with status "active"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should not include a cancellation block
    # BR-RULE-292 INV-2: status!=canceled -> cancellation block MUST be absent
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-293-2 @invariant @BR-RULE-293 @error @ext-e @schema-v3.1
  Scenario: INV-2 holds - v3.x account (AccountReference) triggers UNSUPPORTED_FEATURE before any DB read
    Given the Buyer is authenticated
    When the Buyer Agent sends a get_media_buys request with account {brand:"brand-x", operator:"op-y"}
    Then the response is compliant with the get_media_buys spec
    And the response should succeed
    # BR-RULE-293 INV-2 said a v3.x AccountReference must raise UNSUPPORTED_FEATURE
    # before any DB read. That invariant ratified a stopgap rather than a decision:
    # 0b7a695d9 ("address PR1175 review round 2") added the `account` field to
    # unbreak the A2A handler, which was reading a key normalization had renamed,
    # and rejected it "for now" instead of implementing the filter. The refusal then
    # acquired a rule number and this scenario.
    #
    # UNSUPPORTED_FEATURE also misdescribes it. It means the seller does not do
    # accounts; this seller requires them on create_media_buy, update_media_buy and
    # sync_creatives, and resolves them centrally at the boundary for every tool.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-293-5 @invariant @BR-RULE-293 @error @schema-v3.1
  Scenario: INV-5 holds - account-filter validation failure yields empty media_buys with no DB query
    Given the Buyer is authenticated
    When the Buyer Agent sends a get_media_buys request with account_id "acc-001"
    Then the response is compliant with the get_media_buys spec
    And the response media_buys array should be empty
    And no database query should have been executed
    And the error should include a "suggestion" field
    # BR-RULE-293 INV-5: validation fails -> no DB query; no partial result leak

  # AdCP 3.1.1 core/error.json: the error-code vocabulary is OPEN — error.code is a wire-typed
  # string, the published enum is documentary, and a receiver decodes an unknown code by reading
  # error.recovery. INTERNAL_ERROR is absent from the enum but IS emittable, and since the code
  # rewriters were deleted it reaches the buyer as itself rather than being collapsed to
  # SERVICE_UNAVAILABLE.
  # core/frequency-cap.json (v3.2.7) declares "dependencies": {"max_impressions": ["per", "window"]},
  # which binds what a buyer sends. An earlier pin accepted {"max_impressions": 3}, so such a cap is
  # stored; the readback is not a request, and refusing it told a buyer to correct a request
  # that was fine, for every buy in the call. The create and update refusal of the same cap is
  # the frequency_cap_missing_fields row of each tool's targeting outline.
  # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/frequency-cap.json pointer=/dependencies
  @T-UC-019-stored-count-only-frequency-cap @targeting_overlay @schema-v3.1
  Scenario: A stored frequency cap with only a count reads back beside other buys
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And the principal "buyer-001" owns media buy "mb-002" with package "pkg-002"
    And package "pkg-001" package_config key targeting_overlay holds the JSON value {"frequency_cap": {"max_impressions": 3}}
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001", "mb-002"]
    Then the response should include media buy "mb-001" with package "pkg-001"
    And the response should include media buy "mb-002" with package "pkg-002"
    And the package "pkg-001" targeting_overlay should carry a frequency cap of 3 impressions

  # AdCP 3.2.7 error-handling: usable results may carry terminal platform advisories.
  # Stored-value rehydration is ungraded by the upstream storyboard (BR-RULE-294).
  # LOCAL ADDITION: the three *_list_* rows. A stored property_list and collection_list read
  # back at media_buys[].packages[].targeting_overlay, alone and together (core/targeting.json
  # references core/property-list-ref.json and core/collection-list-ref.json). The
  # inventory_list_targeting storyboard reads property_list.list_id at that path after create
  # and after update; collection_list read-back is ungraded there.
  # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/targeting.json pointer=/properties/property_list
  # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/targeting.json pointer=/properties/collection_list
  # @source repo=adcp ref=v3.2.14 path=dist/compliance/3.2.14/protocols/media-buy/scenarios/inventory_list_targeting.yaml pointer=/phases/verify_create_persisted
  @T-UC-019-partition-targeting-rehydration @partition @targeting_overlay @schema-v3.1
  Scenario Outline: targeting_overlay rehydration - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And <persisted_state>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the package "pkg-001" wire field targeting_overlay should equal the JSON value <overlay>
    And response.errors[] should carry exactly <count> advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"

    Examples:
      | partition                            | persisted_state                                                                                                 | overlay                    | count |
      | no_targeting_persisted                | package "pkg-001" package_config has no targeting_overlay key but has legacy targeting null                        | null                       | 0     |
      | targeting_rehydrates_cleanly          | package "pkg-001" package_config key targeting_overlay holds the JSON value {"geo_countries": ["US"]}             | {"geo_countries": ["US"]}  | 0     |
      | legacy_targeting_key                  | package "pkg-001" package_config has no targeting_overlay key but has legacy targeting {"geo_countries": ["US"]} | {"geo_countries": ["US"]}  | 0     |
      | rehydration_typeerror_partial_success  | package "pkg-001" package_config key targeting_overlay holds the JSON value "not a dict"                         | null                       | 1     |
      | property_list_rehydrates              | package "pkg-001" package_config key targeting_overlay holds the JSON value {"property_list": {"agent_url": "https://gov.example", "list_id": "acme_outdoor_allowlist_v1"}} | {"property_list": {"agent_url": "https://gov.example", "list_id": "acme_outdoor_allowlist_v1"}} | 0 |
      | collection_list_rehydrates            | package "pkg-001" package_config key targeting_overlay holds the JSON value {"collection_list": {"agent_url": "https://gov.example", "list_id": "acme_outdoor_collections_v1"}} | {"collection_list": {"agent_url": "https://gov.example", "list_id": "acme_outdoor_collections_v1"}} | 0 |
      | both_list_types_rehydrate             | package "pkg-001" package_config key targeting_overlay holds the JSON value {"property_list": {"agent_url": "https://gov.example", "list_id": "acme_outdoor_allowlist_v1"}, "collection_list": {"agent_url": "https://gov.example", "list_id": "acme_outdoor_collections_v1"}} | {"property_list": {"agent_url": "https://gov.example", "list_id": "acme_outdoor_allowlist_v1"}, "collection_list": {"agent_url": "https://gov.example", "list_id": "acme_outdoor_collections_v1"}} | 0 |

  @T-UC-019-inv-294-3 @invariant @BR-RULE-294 @error @schema-v3.1
  Scenario: INV-3 holds - corrupt targeting yields a terminal persisted-value advisory and null overlay
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" package_config key targeting_overlay holds the JSON value "not a dict"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the package "pkg-001" wire field targeting_overlay should be null or absent
    And response.errors[] should carry exactly 1 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    And the persisted-value advisory for field targeting_overlay should identify media buy "mb-001" package "pkg-001"

  # ISOLATION IS THE OBLIGATION, and it was ungraded. The degradation of ONE corrupt
  # package_config cell is graded by @T-UC-019-blob-degraded-package-field below, but
  # that outline seeds one buy with one package, so neither half of the isolation
  # claim — a sibling PACKAGE in the same buy (INV-5), a sibling BUY in the same
  # listing (INV-6) — was covered anywhere. Production could start failing a whole
  # listing over one corrupt sibling and nothing would go red.
  #
  # AdCP 3.2.7 L3/error-handling.mdx: payload advisories preserve a usable result;
  # CONFIGURATION_ERROR instead requires transport failure. This seller's terminal
  # X_PREBID_PERSISTED_VALUE_UNRENDERABLE code identifies unreadable stored values. The open
  # error.code vocabulary permits it. BR-RULE-294 is upstream-storyboard ungraded.
  # Source: https://github.com/adcontextprotocol/adcp/blob/v3.2.7/docs/building/by-layer/L3/error-handling.mdx
  #
  # GEO SPELLING CORRECTED: the valid sibling was spelled `{geo:["US"]}`. Pinned
  # `core/targeting.json` declares no `geo` field at all — the v3 spelling is
  # `geo_countries` (array of ISO 3166-1 alpha-2) — and `Targeting` reshapes nothing
  # on the way in, so the flat spelling raises extra_forbidden in dev/CI while
  # rehydrating the SIBLING and fails the whole listing: the exact outcome these
  # scenarios forbid. Same correction as `_VALID_BLOB_SIBLINGS`.
  @T-UC-019-inv-294-5 @invariant @BR-RULE-294 @error @schema-v3.1
  Scenario: INV-5 holds - one corrupted package does not break sibling packages in the same buy
    Given the principal "buyer-001" owns media buy "mb-001" with packages "pkg-001" and "pkg-002"
    And package "pkg-002" package_config key targeting_overlay holds the JSON value "not a dict"
    And package "pkg-001" package_config key targeting_overlay holds the JSON value {"geo_countries": ["US"]}
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001" with package "pkg-002"
    And the package "pkg-002" wire field targeting_overlay should be null or absent
    And the package "pkg-001" targeting_overlay should carry geo_countries ["US"]
    And response.errors[] should carry exactly 1 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    And the persisted-value advisory for field targeting_overlay should identify media buy "mb-001" package "pkg-002"
    # BR-RULE-294 INV-5: per-package failure isolation
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-294-6 @invariant @BR-RULE-294 @error @schema-v3.1
  Scenario: INV-6 holds - corrupted buys do not break healthy sibling buys
    # Two corrupt buys guarantee a nonzero advisory position regardless of query order.
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And the principal "buyer-001" owns media buy "mb-002" with package "pkg-002"
    And the principal "buyer-001" owns media buy "mb-003" with package "pkg-003"
    And package "pkg-001" package_config key targeting_overlay holds the JSON value {"geo_countries": ["US"]}
    And package "pkg-002" package_config key targeting_overlay holds the JSON value "not a dict"
    And package "pkg-003" package_config key targeting_overlay holds the JSON value ["not", "a", "dict"]
    When the Buyer Agent sends a get_media_buys request
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001" with package "pkg-001"
    And the package "pkg-001" targeting_overlay should carry geo_countries ["US"]
    And the response should include media buy "mb-002" with package "pkg-002"
    And the package "pkg-002" wire field targeting_overlay should be null or absent
    And the response should include media buy "mb-003" with package "pkg-003"
    And the package "pkg-003" wire field targeting_overlay should be null or absent
    And response.errors[] should carry exactly 2 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    And the persisted-value advisory for field targeting_overlay should identify media buy "mb-002" package "pkg-002"
    And the persisted-value advisory for field targeting_overlay should identify media buy "mb-003" package "pkg-003"
    # BR-RULE-294 INV-6: per-buy failure isolation across the response
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  # BOTH HALVES OF "ONLY", as two rows. The original single scenario asserted the
  # fallback fires when the modern key is absent and said nothing about the case its
  # own title names — a read path that consulted `targeting` unconditionally, or in
  # preference to `targeting_overlay`, satisfied it. Production reads
  # `pkg_config.get("targeting_overlay") or pkg_config.get("targeting")`
  # (src/core/tools/media_buy_list.py:274), so the modern key winning when both are
  # present is the behavior, and it is now the second row.
  #
  # GEO SPELLING CORRECTED to the pinned `geo_countries` for the reason given on
  # INV-5 above: `core/targeting.json` declares no `geo`.
  @T-UC-019-inv-294-8 @invariant @BR-RULE-294 @schema-v3.1
  Scenario Outline: INV-8 holds - legacy targeting key consulted only when modern key absent - <case>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And <persisted_keys>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the package "pkg-001" targeting_overlay should carry geo_countries <expected_countries>
    # BR-RULE-294 INV-8: pre-rename data compatibility through legacy `targeting` key fallback

    Examples:
      | case               | persisted_keys                                                                                                                  | expected_countries |
      | modern_key_absent  | package "pkg-001" package_config has no targeting_overlay key but has legacy targeting {"geo_countries": ["US"]}                 | ["US"]             |
      | modern_key_present | package "pkg-001" package_config has legacy targeting {"geo_countries": ["US"]} and targeting_overlay {"geo_countries": ["GB"]}  | ["GB"]             |

  @T-UC-019-blob-degraded-package-field @invariant @BR-RULE-294 @error @schema-v3.1
  Scenario Outline: a legacy-invalid <field> in package_config degrades that field alone - <field>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" package_config key <field> holds the legacy JSON value <legacy_value>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001" with package "pkg-001"
    And the package "pkg-001" wire field <field> should be null or absent
    And response.errors[] should carry exactly 1 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    And the persisted-value advisory for field <field> should identify media buy "mb-001" package "pkg-001"
    # All optional persisted values share one advisory class. CONFIGURATION_ERROR
    # requires transport failure under AdCP 3.2.7 L3/error-handling.mdx; this result
    # remains usable. core/error.json permits a platform code and positional field.
    # Every other blob field has a valid seeded value, so collateral degradation fails.

    Examples:
      | field             | legacy_value          |
      | product_id        | 123                   |
      | start_time        | "2026-01-01T00:00:00" |
      | end_time          | "2026-01-31T00:00:00" |
      | paused            | "maybe"               |
      | targeting_overlay | "not a dict"          |
      | creative_deadline | "next Friday"         |

  @T-UC-019-blob-rule-raw-request @invariant @BR-RULE-150 @schema-v3.1
  Scenario: a legacy-invalid buyer_campaign_ref in raw_request degrades that field alone
    # THE SAME RULE, ONE FRAME UP. `package_config` is itself a roster — of blob columns.
    # The rule is "no untyped persisted blob value reaches a pinned constructor
    # unresolved", and `raw_request` is an instance of it, not a separate case:
    # it is the persisted echo of a buyer-supplied create request, so its shape is
    # whatever some past client sent, and it was read straight into
    # GetMediaBuysMediaBuy outside every handler.
    #
    # This row exists because the fix was UNGRADED: reverting it to the raw read left
    # the whole tree green, so nothing would have caught its removal. `buyer_campaign_ref`
    # is `str | None` and absent from the pinned `required`, so the degraded rendering is
    # schema-legal for the same reason the package fields' is.
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And media buy "mb-001" raw_request key buyer_campaign_ref holds the legacy JSON value 123
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the response should include media buy "mb-001" with package "pkg-001"
    And the media buy "mb-001" wire field buyer_campaign_ref should be null or absent
    And response.errors[] should carry exactly 1 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    And the persisted-value advisory should identify media buy "mb-001" field buyer_campaign_ref

  @T-UC-019-mixed-persisted-value-advisories @invariant @BR-RULE-294 @error @schema-v3.1
  Scenario: Mixed persisted-value advisories identify nonzero buy and package positions
    # HAND-EDITED: Preserve local mixed-advisory coverage when compiling the upstream feature.
    Given the principal "buyer-001" owns media buy "mb-001" with packages "pkg-001" and "pkg-0010"
    And the principal "buyer-001" owns media buy "mb-002" with packages "pkg-002" and "pkg-0020"
    And package "pkg-001" package_config key paused holds the legacy JSON value "maybe"
    And package "pkg-0010" package_config key creative_deadline holds the legacy JSON value "next Friday"
    And package "pkg-002" package_config key paused holds the legacy JSON value "maybe"
    And package "pkg-0020" package_config key creative_deadline holds the legacy JSON value "next Friday"
    And media buy "mb-001" raw_request key buyer_campaign_ref holds the legacy JSON value 123
    And media buy "mb-002" raw_request key buyer_campaign_ref holds the legacy JSON value 456
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001", "mb-002"]
    Then the response is compliant with the get_media_buys spec
    And response.errors[] should carry exactly 6 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    And the persisted-value advisory for field paused should identify media buy "mb-001" package "pkg-001"
    And the persisted-value advisory for field creative_deadline should identify media buy "mb-001" package "pkg-0010"
    And the persisted-value advisory for field paused should identify media buy "mb-002" package "pkg-002"
    And the persisted-value advisory for field creative_deadline should identify media buy "mb-002" package "pkg-0020"
    And the persisted-value advisory should identify media buy "mb-001" field buyer_campaign_ref
    And the persisted-value advisory should identify media buy "mb-002" field buyer_campaign_ref
    And the package "pkg-001" wire field paused should be null or absent
    And the package "pkg-0010" wire field creative_deadline should be null or absent
    And the package "pkg-002" wire field paused should be null or absent
    And the package "pkg-0020" wire field creative_deadline should be null or absent
    And the media buy "mb-001" wire field buyer_campaign_ref should be null or absent
    And the media buy "mb-002" wire field buyer_campaign_ref should be null or absent
    And the package "pkg-001" targeting_overlay should carry geo_countries ["US"]
    And the package "pkg-0020" wire field product_id should equal the JSON value "guaranteed_display"

  @T-UC-019-partition-delivery-status @partition @delivery_status @snapshot @schema-v3.1
  Scenario Outline: snapshot.delivery_status partitions - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" activation occurred such that <elapsed_state>
    And the snapshot reports staleness_seconds <staleness_seconds>
    And the package <delivery_observation>
    When the Buyer Agent sends a get_media_buys request with include_snapshot true
    Then the response is compliant with the get_media_buys spec
    And the package "pkg-001" snapshot delivery_status should be <expected>
    # BR-RULE-295: not_delivering forbidden until elapsed >= staleness_seconds since activation.
    # The response schema: "Implementers must not return 'not_delivering' until at least
    # staleness_seconds have elapsed since package activation" -- an obligation on what the
    # seller RETURNS, which the within_staleness_window rows grade. The two invalid rows that
    # stood here demanded codes the pinned error-code enum does not have
    # (STALENESS_GATE_VIOLATION, SCHEMA_VIOLATION) for a seller that had already emitted the
    # forbidden value; a conforming seller never reaches that state, so they are gone.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/packages/items/properties/snapshot/properties/delivery_status

    Examples: Valid partitions
      | partition                       | elapsed_state | staleness_seconds | delivery_observation              | expected                                            |
      | within_staleness_window_delivering | elapsed 300s since activation | 900 | has zero impressions so far       | "delivering"                                        |
      | within_staleness_window_omitted    | elapsed 300s since activation | 900 | has zero impressions so far       | absent                                              |
      | post_staleness_zero_delivery       | elapsed 1800s since activation | 900 | has zero impressions so far       | "not_delivering"                                    |
      | actively_serving                   | elapsed 300s since activation | 900 | is producing impressions          | "delivering"                                        |
      | terminal_completed                 | irrelevant timing             | 900 | has completed flight              | "completed"                                         |
      | terminal_budget_exhausted          | irrelevant timing             | 900 | exhausted its budget              | "budget_exhausted"                                  |
      | terminal_flight_ended              | irrelevant timing             | 900 | reached end of flight             | "flight_ended"                                      |
      | terminal_goal_met                  | irrelevant timing             | 900 | reached optimization goal         | "goal_met"                                          |


  @T-UC-019-boundary-delivery-status @boundary @delivery_status @snapshot @schema-v3.1
  Scenario Outline: snapshot.delivery_status boundary - <boundary_point>
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" has snapshot.staleness_seconds 900 and elapsed time <elapsed> since activation
    And impressions remain 0
    And the seller's candidate delivery_status value is <candidate>
    When the Buyer Agent sends a get_media_buys request with include_snapshot true
    Then the response is compliant with the get_media_buys spec
    And the result for "pkg-001" delivery_status should be <expected_outcome>
    # BR-RULE-295: boundary at elapsed=staleness_seconds inclusive. One second short of the
    # window, a not_delivering candidate is not what the buyer receives -- the pin forbids
    # returning it -- rather than something a code is invented for. The candidate='paused'
    # rows are gone: paused is not a delivery_status member, and a seller producing it is a
    # defect no request can set up.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/packages/items/properties/snapshot/properties/delivery_status

    Examples: Boundary values
      | boundary_point                                                    | elapsed | candidate      | expected_outcome                           |
      | elapsed = staleness_seconds-1, candidate=not_delivering           | 899     | not_delivering | reported as anything but "not_delivering"  |
      | elapsed = staleness_seconds  (boundary), candidate=not_delivering | 900     | not_delivering | accepted as "not_delivering"               |
      | elapsed = staleness_seconds+1, candidate=not_delivering           | 901     | not_delivering | accepted as "not_delivering"               |
      | elapsed < staleness_seconds, candidate=delivering                 | 300     | delivering     | accepted as "delivering"                   |
      | elapsed < staleness_seconds, candidate omitted                    | 300     | (omitted)      | the delivery_status field should be absent |
      | candidate=completed at any time                                   | 50      | completed      | accepted as "completed"                    |
      | elapsed < staleness_seconds, delivery_status=delivering           | 300     | delivering     | accepted as "delivering"                   |
      | elapsed < staleness_seconds, delivery_status omitted              | 300     | (omitted)      | the delivery_status field should be absent |
      | delivery_status=completed (any time)                              | 50      | completed      | accepted as "completed"                    |

  @T-UC-019-inv-295-1 @invariant @BR-RULE-295 @schema-v3.1
  Scenario: INV-1 holds - not_delivering forbidden until elapsed >= staleness_seconds
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" has snapshot.staleness_seconds 900 and elapsed 600s since activation
    And impressions for "pkg-001" remain 0
    When the Buyer Agent sends a get_media_buys request with include_snapshot true
    Then the response is compliant with the get_media_buys spec
    And the snapshot for "pkg-001" should NOT report delivery_status "not_delivering"
    And the snapshot should report delivery_status "delivering" or omit delivery_status
    # BR-RULE-295 INV-1: anti-flapping gate during staleness window
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-295-2 @invariant @BR-RULE-295 @schema-v3.1
  Scenario: INV-2 holds - not_delivering permitted once elapsed >= staleness_seconds AND impressions=0
    Given the principal "buyer-001" owns media buy "mb-001" with package "pkg-001"
    And package "pkg-001" has snapshot.staleness_seconds 900 and elapsed 1800s since activation
    And impressions for "pkg-001" remain 0
    When the Buyer Agent sends a get_media_buys request with include_snapshot true
    Then the response is compliant with the get_media_buys spec
    And the snapshot for "pkg-001" MAY report delivery_status "not_delivering"
    # BR-RULE-295 INV-2: post-window + zero impressions -> not_delivering legal

  @T-UC-019-partition-invoice-recipient @partition @invoice_recipient @schema-v3.1
  Scenario Outline: invoice_recipient + account echo - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with <persisted_billing>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # BR-RULE-296: account+invoice_recipient echo with writeOnly bank redaction. The
    # invoice_recipient is a core/business-entity.json, whose write-only member is `bank`
    # ("Write-only: included in requests ... MUST NOT be echoed in responses") and which
    # declares additionalProperties false -- there is no `bank_details` member, so seeding
    # one seeded a document the schema refuses and checking its absence checked nothing.
    # The two invalid rows that stood here had the SELLER emit a leaked or empty block and
    # named codes the pinned enum does not have (WRITE_ONLY_FIELD_LEAKED, SCHEMA_VIOLATION);
    # the obligation they stood for is the bank omission the valid row grades.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/invoice_recipient
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/business-entity.json pointer=/properties/bank

    Examples: Valid partitions
      | partition               | persisted_billing                                                                                                                | expected_outcome                                                                               |
      | override_echoed_no_bank | explicit invoice_recipient override {legal_name:'Acme', vat_id:'DE123', address:{...}, bank:{account_holder:'Acme', iban:'...'}} | the media buy "mb-001" invoice_recipient should include legal_name "Acme" and should omit bank |
      | no_override_omitted     | no invoice_recipient override (inherits account default)                                                                         | the media buy "mb-001" should not include an invoice_recipient field                           |
      | override_with_contacts  | explicit invoice_recipient override {legal_name:'Acme', contacts:[{role:'billing', name:'A. Person'}], address:{...}}            | the media buy "mb-001" invoice_recipient should include legal_name and a contacts array        |
      | account_echoed          | persisted account binding {account_id:'acct_123'}                                                                                | the media buy "mb-001" should include an account snapshot with account_id "acct_123"           |


  @T-UC-019-inv-296-1 @invariant @BR-RULE-296 @schema-v3.1
  Scenario: INV-1 holds - buy bound to account MAY echo the account snapshot
    Given the principal "buyer-001" owns media buy "mb-001" bound to account "acct_123"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" account field if present should equal the current billing account "acct_123"
    # BR-RULE-296 INV-1: account snapshot reflects current billing target (not creation-time copy)
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-296-2 @invariant @BR-RULE-296 @schema-v3.1
  Scenario: INV-2 holds - explicit invoice_recipient override at create echoes the persisted entity
    Given the principal "buyer-001" owns media buy "mb-001" created with explicit invoice_recipient override
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should include an invoice_recipient field reflecting the persisted (post-transform) value
    # BR-RULE-296 INV-2: echo is descriptive; reflects what seller stored
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-296-3 @invariant @BR-RULE-296 @schema-v3.1
  Scenario: INV-3 holds - no override at create -> invoice_recipient absent on the entry
    Given the principal "buyer-001" owns media buy "mb-001" created without an invoice_recipient override
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" should not include an invoice_recipient field
    # BR-RULE-296 INV-3: account-default inheritance -> field omitted
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json

  @T-UC-019-inv-296-4 @invariant @BR-RULE-296 @schema-v3.1
  Scenario: INV-4 holds - bank MUST NOT appear in any echoed invoice_recipient (writeOnly redaction)
    Given the principal "buyer-001" owns media buy "mb-001" with persisted invoice_recipient that includes bank
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" invoice_recipient should be present
    And the invoice_recipient should not include a bank sub-field
    # BR-RULE-296 INV-4: core/business-entity.json's bank is writeOnly; the seller stores it but never echoes it
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/business-entity.json pointer=/properties/bank

  @T-UC-019-partition-currency-budget @partition @currency @schema-v3.1
  Scenario Outline: media_buy currency + total_budget partitions - <partition>
    Given the principal "buyer-001" owns media buy "mb-001" with <buy_state>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # uc019_currency_and_budget: pure structural constraint (no BR-RULE); validated against the pinned schema
    # THE INVALID ROWS NAME CONFIGURATION_ERROR, by the ruling recorded under
    # T-UC-019-boundary-revision: a value in the SELLER's store that the pinned response
    # schema refuses is never published, and the refusal is the pin's code for a seller-side
    # defect the buyer cannot fix. They used to name SCHEMA_VIOLATION, which is not in
    # enums/error-code.json at the pin.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json

    Examples: Valid partitions
      | partition       | buy_state                                              | expected_outcome                                                          |
      | usd_typical     | currency "USD" and total_budget 10000                  | the media buy "mb-001" should expose currency "USD" and total_budget 10000 |
      | eur_currency    | currency "EUR" and total_budget 5000.50                | the media buy "mb-001" should expose currency "EUR" and total_budget 5000.5 |
      | zero_budget     | currency "USD" and total_budget 0                      | the media buy "mb-001" should expose currency "USD" and total_budget 0    |

    Examples: Invalid partitions
      | partition             | buy_state                                | expected_outcome                                                                 |
      | lowercase_currency    | currency "usd" and total_budget 10000    | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | wrong_length_currency | currency "USDX" and total_budget 10000   | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | negative_budget       | currency "USD" and total_budget -1       | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | missing_currency      | no currency field and total_budget 1000  | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | missing_budget        | currency "USD" and no total_budget field | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |

  @T-UC-019-boundary-currency-budget @boundary @currency @schema-v3.1
  Scenario Outline: media_buy currency + total_budget boundary - <boundary_point>
    Given the principal "buyer-001" owns media buy "mb-001" with <buy_state>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And <expected_outcome>
    # uc019_currency_and_budget: boundary values from constraint YAML; invalid rows refuse
    # CONFIGURATION_ERROR for the reason stated on the partition outline above.

    Examples: Boundary values
      | boundary_point                               | buy_state                             | expected_outcome                                                                 |
      | currency='USD', total_budget=0 (lower bound) | currency "USD" and total_budget 0     | the media buy "mb-001" should expose currency "USD" and total_budget 0           |
      | currency='USD', total_budget=-0.01           | currency "USD" and total_budget -0.01 | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | currency='US' (2 chars)                      | currency "US" and total_budget 100    | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | currency='USDD' (4 chars)                    | currency "USDD" and total_budget 100  | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |
      | currency='USD' (3 uppercase chars)           | currency "USD" and total_budget 100   | the media buy "mb-001" should expose currency "USD" and total_budget 100         |
      | currency='Usd' (mixed case)                  | currency "Usd" and total_budget 100   | the request should be refused for "mb-001" with error code "CONFIGURATION_ERROR" |

  @T-UC-019-sandbox-happy @invariant @br-rule-209 @sandbox
  Scenario: Sandbox account get_media_buys returns simulated results with sandbox flag
    Given the principal "buyer-001" owns media buy "mb-001"
    And the request targets a sandbox account
    When the Buyer Agent sends a get_media_buys request
    Then the response is compliant with the get_media_buys spec
    And the response should contain "media_buys" array
    And the response should include sandbox equals true
    # BR-RULE-209 INV-1: inputs validated same as production
    # BR-RULE-209 INV-2: real ad platform calls suppressed
    # BR-RULE-209 INV-4: response includes sandbox: true

  @T-UC-019-sandbox-production @invariant @br-rule-209 @sandbox
  Scenario: Production account get_media_buys response does not include sandbox flag
    Given the principal "buyer-001" owns media buy "mb-001"
    And the request targets a production account
    When the Buyer Agent sends a get_media_buys request
    Then the response is compliant with the get_media_buys spec
    And the response should contain "media_buys" array
    And the response should not include a sandbox field
    # BR-RULE-209 INV-5: production account -> sandbox absent

  @T-UC-019-sandbox-validation @invariant @br-rule-209 @sandbox
  Scenario: Sandbox account with invalid request returns real validation error
    Given the request targets a sandbox account
    When the Buyer Agent sends a get_media_buys request with invalid status filter
    Then the error is compliant with the AdCP error spec
    And the error code should be "INVALID_REQUEST"
    And the error should be a real validation error, not simulated
    And the error should include a suggestion for how to fix the issue
    # BR-RULE-209 INV-7: sandbox validation errors are real
    # POST-F3: suggestion field present
    #
    # NAMES the code rather than saying "a validation error" and letting a shared step
    # pick one. The step it used to route to hardcoded VALIDATION_ERROR; the pinned split
    # puts this vector on the OTHER side. The When sends status_filter=["invalid_status"],
    # a value outside the MediaBuyStatus enum -- INVALID_REQUEST is "malformed, missing
    # required fields, or violates SCHEMA CONSTRAINTS", while VALIDATION_ERROR is "invalid
    # field values or violates business rules BEYOND schema validation". An out-of-enum
    # member is the first. The invariant this scenario actually grades is INV-7 (the
    # sandbox error is REAL, not simulated), which the following two steps carry; the
    # code was incidental to it and is now stated instead of guessed.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/error-code.json pointer=/enumDescriptions (code enum + descriptions)

  @T-UC-019-boundary-sandbox @boundary @sandbox @br-rule-209
  Scenario Outline: sandbox response semantics boundary - <boundary_point>
    Given the principal "buyer-001" owns media buy "mb-001"
    And the request <account_kind>
    When the Buyer Agent sends a get_media_buys request
    Then the response is compliant with the get_media_buys spec
    And the response should contain "media_buys" array
    And the response <sandbox_assertion>
    # BR-RULE-209 BVA: canonical sandbox echo placements from sandbox_response_semantics.yaml

    Examples: Boundary values
      | boundary_point                                          | account_kind                            | sandbox_assertion                          |
      | sandbox: true in response (sandbox account)             | targets a sandbox account               | should include sandbox equals true         |
      | sandbox absent in response (production account)         | targets a production account            | should not include a sandbox field         |
      | sandbox: false in response (explicit production)        | targets an explicit production account  | should include sandbox equals false        |

  # AdCP 3.1.1 core/error.json: the error-code vocabulary is OPEN — error.code is a wire-typed
  # string, the published enum is documentary, and a receiver decodes an unknown code by reading
  # error.recovery. INTERNAL_ERROR is absent from the enum but IS emittable, and since the code
  # rewriters were deleted it reaches the buyer as itself rather than being collapsed to
  # SERVICE_UNAVAILABLE.
  @T-UC-019-boundary-targeting-overlay @boundary @targeting_overlay @br-rule-294 @schema-v3.1
  Scenario Outline: targeting_overlay rehydration boundary - two corrupt packages containing <value>
    # Both package positions are graded, independent of database return order.
    # Clean and legacy-key boundaries are covered by partition-targeting-rehydration;
    # INV-6 covers corruption beside a healthy buy in the same listing.
    Given the principal "buyer-001" owns media buy "mb-001" with packages "pkg-001" and "pkg-0010"
    And package "pkg-001" package_config key targeting_overlay holds the JSON value <value>
    And package "pkg-0010" package_config key targeting_overlay holds the JSON value <value>
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the package "pkg-001" wire field targeting_overlay should be null or absent
    And the package "pkg-0010" wire field targeting_overlay should be null or absent
    And response.errors[] should carry exactly 2 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    And the persisted-value advisory for field targeting_overlay should identify media buy "mb-001" package "pkg-001"
    And the persisted-value advisory for field targeting_overlay should identify media buy "mb-001" package "pkg-0010"

    Examples:
      | value                |
      | "not a dict"         |
      | ["not", "a", "dict"] |

  @T-UC-019-storyboard-post-create-status-poll @storyboard-v3.1 @v3-1 @post-create-poll
  Scenario: get_media_buys called immediately after create_media_buy resolves the freshly-created buy by media_buy_id
    Given the buyer captured a media_buy_id from a successful create_media_buy response
    When the Buyer Agent calls get_media_buys with that media_buy_id under the same account
    Then the response is compliant with the get_media_buys spec
    And the media_buys array should include the freshly-created buy
    And the included entry should expose the same media_buy_id and status "pending_creatives"
    # media-buy/index.yaml create_buy / check_buy_status step: after the buyer
    # captures media_buy_id from create_media_buy, the buyer calls get_media_buys
    # to confirm the buy is queryable and observe its initial status. This anchors
    # the synchronous post-create poll pattern -- the buy MUST be findable by
    # media_buy_id immediately on the same account; sellers that have eventual
    # consistency without a documented retry contract fail.
    # media-buy: post-create get_media_buys must resolve the freshly-created buy synchronously
    # @source repo=adcp ref=v3.2.14 path=static/compliance/source/protocols/media-buy/index.yaml phase=create_buy step=check_buy_status

  @T-UC-019-manual-approval-keeps-creative-deadline @hand-edited @post-create-poll @creative_deadline @schema-v3.1
  Scenario: a manually approved buy reports the creative_deadline its ad server set
    Given the tenant requires manual approval
    And the ad server reports creative_deadline "2026-12-01T17:00:00Z" on the orders it creates
    And the buyer's create_media_buy request was parked for a human decision
    And the publisher approved the parked buy
    When the Buyer Agent calls get_media_buys for the approved buy
    Then the response is compliant with the get_media_buys spec
    And the approved buy's creative_deadline should equal "2026-12-01T17:00:00Z"
    # HAND-EDITED: authored locally, not rendered from adcp-req.
    #
    # get-media-buys-response.json declares an optional buy-level creative_deadline
    # ("ISO 8601 timestamp for creative upload deadline"), and create-media-buy-response.json
    # carries the deadline the seller sets when it creates the order. Under manual approval
    # the create parks the buy without calling the ad server; the order is created by the
    # operator's approval (execute_approved_media_buy), so that is where the ad server's
    # deadline has to be kept. The other creative_deadline scenarios in this file seed the
    # column directly and cannot see a path that drops it.
    #
    # The ad server is the one patched system. The create crosses the scenario's transport,
    # the approval runs the production approval call (the admin routes' call, which has no
    # transport of its own), and the read crosses the transport again. On e2e_rest the
    # approval runs in the test process against the live server's database, so the read is
    # served by the deployed server from the row the approval wrote.
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/get-media-buys-response.json pointer=/properties/media_buys/items/properties/creative_deadline
    # @source repo=adcp ref=v3.2.7 path=static/schemas/source/media-buy/create-media-buy-response.json pointer=/oneOf/0/properties/creative_deadline

  @T-UC-019-confirmed-at-null-survives-exclude-none @hand-edited @BR-RULE-150 @schema-v3.1
  Scenario Outline: A buy that was never confirmed still carries confirmed_at as null
    Given the principal "buyer-001" owns media buy "mb-001" with persisted status "<persisted>"
    And media buy "mb-001" has start_date "2026-03-01" and end_date "2026-03-31"
    And today is "2026-03-15"
    When the Buyer Agent sends a get_media_buys request for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buys spec
    And the media buy "mb-001" confirmed_at should be null on the wire
    # HAND-EDITED (#1900): authored locally, not rendered from adcp-req. The marker is
    # load-bearing — compile_bdd's merge classifies a LEGACY-only scenario without one
    # as LEGACY-DELETE, and an Examples row added to an UPSTREAM scenario is replaced
    # wholesale by the EXAMPLES-ONLY bucket. So this obligation can only be graded
    # locally as its own marked scenario.
    #
    # Why it exists: confirmed_at is required-and-nullable on the pinned item schema,
    # and the library base serializes with exclude_none=True. Every other confirmed_at
    # scenario seeds a NON-null value, so the key survives there on its own merit and
    # the retention path is never exercised. These buys reach the buyer with the column
    # still NULL, which is exactly where a dropped key produces an item that fails
    # item-level validation.
    #
    # The seeds are the statuses OUTSIDE _SELLER_COMMITTED_STATUSES (models.py) that
    # get_media_buys publishes: rejected is INV-7's terminal pass-through, draft and
    # pending_approval are INV-8's pre-serving states. canceled is deliberately NOT
    # here — it IS a committed status, so its confirmed_at is legitimately stamped, and
    # seeding it would assert a premise production correctly refuses.

    Examples:
      | persisted        |
      | rejected         |
      | draft            |
      | pending_approval |
