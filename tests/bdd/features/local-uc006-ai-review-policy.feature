# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# NOT a protocol obligation. The pin defines where a creative sits in review and how it
# moves ("pending_review -> approved: seller approves after content policy review",
# docs/creative/specification.mdx, Creative Status Lifecycle) and gives the seller's review
# policy no input. How confident the AI must be, and which categories always wait for a
# person, are this seller's own settings: an operator saves them in the settings page's
# Creative Review section, and this file grades that the reviewer applies the thresholds
# that were saved (prebid/salesagent#2603). The page used to save keys the reviewer never
# read, so every review ran on the defaults.
#
# The category list is graded on the admin page's own AI review
# (BR-ADMIN-TENANT-SCOPING T-ADMIN-SCOPE-023), not here: the rule reads the tags on the
# creative's stored row, and sync_creatives does not store a buyer's tags.
#
# The model's answer is scripted (tests/e2e/scripted_llm_origin_service.py). Production's
# own review agent, thresholds, status write and unit of work all run.
#
# @source repo=adcp ref=v3.2.7 path=static/schemas/source/enums/creative-status.json
Feature: UC-006 sync_creatives — the AI reviewer applies the Creative Review settings the operator saved (local)

  Background:
    Given the Buyer is authenticated
    And the tenant reviews creatives with AI on its own model

  @T-UC-006-local-ai-review-saved-thresholds @creative-approval @invariant
  Scenario Outline: a saved threshold decides whether the AI's answer takes effect — <case>
    Given the operator saves the Creative Review settings with auto-approve at <approve> and auto-reject at <reject>
    And the review model answers <decision> with <confidence> confidence
    And a creative with a known format_id
    When the Buyer Agent syncs the creative
    Then the response is compliant with the sync_creatives success spec
    And the AI review leaves the creative "<status>"

    Examples:
      | case                                              | approve | reject | decision | confidence | status         |
      | approve at 100%, a high answer waits for a person | 1.0     | 0.9    | APPROVE  | high       | pending_review |
      | approve at 60%, a medium answer approves          | 0.6     | 0.9    | APPROVE  | medium     | approved       |
      | reject at 100%, a high answer waits for a person  | 0.9     | 1.0    | REJECT   | high       | pending_review |
      | reject at 60%, a medium answer rejects            | 0.9     | 0.6    | REJECT   | medium     | rejected       |

  @T-UC-006-local-ai-review-unsaved-defaults @creative-approval @invariant
  Scenario Outline: a tenant that saved no Creative Review settings reviews on the defaults — <case>
    Given the review model answers APPROVE with <confidence> confidence
    And a creative with a known format_id
    When the Buyer Agent syncs the creative
    Then the response is compliant with the sync_creatives success spec
    And the AI review leaves the creative "<status>"

    Examples:
      | case                                 | confidence | status         |
      | high confidence approves             | high       | approved       |
      | medium confidence waits for a person | medium     | pending_review |
