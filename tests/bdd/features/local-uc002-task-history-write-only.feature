# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: get_task_status with include_history true returns the task's stored
# request and response without the buyer's webhook secrets (#2688).
#
# A workflow step stores the buyer's request as sent: create_media_buy and update_media_buy
# dump the whole request into workflow_steps.request_data, and an update awaiting approval
# also copies it into response_data["request_data"]. protocol/get-task-status-response.json
# puts those exchanges in `history` ({timestamp, type, data}), returned when the request sets
# `include_history`.
#
# Every webhook registration a buyer sends carries two secrets: `token`
# (core/push-notification-config.json, core/reporting-webhook.json,
# media-buy/create-media-buy-request.json artifact_webhook) and
# `authentication.credentials` (the same three objects). core/notification-config.json
# states the rule: "Credentials and shared secrets in `authentication.credentials` are
# write-only". The account echo and the admin step review page
# (BR-ADMIN-WORKFLOW-STEP-REVIEW.feature) already apply it; task history applies it here.
# No storyboard grades include_history (checked against the pinned compliance tree).
#
# Each stored registration also carries its url, and the history must show it: a history
# with no payload at all would contain neither secret either.
#
# Transports: a2a, mcp, rest and e2e_rest, through the UC-002 catch-all row.
#
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/protocol/get-task-status-response.json pointer=/properties/history
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/notification-config.json
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/core/push-notification-config.json
Feature: Task history never echoes a buyer's webhook secrets (local)

  @T-UC-002-local-task-history-write-only @extension
  Scenario Outline: get_task_status history shows a <registration> url without its token or credential
    Given the Buyer Agent owns a <tool> task whose stored <document> holds a <registration> with a token and a credential
    When the Buyer Agent reads that task with include_history true
    Then the task history shows the <registration> url the task stores
    And the task history shows neither the token nor the credential of the <registration>

    Examples:
      | tool             | document | registration             |
      | create_media_buy | request  | push_notification_config |
      | create_media_buy | request  | reporting_webhook        |
      | create_media_buy | request  | artifact_webhook         |
      | update_media_buy | response | push_notification_config |
