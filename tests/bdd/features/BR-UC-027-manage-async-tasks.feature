# Seller task lifecycle. The original scenario identifiers are stable across transports.
# list_tasks and get_task_status follow the pinned AdCP 3.2.7 protocol request and
# response schemas. complete_task is a local extension with required terminal status.
# Only media-buy workflows are stored here. A different protocol is a valid empty filter.
# The six dated fixtures repeat in creation order: submitted, working, input-required,
# completed, failed, rejected. Selections and task_ids arrays use zero-based fixture
# positions. A numeric task_ids value requests that many IDs, only the first owned.
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/protocol/list-tasks-request.json
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/protocol/list-tasks-response.json
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/protocol/get-task-status-request.json
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/protocol/get-task-status-response.json
Feature: BR-UC-027 Manage Async Tasks
  A buyer lists, inspects and completes its own workflow tasks.

  @T-UC-027-main-mcp @main-flow @list-tasks @happy-path @post-s1 @post-s4 @post-s6
  Scenario: Default order, task summaries and context echo
    Given the buyer’s dated workflow task count is 51
    When the buyer calls list_tasks with {}
    Then the task page matches all in created_at desc order

  @T-UC-027-main-rest @main-flow @list-tasks @happy-path @post-s1
  Scenario: List response excludes another buyer’s task from the page and total
    Given the buyer’s dated workflow task count is 1
    When the buyer calls list_tasks with {}
    Then the task page matches all in created_at desc order

  @T-UC-027-main-filtered @main-flow @list-tasks @happy-path @post-s1
  Scenario: Filter by submitted status
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"status":"submitted"}}
    Then the task page matches [0] in created_at desc order

  @T-UC-027-main-multi-filter @main-flow @list-tasks @happy-path @post-s1
  Scenario: Intersect protocol with a union of statuses
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"protocol":"media-buy","statuses":["submitted","working"]}}
    Then the task page matches [0,1] in created_at desc order

  @T-UC-027-main-date-range @main-flow @list-tasks @happy-path @post-s1
  Scenario: Select tasks strictly inside a creation window
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"created_after":"2026-01-14T16:00:00Z","created_before":"2026-01-14T20:00:00Z"}}
    Then the task page matches [2,3] in created_at desc order

  @T-UC-027-main-task-ids @main-flow @list-tasks @happy-path @post-s1
  Scenario: Select two specific task IDs
    Given the buyer’s dated workflow task count is 3
    When the buyer calls list_tasks with {"filters":{"task_ids":[0,2]}}
    Then the task page matches [0,2] in created_at desc order

  @T-UC-027-main-context-search @main-flow @list-tasks @happy-path @post-s1
  Scenario: Search application context with a literal underscore
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"context_contains":"nike_q1"}}
    Then the task page matches [1] in created_at desc order

  @T-UC-027-main-sorted @main-flow @list-tasks @happy-path @post-s1
  Scenario: Sort by last update, including late completions
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"sort":{"field":"updated_at","direction":"asc"}}
    Then the task page matches all in updated_at asc order

  @T-UC-027-main-pagination @main-flow @list-tasks @happy-path @post-s6
  Scenario: First page reports the full matching total
    Given the buyer’s dated workflow task count is 75
    When the buyer calls list_tasks with {"pagination":{"max_results":20}}
    Then the task page matches all in created_at desc order

  @T-UC-027-main-pagination-next @main-flow @list-tasks @happy-path @post-s6
  Scenario: Follow a cursor without repeating or skipping tasks
    Given the buyer’s dated workflow task count is 75
    When the buyer calls list_tasks with {"pagination":{"max_results":20}}
    And the buyer follows the returned task cursor
    Then the task page matches all in created_at desc order

  @T-UC-027-main-empty @main-flow @list-tasks @happy-path @post-s1
  Scenario: Empty list has zero counts and no cursor
    Given the buyer’s dated workflow task count is 0
    When the buyer calls list_tasks with {}
    Then the task page matches all in created_at desc order

  @T-UC-027-main-include-history @main-flow @list-tasks @happy-path @post-s1
  Scenario: Request task history and read the selected task’s exchanges
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"include_history":true}
    Then the task page matches all in created_at desc order
    When the buyer polls the first listed task with history
    Then the selected task history contains its stored request

  @T-UC-027-ext-a-get @extension @ext-a @get-task @happy-path @post-s2 @post-s4
  Scenario: Read an active task by ID
    Given the target workflow step is in_progress
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded working task

  @T-UC-027-ext-a-progress @extension @ext-a @get-task @happy-path @post-s2
  Scenario: A working task without measured progress reports no invented percentage
    Given the target workflow step is in_progress
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded working task
    And the poll omits progress

  @T-UC-027-ext-a-failed @extension @ext-a @get-task @happy-path @post-s2
  Scenario: Read the recorded failure message
    Given the target workflow step is failed
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded failed task

  @T-UC-027-ext-a-history @extension @ext-a @get-task @happy-path @post-s2
  Scenario: Read both exchanges of a completed task
    Given the target workflow step is completed
    When the buyer polls get_task_status with {"include_history":true}
    Then the poll returns the seeded completed task

  @T-UC-027-ext-a-objects @extension @ext-a @get-task @happy-path @post-s2
  Scenario: Internal object mappings stay outside the status document
    Given the target workflow step is completed
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded completed task
    And the poll omits associated_objects

  @T-UC-027-ext-b-completed @extension @ext-b @complete-task @happy-path @post-s3 @post-s5
  Scenario: Complete a pending task
    Given the target workflow step is pending
    When the buyer submits complete_task with {"status":"completed"}
    Then the task transition to completed is persisted and audited

  @T-UC-027-ext-b-failed @extension @ext-b @complete-task @happy-path @post-s3 @post-s5
  Scenario: Fail a working task with a supplied error
    Given the target workflow step is in_progress
    When the buyer submits complete_task with {"status":"failed","error_message":"Manual intervention failed"}
    Then the task transition to failed is persisted and audited

  @T-UC-027-ext-b-requires-approval @extension @ext-b @complete-task @happy-path @post-s3
  Scenario: Complete a task awaiting approval
    Given the target workflow step is requires_approval
    When the buyer submits complete_task with {"status":"completed"}
    Then the task transition to completed is persisted and audited

  @T-UC-027-ext-b-default-status @extension @ext-b @complete-task @error @post-f1
  Scenario: Completion requires an explicit status
    Given the target workflow step is pending
    When the buyer submits complete_task with {}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-b-response-data @extension @ext-b @complete-task @happy-path @post-s3
  Scenario: Persist a custom completion response
    Given the target workflow step is pending
    When the buyer submits complete_task with {"status":"completed","response_data":{"approval_notes":"Approved by finance"}}
    Then the task transition to completed is persisted and audited

  @T-UC-027-ext-b-failed-default-msg @extension @ext-b @complete-task @happy-path @post-s3
  Scenario: Use the default failure message
    Given the target workflow step is pending
    When the buyer submits complete_task with {"status":"failed"}
    Then the task transition to failed is persisted and audited

  @T-UC-027-ext-c-get @extension @ext-c @error @post-f1 @post-f2 @post-f3 @post-f4
  Scenario: Cannot poll an absent task
    Given the target workflow step is missing
    When the buyer polls get_task_status with {}
    Then the task request is refused with REFERENCE_NOT_FOUND

  @T-UC-027-ext-c-complete @extension @ext-c @error @post-f1 @post-f2 @post-f4
  Scenario: Cannot complete an absent task
    Given the target workflow step is missing
    When the buyer submits complete_task with {"status":"completed"}
    Then the task request is refused with REFERENCE_NOT_FOUND

  @T-UC-027-ext-c-other-tenant @extension @ext-c @error @post-f1 @post-f2 @post-f4
  Scenario: Cannot distinguish another tenant’s task from an absent task
    Given the target workflow step is foreign
    When the buyer polls get_task_status with {}
    Then the task request is refused with REFERENCE_NOT_FOUND

  @T-UC-027-ext-d-completed @extension @ext-d @error @post-f1 @post-f2 @post-f3
  Scenario: Refuse to complete an already completed task
    Given the target workflow step is completed
    When the buyer submits complete_task with {"status":"completed"}
    Then the task request is refused with CONFLICT

  @T-UC-027-ext-d-failed @extension @ext-d @error @post-f1 @post-f2
  Scenario: Refuse to complete an already failed task
    Given the target workflow step is failed
    When the buyer submits complete_task with {"status":"completed"}
    Then the task request is refused with CONFLICT

  @T-UC-027-ext-e-non-terminal @extension @ext-e @error @post-f1 @post-f2 @post-f3
  Scenario: Refuse completion status pending
    Given the target workflow step is pending
    When the buyer submits complete_task with {"status":"pending"}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-e-canceled @extension @ext-e @error @post-f1 @post-f2
  Scenario: Refuse completion status canceled
    Given the target workflow step is pending
    When the buyer submits complete_task with {"status":"canceled"}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-e-unknown @extension @ext-e @error @post-f1 @post-f2
  Scenario: Refuse completion status approved
    Given the target workflow step is pending
    When the buyer submits complete_task with {"status":"approved"}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-f-list @extension @ext-f @error @post-f1 @post-f2 @post-f3
  Scenario: Listing requires authentication
    Given the buyer’s dated workflow task count is 6
    And the Buyer has no authentication credentials
    When the buyer calls list_tasks with {}
    Then the task request is refused with AUTH_MISSING

  @T-UC-027-ext-f-get @extension @ext-f @error @post-f1 @post-f2 @post-f3
  Scenario: Polling requires authentication
    Given the target workflow step is pending
    And the Buyer has no authentication credentials
    When the buyer polls get_task_status with {}
    Then the task request is refused with AUTH_MISSING

  @T-UC-027-ext-f-complete @extension @ext-f @error @post-f1 @post-f2 @post-f3
  Scenario: Completion requires authentication
    Given the target workflow step is pending
    And the Buyer has no authentication credentials
    When the buyer submits complete_task with {"status":"completed"}
    Then the task request is refused with AUTH_MISSING

  @T-UC-027-partition-lifecycle @partition @completion_lifecycle
  Scenario Outline: Completion lifecycle — <state> with <input>
    Given the target workflow step is <state>
    When the buyer submits complete_task with <input>
    Then <outcome>

    Examples:
      | state             | input                  | outcome                                                   |
      | pending           | {"status":"completed"} | the task transition to completed is persisted and audited |
      | in_progress       | {"status":"completed"} | the task transition to completed is persisted and audited |
      | requires_approval | {"status":"completed"} | the task transition to completed is persisted and audited |
      | completed         | {"status":"completed"} | the task request is refused with CONFLICT                 |
      | failed            | {"status":"completed"} | the task request is refused with CONFLICT                 |
      | missing           | {"status":"completed"} | the task request is refused with REFERENCE_NOT_FOUND      |

  @T-UC-027-partition-status @partition @completion_status
  Scenario Outline: Completion status validation — <state> with <input>
    Given the target workflow step is <state>
    When the buyer submits complete_task with <input>
    Then <outcome>

    Examples:
      | state   | input                  | outcome                                                   |
      | pending | {"status":"completed"} | the task transition to completed is persisted and audited |
      | pending | {"status":"failed"}    | the task transition to failed is persisted and audited    |
      | pending | {}                     | the task request is refused with INVALID_REQUEST          |
      | pending | {"status":"pending"}   | the task request is refused with INVALID_REQUEST          |
      | pending | {"status":"canceled"}  | the task request is refused with INVALID_REQUEST          |
      | pending | {"status":"approved"}  | the task request is refused with INVALID_REQUEST          |

  @T-UC-027-partition-filtering @partition @list_filtering
  Scenario Outline: Filter combinations — <input>
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with <input>
    Then <outcome>

    Examples:
      | input                                                                                        | outcome                                              |
      | {}                                                                                           | the task page matches all in created_at desc order   |
      | {"filters":{"status":"submitted"}}                                                           | the task page matches [0] in created_at desc order   |
      | {"filters":{"statuses":["submitted","working"]}}                                             | the task page matches [0,1] in created_at desc order |
      | {"filters":{"created_after":"2026-01-14T16:00:00Z","created_before":"2026-01-14T20:00:00Z"}} | the task page matches [2,3] in created_at desc order |
      | {"filters":{"task_ids":[0,1]}}                                                               | the task page matches [0,1] in created_at desc order |
      | {"filters":{"context_contains":"nike_q1"}}                                                   | the task page matches [1] in created_at desc order   |
      | {"filters":{"protocol":"media-buy","statuses":["submitted","failed"]}}                       | the task page matches [0,4] in created_at desc order |
      | {"filters":{"protocol":"media-buy"}}                                                         | the task page matches all in created_at desc order   |
      | {"filters":{"statuses":[]}}                                                                  | the task request is refused with INVALID_REQUEST     |
      | {"filters":{"task_ids":101}}                                                                 | the task request is refused with INVALID_REQUEST     |
      | {"filters":{"created_after":"2025/01/01"}}                                                   | the task request is refused with INVALID_REQUEST     |
      | {"filters":{"status":"nonexistent_status"}}                                                  | the task request is refused with INVALID_REQUEST     |

  @T-UC-027-partition-sort @partition @sort_validation
  Scenario Outline: Sort options — <input>
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with <input>
    Then <outcome>

    Examples:
      | input                                                   | outcome                                            |
      | {}                                                      | the task page matches all in created_at desc order |
      | {"sort":{"field":"created_at","direction":"asc"}}       | the task page matches all in created_at asc order  |
      | {"sort":{"field":"updated_at","direction":"desc"}}      | the task page matches all in updated_at desc order |
      | {"sort":{"field":"status","direction":"asc"}}           | the task page matches all in status asc order      |
      | {"sort":{"field":"task_type","direction":"asc"}}        | the task page matches all in task_type asc order   |
      | {"sort":{"field":"protocol","direction":"desc"}}        | the task page matches all in protocol desc order   |
      | {"sort":{"field":"priority","direction":"asc"}}         | the task request is refused with INVALID_REQUEST   |
      | {"sort":{"field":"created_at","direction":"ascending"}} | the task request is refused with INVALID_REQUEST   |

  @T-UC-027-partition-audit @partition @audit_logging
  Scenario Outline: Audit only authenticated, accepted changes — <state> with <input>
    Given the target workflow step is <state>
    When the buyer submits complete_task with <input>
    Then <outcome>

    Examples:
      | state             | input                  | outcome                                                   |
      | requires_approval | {"status":"completed"} | the task transition to completed is persisted and audited |
      | in_progress       | {"status":"failed"}    | the task transition to failed is persisted and audited    |
      | pending           | {"status":"canceled"}  | the task request is refused with INVALID_REQUEST          |

  @T-UC-027-partition-summary @partition @summary_construction
  Scenario Outline: Summary agrees with the returned page — <input>
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with <input>
    Then <outcome>

    Examples:
      | input                                              | outcome                                            |
      | {}                                                 | the task page matches all in created_at desc order |
      | {"filters":{"status":"canceled"}}                  | the task page matches [] in created_at desc order  |
      | {"filters":{"status":"submitted"}}                 | the task page matches [0] in created_at desc order |
      | {"sort":{"field":"updated_at","direction":"desc"}} | the task page matches all in updated_at desc order |
      | {"pagination":{"max_results":50}}                  | the task page matches all in created_at desc order |
      | {"pagination":{"max_results":1}}                   | the task page matches all in created_at desc order |

  @T-UC-027-boundary-lifecycle @boundary @completion_lifecycle
  Scenario Outline: Terminal and ownership boundaries — <state> with <input>
    Given the target workflow step is <state>
    When the buyer submits complete_task with <input>
    Then <outcome>

    Examples:
      | state             | input               | outcome                                                |
      | pending           | {"status":"failed"} | the task transition to failed is persisted and audited |
      | in_progress       | {"status":"failed"} | the task transition to failed is persisted and audited |
      | requires_approval | {"status":"failed"} | the task transition to failed is persisted and audited |
      | completed         | {"status":"failed"} | the task request is refused with CONFLICT              |
      | failed            | {"status":"failed"} | the task request is refused with CONFLICT              |
      | missing           | {"status":"failed"} | the task request is refused with REFERENCE_NOT_FOUND   |
      | sibling           | {"status":"failed"} | the task request is refused with REFERENCE_NOT_FOUND   |

  @T-UC-027-boundary-status @boundary @completion_status
  Scenario Outline: Completion input boundaries — <state> with <input>
    Given the target workflow step is <state>
    When the buyer submits complete_task with <input>
    Then <outcome>

    Examples:
      | state       | input                  | outcome                                                   |
      | in_progress | {"status":"completed"} | the task transition to completed is persisted and audited |
      | in_progress | {"status":"failed"}    | the task transition to failed is persisted and audited    |
      | in_progress | {}                     | the task request is refused with INVALID_REQUEST          |
      | in_progress | {"status":"pending"}   | the task request is refused with INVALID_REQUEST          |
      | in_progress | {"status":"canceled"}  | the task request is refused with INVALID_REQUEST          |
      | in_progress | {"status":"approved"}  | the task request is refused with INVALID_REQUEST          |
      | pending     | {"status":""}          | the task request is refused with INVALID_REQUEST          |

  @T-UC-027-boundary-filtering @boundary @list_filtering
  Scenario Outline: Filter boundaries — <input>
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with <input>
    Then <outcome>

    Examples:
      | input                                                                                                | outcome                                                |
      | {}                                                                                                   | the task page matches all in created_at desc order     |
      | {"filters":{}}                                                                                       | the task page matches all in created_at desc order     |
      | {"filters":{"status":"submitted"}}                                                                   | the task page matches [0] in created_at desc order     |
      | {"filters":{"statuses":["submitted"]}}                                                               | the task page matches [0] in created_at desc order     |
      | {"filters":{"statuses":[]}}                                                                          | the task request is refused with INVALID_REQUEST       |
      | {"filters":{"task_ids":100}}                                                                         | the task page matches [0] in created_at desc order     |
      | {"filters":{"task_ids":101}}                                                                         | the task request is refused with INVALID_REQUEST       |
      | {"filters":{"created_after":"2026-01-14T19:00:00Z"}}                                                 | the task page matches [4,5] in created_at desc order   |
      | {"filters":{"created_after":"2025/01/01"}}                                                           | the task request is refused with INVALID_REQUEST       |
      | {"filters":{"protocol":"media-buy","statuses":["submitted"],"created_after":"2026-01-14T13:00:00Z"}} | the task page matches [0] in created_at desc order     |

  @T-UC-027-boundary-sort @boundary @sort_validation
  Scenario Outline: Sort boundaries — <input>
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with <input>
    Then <outcome>

    Examples:
      | input                                                   | outcome                                            |
      | {}                                                      | the task page matches all in created_at desc order |
      | {"sort":{"field":"created_at","direction":"asc"}}       | the task page matches all in created_at asc order  |
      | {"sort":{"field":"protocol","direction":"desc"}}        | the task page matches all in protocol desc order   |
      | {"sort":{"field":"priority","direction":"asc"}}         | the task request is refused with INVALID_REQUEST   |
      | {"sort":{"field":"created_at","direction":"ascending"}} | the task request is refused with INVALID_REQUEST   |
      | {"sort":{"field":"created_at","direction":"desc"}}      | the task page matches all in created_at desc order |

  @T-UC-027-boundary-audit @boundary @audit_logging
  Scenario Outline: Completion audit boundaries — <state> with <input>
    Given the target workflow step is <state>
    When the buyer submits complete_task with <input>
    Then <outcome>

    Examples:
      | state             | input                  | outcome                                                   |
      | pending           | {"status":"completed"} | the task transition to completed is persisted and audited |
      | requires_approval | {"status":"failed"}    | the task transition to failed is persisted and audited    |
      | missing           | {"status":"completed"} | the task request is refused with REFERENCE_NOT_FOUND      |
      | sibling           | {"status":"completed"} | the task request is refused with REFERENCE_NOT_FOUND      |

  @T-UC-027-boundary-summary @boundary @summary_construction
  Scenario Outline: Summary boundaries — <input>
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with <input>
    Then <outcome>

    Examples:
      | input                              | outcome                                            |
      | {"filters":{"protocol":"signals"}} | the task page matches [] in created_at desc order  |
      | {"pagination":{"max_results":6}}   | the task page matches all in created_at desc order |
      | {"pagination":{"max_results":5}}   | the task page matches all in created_at desc order |
      | {"pagination":{"max_results":100}} | the task page matches all in created_at desc order |
      | {"pagination":{"max_results":0}}   | the task request is refused with INVALID_REQUEST   |
      | {"pagination":{"max_results":101}} | the task request is refused with INVALID_REQUEST   |

  @T-UC-027-inv-203-1-holds @invariant @BR-RULE-203
  Scenario: BR-RULE-203 — resolve a working task
    Given the target workflow step is in_progress
    When the buyer submits complete_task with {"status":"completed"}
    Then the task transition to completed is persisted and audited

  @T-UC-027-inv-203-2-violated @invariant @BR-RULE-203 @error
  Scenario: BR-RULE-203 — a completed task cannot be failed
    Given the target workflow step is completed
    When the buyer submits complete_task with {"status":"failed"}
    Then the task request is refused with CONFLICT

  @T-UC-027-inv-203-3-violated @invariant @BR-RULE-203 @error
  Scenario: BR-RULE-203 — a missing step cannot be failed
    Given the target workflow step is missing
    When the buyer submits complete_task with {"status":"failed"}
    Then the task request is refused with REFERENCE_NOT_FOUND

  @T-UC-027-inv-203-4-holds @invariant @BR-RULE-203
  Scenario: BR-RULE-203 — completed_at agrees with the stored time
    Given the target workflow step is pending
    When the buyer submits complete_task with {"status":"completed"}
    Then the task transition to completed is persisted and audited

  @T-UC-027-inv-204-1-holds @invariant @BR-RULE-204
  Scenario: BR-RULE-204 — explicit failure is accepted
    Given the target workflow step is pending
    When the buyer submits complete_task with {"status":"failed"}
    Then the task transition to failed is persisted and audited

  @T-UC-027-inv-204-2-holds @invariant @BR-RULE-204
  Scenario: BR-RULE-204 — no implicit completion for an omitted status
    Given the target workflow step is in_progress
    When the buyer submits complete_task with {}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-inv-204-3-violated @invariant @BR-RULE-204 @error
  Scenario: BR-RULE-204 — validate before looking up the task
    Given the target workflow step is missing
    When the buyer submits complete_task with {"status":"rejected"}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-inv-205-1-holds @invariant @BR-RULE-205
  Scenario: BR-RULE-205 — unfiltered list returns all owned tasks
    Given the buyer’s dated workflow task count is 10
    When the buyer calls list_tasks with {}
    Then the task page matches all in created_at desc order

  @T-UC-027-inv-205-2-violated @invariant @BR-RULE-205 @error
  Scenario: BR-RULE-205 — empty protocols are invalid
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"protocols":[]}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-inv-205-3-violated @invariant @BR-RULE-205 @error
  Scenario: BR-RULE-205 — the task ID limit is 100
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"task_ids":101}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-inv-205-4-holds @invariant @BR-RULE-205
  Scenario: BR-RULE-205 — protocol and status both apply
    Given the buyer’s dated workflow task count is 15
    When the buyer calls list_tasks with {"filters":{"protocol":"media-buy","status":"submitted"}}
    Then the task page matches [0,6,12] in created_at desc order

  @T-UC-027-inv-205-5-violated @invariant @BR-RULE-205 @error
  Scenario: BR-RULE-205 — invalid update timestamp
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"updated_after":"not-a-date"}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-inv-206-1-holds @invariant @BR-RULE-206
  Scenario: BR-RULE-206 — default sort is newest first
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {}
    Then the task page matches all in created_at desc order

  @T-UC-027-inv-206-2-holds @invariant @BR-RULE-206
  Scenario: BR-RULE-206 — sort by task type
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"sort":{"field":"task_type","direction":"asc"}}
    Then the task page matches all in task_type asc order

  @T-UC-027-inv-206-3-violated @invariant @BR-RULE-206 @error
  Scenario: BR-RULE-206 — reject an unknown sort field
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"sort":{"field":"name","direction":"asc"}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-inv-206-4-violated @invariant @BR-RULE-206 @error
  Scenario: BR-RULE-206 — reject an unknown direction
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"sort":{"field":"status","direction":"up"}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-inv-207-1-holds @invariant @BR-RULE-207
  Scenario: BR-RULE-207 — record the principal and both states
    Given the target workflow step is pending
    When the buyer submits complete_task with {"status":"completed"}
    Then the task transition to completed is persisted and audited

  @T-UC-027-inv-207-2-holds @invariant @BR-RULE-207
  Scenario: BR-RULE-207 — no success record on a refused task
    Given the target workflow step is missing
    When the buyer submits complete_task with {"status":"completed"}
    Then the task request is refused with REFERENCE_NOT_FOUND

  @T-UC-027-inv-207-3-holds @invariant @BR-RULE-207
  Scenario: BR-RULE-207 — record the principal on failure
    Given the target workflow step is in_progress
    When the buyer submits complete_task with {"status":"failed"}
    Then the task transition to failed is persisted and audited

  @T-UC-027-inv-207-4-holds @invariant @BR-RULE-207
  Scenario: BR-RULE-207 — no anonymous completion or audit attribution
    Given the target workflow step is requires_approval
    And the Buyer has no authentication credentials
    When the buyer submits complete_task with {"status":"completed"}
    Then the task request is refused with AUTH_MISSING

  @T-UC-027-inv-208-1-holds @invariant @BR-RULE-208
  Scenario: BR-RULE-208 — filtered query includes both breakdowns
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"protocol":"media-buy"}}
    Then the task page matches all in created_at desc order

  @T-UC-027-inv-208-2-holds @invariant @BR-RULE-208
  Scenario: BR-RULE-208 — no governance tasks means zero counts
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"protocol":"governance"}}
    Then the task page matches [] in created_at desc order

  @T-UC-027-inv-208-3-holds @invariant @BR-RULE-208
  Scenario: BR-RULE-208 — returned agrees with task count
    Given the buyer’s dated workflow task count is 8
    When the buyer calls list_tasks with {}
    Then the task page matches all in created_at desc order

  @T-UC-027-inv-208-4-holds @invariant @BR-RULE-208
  Scenario: BR-RULE-208 — returned is bounded by total
    Given the buyer’s dated workflow task count is 60
    When the buyer calls list_tasks with {"pagination":{"max_results":25}}
    Then the task page matches all in created_at desc order

  @T-UC-027-v31-list-filter-protocol @v3-1 @main-flow @list-tasks @happy-path @post-s1
  Scenario: Brand protocol is accepted but matches no seller task
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"protocol":"brand"}}
    Then the task page matches [] in created_at desc order

  @T-UC-027-v31-list-filter-protocols-multi @v3-1 @main-flow @list-tasks @happy-path @post-s1
  Scenario: Select a union of protocols
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"protocols":["media-buy","signals","governance"]}}
    Then the task page matches all in created_at desc order

  @T-UC-027-v31-list-sort-protocol @v3-1 @main-flow @list-tasks @happy-path @post-s1
  Scenario: Order tasks by protocol with stable ties
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"sort":{"field":"protocol","direction":"asc"}}
    Then the task page matches all in protocol asc order

  @T-UC-027-v31-get-include-result-completed @v3-1 @extension-a @get-task @happy-path @post-s2
  Scenario: Request the completed task result
    Given the target workflow step is completed
    When the buyer polls get_task_status with {"include_result":true}
    Then the poll returns the seeded completed task

  @T-UC-027-v31-get-include-result-default-omits @v3-1 @extension-a @get-task @happy-path @post-s2
  Scenario: Default poll omits the completed result
    Given the target workflow step is completed
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded completed task

  @T-UC-027-v31-get-response-protocol-required @v3-1 @extension-a @get-task @happy-path @post-s2
  Scenario: Status carries the required protocol
    Given the target workflow step is pending
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded submitted task

  @T-UC-027-v31-get-include-result-failed-omits @v3-1 @extension-a @get-task @happy-path @post-s2
  Scenario: Failure carries its message without a completed result
    Given the target workflow step is failed
    When the buyer polls get_task_status with {"include_result":true}
    Then the poll returns the seeded failed task

  @T-UC-027-v31-get-include-result-non-terminal-omits @v3-1 @extension-a @get-task @happy-path @post-s2
  Scenario Outline: Unfinished <state> task with include_result
    Given the target workflow step is <state>
    When the buyer polls get_task_status with {"include_result":true}
    Then the poll returns the seeded <status> task

    Examples:
      | state             | status         |
      | pending           | submitted      |
      | in_progress       | working        |
      | requires_approval | input-required |

  @T-UC-027-inv-298-2-violated @v3-1 @extension-a @get-task @sad-path
  Scenario: Status schema rejects an unknown protocol
    Given the target workflow step is completed
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded completed task
    And the status schema refuses the unknown protocol variant

  @T-UC-027-inv-298-3-violated @v3-1 @extension-a @get-task @sad-path
  Scenario: Status schema rejects a missing protocol
    Given the target workflow step is completed
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded completed task
    And the status schema refuses the missing protocol variant

  @T-UC-027-inv-298-4-violated @v3-1 @extension-a @get-task @sad-path
  Scenario: Status schema rejects a legacy protocol
    Given the target workflow step is completed
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded completed task
    And the status schema refuses the legacy protocol variant

  @T-UC-027-inv-298-5-holds @v3-1 @extension-a @get-task @list-tasks @happy-path
  Scenario: The same task has a list domain and a status protocol
    Given the buyer’s dated workflow task count is 1
    When the buyer calls list_tasks with {}
    Then the task page matches all in created_at desc order
    When the buyer polls the first listed task with history
    Then the poll returns the seeded submitted task
    And the selected task history contains its stored request

  @T-UC-027-inv-208-5-additional-protocols @v3-1 @main-flow @list-tasks @happy-path @post-s1
  Scenario: Breakdown counts only domains with matching tasks
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"protocols":["signals","creative","media-buy"]}}
    Then the task page matches all in created_at desc order

  @T-UC-027-inv-205-6-holds @v3-1 @main-flow @list-tasks @happy-path @post-s1
  Scenario Outline: Only known protocols can filter tasks
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"protocol":"<protocol>"}}
    Then <expected>

    Examples:
      | protocol  | expected                                          |
      | signals   | the task page matches [] in created_at desc order |
      | broadcast | the task request is refused with INVALID_REQUEST  |

  @T-UC-027-partition-get-response-protocol @v3-1 @partition @get_response_protocol
  Scenario Outline: Protocol identity on a working task — <mutation>
    Given the target workflow step is in_progress
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded working task
    And the status schema refuses the <mutation> protocol variant

    Examples:
      | mutation |
      | unknown  |
      | missing  |
      | legacy   |

  @T-UC-027-boundary-get-response-protocol @v3-1 @boundary @get_response_protocol
  Scenario Outline: Protocol identity on a completed task — <mutation>
    Given the target workflow step is completed
    When the buyer polls get_task_status with {}
    Then the poll returns the seeded completed task
    And the status schema refuses the <mutation> protocol variant

    Examples:
      | mutation |
      | unknown  |
      | missing  |
      | legacy   |

  @T-UC-027-ext-g-filter-value-invalid @extension @ext-g @error @post-f1 @post-f2 @post-f3
  Scenario: Reject invalid task query {"filters":{"status":"nonexistent_status"}}
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"status":"nonexistent_status"}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-g-filter-array-empty @extension @ext-g @error @post-f1 @post-f2 @post-f3
  Scenario: Reject invalid task query {"filters":{"statuses":[]}}
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"statuses":[]}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-g-filter-date-invalid-format @extension @ext-g @error @post-f1 @post-f2 @post-f3
  Scenario: Reject invalid task query {"filters":{"created_after":"2025/01/01"}}
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"created_after":"2025/01/01"}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-g-filter-task-ids-too-many @extension @ext-g @error @post-f1 @post-f2 @post-f3
  Scenario: Reject invalid task query {"filters":{"task_ids":101}}
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"task_ids":101}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-g-sort-field-invalid @extension @ext-g @error @post-f1 @post-f2 @post-f3
  Scenario: Reject invalid task query {"sort":{"field":"priority","direction":"asc"}}
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"sort":{"field":"priority","direction":"asc"}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-g-sort-direction-invalid @extension @ext-g @error @post-f1 @post-f2 @post-f3
  Scenario: Reject invalid task query {"sort":{"field":"created_at","direction":"ascending"}}
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"sort":{"field":"created_at","direction":"ascending"}}
    Then the task request is refused with INVALID_REQUEST

  @T-UC-027-ext-h-summary-inconsistent @extension @ext-h @post-s1
  Scenario: Reject a summary that disagrees with the task page
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"pagination":{"max_results":7}}
    Then the task page matches all in created_at desc order
    And the task list schema rejects inconsistent page counts

  @T-UC-027-local-update-window @list-tasks
  Scenario: A late completion counts in the update window
    Given the buyer’s dated workflow task count is 6
    When the buyer calls list_tasks with {"filters":{"updated_after":"2026-01-14T23:00:00Z","updated_before":"2026-01-15T00:00:00Z"}}
    Then the task page matches [3] in created_at desc order

  @T-UC-027-local-invalid-cursor @list-tasks @error
  Scenario Outline: Refuse a malformed cursor instead of repeating page one
    Given the buyer’s dated workflow task count is 1
    When the buyer calls list_tasks with {"pagination":{"cursor":"<cursor>"}}
    Then the task request is refused with INVALID_REQUEST

    Examples:
      | cursor                   |
      | wrong                    |
      | off:-1                   |
      | off:99999999999999999999 |
