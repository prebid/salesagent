# Written media-buy specification, Asynchronous Operations and Human-in-the-Loop,
# at the SDK-derived pin (source tag commit8d1d3244b2ef33e1aeb6cfc0d332dbd79125955e).
# Ownership authority: docs/building/by-layer/L1/security.mdx, Agent and Account Isolation.
# Seller review is submitted; input-required requests action from the buyer.
# Ordinary correlation is locally graded. The optional lifecycle controller is ungraded.
# Task webhooks: pinned L3/webhooks.mdx, Context echo (170) and When webhooks fire (176-178).
# universal/webhook-emission.yaml rule5; optional controller checks are ungraded.
Feature: Tasks preserve review intent, account ownership and notification lifecycle

  @T-UC-002-local-task-absent
  Scenario: An unknown task is refused under a valid selected account
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given a task identifier that is absent from the actual store
    When the buyer queries that absent task under its selected account
    Then the absent task is refused on the wire

  @T-UC-002-local-task-terminal-conflict
  Scenario: A completed caller-action task cannot be completed a second time
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given a genuine buyer-action task for the same buy asks a useful question
    When the buyer completes the genuine caller-action task
    Then the actual caller-action task is completed
    When the buyer repeats that completed caller action
    Then the completed action reports a conflict without another write

  @T-UC-002-local-task-creative-account
  Scenario Outline: A new creative review task is readable only under its creating account without a buy mapping
    Given a valid create_media_buy request
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's require-human policy
    When the buyer syncs a creative needing seller review under account A
    Then the actual creative was created for review
    When the buyer lists the new creative review tasks under account A
    Then the served task list identifies the real creative review without a buy mapping
    Given the same principal has a distinct authorized account B for creative task queries
    When the buyer reconciles the creative task under each selected account
    Then account B cannot <operation> the creative task while its account A controls succeed

    Examples:
      | operation |
      | read      |
      | list      |

  @T-UC-002-local-task-webhook-review
  Scenario: The initial submitted response is silent and later real completion notifies once
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's auto-approve policy
    When the buyer syncs a creative needing seller review under account A
    Then the actual creative was created for review
    Given the valid buy request assigns that actual approved creative
    And the actual request registers its task callback at the real receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Then no task callback is emitted for the initial submitted response
    When the publisher approves that actual pending workflow through the Admin UI
    Then exactly one completed callback identifies that actual task
    When the publisher approves that actual pending workflow through the Admin UI
    Then the completed task stays completed without another callback
    When the buyer replays its exact initial pending request after completion
    Then the same pending receipt is replayed without another booking or callback

  @T-UC-002-local-task-webhook-entrypoints
  Scenario Outline: Every real approval entry point completes the same buyer task without duplicate delivery
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's <approval_mode> policy
    When the buyer syncs a creative needing seller review under account A
    Then the actual creative was created for review
    Given the valid buy request assigns that actual <creative_status> creative
    And the actual request registers its task callback at the real receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When the publisher completes approval through the <entry_point> entry point
    Then that entry point completes the real task and sends exactly one callback

    Examples:
      | entry_point | approval_mode | creative_status |
      | media-buy   | auto-approve  | approved        |
      | creative    | require-human | pending_review  |

  @T-UC-002-local-task-webhook-completion
  Scenario: Real publisher completion delivers one task callback and task flags expose the actual exchanges
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's auto-approve policy
    When the buyer syncs a creative needing seller review under account A
    Then the actual creative was created for review
    Given the valid buy request assigns that actual approved creative
    And the actual request registers its task callback at the real receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When the publisher approves that actual pending workflow through the Admin UI
    Then exactly one completed callback identifies that actual task
    When the buyer polls the completed task with its result and history flags
    Then the real terminal task flags expose only the requested actual artifact and exchanges

  @T-UC-002-local-task-review-status
  Scenario: A real submitted create and a buyer-action task have distinct queryable statuses
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given a genuine buyer-action task for the same buy asks a useful question
    When the buyer polls and filters the returned review and buyer-action tasks
    Then task reads filters and sorting distinguish seller review from buyer action

  @T-UC-002-local-task-update-review-status
  Scenario: A real submitted update is seller review despite its legacy principal owner
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the seller requires human review for media-buy updates
    When the buyer submits a name change for the same actual buy
    Then the returned update task persists its submitted receipt despite its principal owner
    Given a genuine buyer-action task for the same buy asks a useful question
    When the buyer polls and filters the returned review and buyer-action tasks
    Then task reads filters and sorting distinguish seller review from buyer action

  @T-UC-002-local-task-account-isolation
  Scenario Outline: One principal cannot reconcile an account-A task under account B
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the same principal may act on a distinct second account
    When the second caller submits a create request
    Then the returned task is a persisted seller review without a committed-buy response
    When the buyer reconciles both actual task handles under account B
    Then account B cannot <operation> account A's task while both own-task controls succeed

    Examples:
      | operation |
      | read      |
      | list      |

  @T-UC-002-local-task-update-account-producer
  Scenario: An update cannot bind a new task to an account that does not own its buy
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the same principal may act on a distinct second account
    When the second caller submits a create request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the seller requires human review for media-buy updates
    When the principal submits an authorized update to account A's buy under account A
    Then the returned update task persists its submitted receipt despite its principal owner
    When the same principal attempts to update account A's buy under account B
    Then the update refuses the foreign-account buy without resource workflow or vendor effects

  @T-UC-002-local-task-owner-isolation
  Scenario Outline: Task ownership remains scoped to both tenant and principal
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given another <scope> caller has its own authorized account
    When the second caller submits a create request
    Then the returned task is a persisted seller review without a committed-buy response
    When both callers reconcile their own tasks and the second caller probes the first
    Then the second caller cannot <operation> the first caller's task and both own-task controls succeed

    Examples:
      | scope     | operation |
      | principal | read      |
      | principal | list      |
      | tenant    | read      |
      | tenant    | list      |

  @T-UC-002-local-task-explicit-account
  Scenario Outline: Task reconciliation requires an explicit selected account
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When the buyer attempts to <operation> the task with account <form>
    Then task reconciliation rejects the missing account before disclosing the task

    Examples:
      | operation | form    |
      | read      | omitted |
      | read      | null    |
      | list      | omitted |
      | list      | null    |

  @T-UC-002-local-task-completion-explicit-account
  Scenario Outline: Caller action completion requires an explicit account before writing
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given a genuine buyer-action task for the same buy asks a useful question
    When the buyer attempts to complete the caller-action task with account <form>
    Then task completion rejects the missing account without changing the caller-action task

    Examples:
      | form    |
      | omitted |
      | null    |

  @T-UC-002-local-task-completion-account-isolation
  Scenario: The selected account constrains caller-action completion even when the principal owns both accounts
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the same principal may act on a distinct second account
    When the second caller submits a create request
    Then the returned task is a persisted seller review without a committed-buy response
    Given each account has its own genuine caller-action task
    When the buyer reconciles both actual task handles under account B
    Then both actual account tasks are readable under their own selected account
    When the buyer completes the genuine caller-action task
    Then the actual caller-action task is completed
    When the buyer attempts to complete account A's caller-action task under account B
    Then the foreign-account caller-action task remains unchanged and is not found

  @T-UC-002-local-task-create-review-not-writable
  Scenario: A buyer can complete caller action but cannot close internal create review
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given a genuine buyer-action task for the same buy asks a useful question
    When the buyer completes the genuine caller-action task
    Then the actual caller-action task is completed
    When the buyer attempts to complete the internal seller-review task
    Then internal seller review rejects caller completion without changing its state

  @T-UC-002-local-task-processing-not-writable
  Scenario: A buyer cannot close the update producer's processing row before it asks for input
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the actual update producer's processing state has no submitted receipt
    When the buyer reads the processing update task
    Then the actual processing task is working and has no terminal result
    When the buyer attempts to complete the processing update task
    Then processing rejects caller completion without changing its state

  @T-UC-002-local-task-update-review-not-writable
  Scenario: A buyer cannot close internal update review despite its legacy principal owner
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the seller requires human review for media-buy updates
    When the buyer submits a name change for the same actual buy
    Then the returned update task persists its submitted receipt despite its principal owner
    Given a genuine buyer-action task for the same buy asks a useful question
    When the buyer completes the genuine caller-action task
    Then the actual caller-action task is completed
    When the buyer attempts to complete the internal seller-review task
    Then internal seller review rejects caller completion without changing its state

  @T-UC-002-local-task-revoked-account
  Scenario Outline: Revoked account access cannot reconcile a task while another grant remains usable
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the same principal may act on a distinct second account
    When the second caller submits a create request
    Then the returned task is a persisted seller review without a committed-buy response
    When the buyer reconciles both actual task handles under account B
    Then both actual account tasks are readable under their own selected account
    Given account A access is revoked while account B access remains
    When the buyer probes the revoked account and its retained account
    Then revoked account access cannot <operation> its task while the retained account succeeds

    Examples:
      | operation |
      | read      |
      | list      |

  @T-UC-002-local-task-owner-completion
  Scenario Outline: An authenticated caller can complete its own action but cannot complete another owner's action
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given a genuine buyer-action task for the same buy asks a useful question
    And another <scope> caller has its own authorized account
    When the second caller submits a create request
    Then the returned task is a persisted seller review without a committed-buy response
    Given each distinct caller has its own genuine caller-action task
    When both callers reconcile their own tasks and the second caller probes the first
    Then the second caller cannot read the first caller's task and both own-task controls succeed
    When the buyer completes the genuine caller-action task
    Then the actual caller-action task is completed
    When the buyer attempts to complete account A's caller-action task under account B
    Then the foreign-account caller-action task remains unchanged and is not found

    Examples:
      | scope     |
      | principal |
      | tenant    |

  @T-UC-002-local-task-completion-revoked-account
  Scenario: Revoked and absent accounts cannot complete a caller action while another account remains usable
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the same principal may act on a distinct second account
    When the second caller submits a create request
    Then the returned task is a persisted seller review without a committed-buy response
    Given each account has its own genuine caller-action task
    Given account A access is revoked while account B access remains
    When the buyer completes the genuine caller-action task
    Then the actual caller-action task is completed
    When the buyer attempts to complete the revoked account's action and an absent account's action
    Then both account refusals leave the actual action unchanged and disclose no private account facts

  @T-UC-002-local-task-update-principal-producer
  Scenario: A valid caller can update its own buy and cannot mutate another principal's buy
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    Given another principal caller has its own authorized account
    When the second caller submits a create request
    Then the returned task is a persisted seller review without a committed-buy response
    Given the seller requires human review for media-buy updates
    When the second caller submits an authorized update to its own buy
    Then the returned update task persists its submitted receipt despite its principal owner
    When the same principal attempts to update account A's buy under account B
    Then the update refuses the foreign-account buy without resource workflow or vendor effects

  @T-UC-002-local-task-update-absent-buy
  Scenario: An absent buy reference is refused under a valid selected account
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When the buyer submits an update naming a buy absent from the actual store
    Then the absent buy is refused on the wire without changing the existing buy


  @T-UC-002-local-task-webhook-inline
  Scenario: An inline completed booking is silent while the same receiver receives later pending completion
    Given a valid create_media_buy request
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's auto-approve policy
    When the buyer syncs a creative needing seller review under account A
    Then the actual creative was created for review
    Given the valid buy request assigns that actual approved creative
    And the actual request registers its task callback at the real receiver
    When the Buyer Agent sends the create_media_buy request
    Then an inline completed response emits no task callback at the healthy receiver
    Given tenant human_review_required is true
    And a fresh pending request retains the same healthy receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When the publisher approves that actual pending workflow through the Admin UI
    Then exactly one completed callback identifies that actual task


  @T-UC-002-local-task-webhook-inline-errors
  Scenario Outline: Inline failure and refusal are silent while later pending completion reaches the same receiver
    Given a valid create_media_buy request
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's auto-approve policy
    When the buyer syncs a creative needing seller review under account A
    Then the actual creative was created for review
    Given the valid buy request assigns that actual approved creative
    And the actual request registers its task callback at the real receiver
    And the inline request will be <outcome> before returning
    When the Buyer Agent sends the create_media_buy request
    Then the terminal error emits no task callback at the healthy receiver
    Given tenant human_review_required is true
    And a fresh pending request retains the same healthy receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When the publisher approves that actual pending workflow through the Admin UI
    Then exactly one completed callback identifies that actual task

    Examples:
      | outcome |
      | failed  |
      | refused |

  @T-UC-002-local-task-webhook-sync-creative
  Scenario: Synchronous creative review does not invent a later task callback
    Given a valid create_media_buy request
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's require-human policy
    When the buyer registers a callback for a synchronous creative review request
    Then the actual creative was created for review
    And the creative response is inline completed without a task handle
    When the publisher approves that synchronously returned creative through the Admin UI
    Then the creative review changes state without synthesizing a task callback
    Given tenant human_review_required is true
    And the valid buy request assigns that actual approved creative
    And a fresh pending request retains the same healthy receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When the publisher approves that actual pending workflow through the Admin UI
    Then exactly one completed callback identifies that actual task

  @T-UC-002-local-task-webhook-inline-updates
  Scenario Outline: Inline assignment and compound updates and exact replays add no completion callback
    Given a valid create_media_buy request
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's auto-approve policy
    When the buyer syncs a creative needing seller review under account A
    Then the actual creative was created for review
    Given the valid buy request assigns that actual approved creative
    And the actual request registers its task callback at the real receiver
    When the Buyer Agent sends the create_media_buy request
    Then the inline booking supplies its real package for update notification checks
    When the buyer submits a real <kind> update with its callback
    Then the completed update and exact replay add no logical completion callback
    Given tenant human_review_required is true
    And a fresh pending request retains the same healthy receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When the publisher approves that actual pending workflow through the Admin UI
    Then exactly one completed callback identifies that actual task

    Examples:
      | kind            |
      | assignment-only |
      | compound        |


  @T-UC-002-local-task-webhook-rejection
  Scenario: A real pending rejection notifies once and never asserts seller commitment
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    And the actual request registers its task callback at the real receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When a distinct pending operation registers at the same receiver before the first is rejected
    And the publisher rejects the actual pending buy through the Admin UI
    Then one rejected callback carries the actual task and terminal rejection facts
    When the publisher rejects the actual pending buy through the Admin UI
    Then one rejected callback carries the actual task and terminal rejection facts


  @T-UC-002-local-task-webhook-legacy-origin
  Scenario: A retained real initial reply preserves an older pending task's later notification
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's auto-approve policy
    When the buyer syncs a creative needing seller review under account A
    Then the actual creative was created for review
    Given the valid buy request assigns that actual approved creative
    And the actual request registers its task callback at the real receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When a distinct pending operation registers at the same receiver
    And the publisher completes the distinct operation to prove the receiver is healthy
    Then the receiver captures that distinct operation's real completion
    Given the original task predates origin metadata and retains its real cached submitted receipt
    When the publisher approves that actual pending workflow through the Admin UI
    Then exactly one completed callback identifies that actual task
    And the original task restores its initial status without changing its completed result


  @T-UC-002-local-task-webhook-legacy-rejection
  Scenario: A retained real initial reply preserves an older pending task's rejection notification
    Given a valid create_media_buy request
    And tenant human_review_required is true
    And workflow status updates use the real persisted manager
    And a creative is prepared under the seller's auto-approve policy
    When the buyer syncs a creative needing seller review under account A
    Then the actual creative was created for review
    Given the valid buy request assigns that actual approved creative
    And the actual request registers its task callback at the real receiver
    When the Buyer Agent sends the create_media_buy request
    Then the returned task is a persisted seller review without a committed-buy response
    When a distinct pending operation registers at the same receiver
    And the publisher completes the distinct operation to prove the receiver is healthy
    Then the receiver captures that distinct operation's real completion
    Given the original task predates origin metadata and retains its real cached submitted receipt
    When the publisher rejects the actual pending buy through the Admin UI
    Then one rejected callback carries the actual task and terminal rejection facts
