# AdCP SDK9.3.0 targets spec3.2.7 (actual Cassini metadata eda3324).
# docs/media-buy/task-reference/create_media_buy.mdx, Compatibility transaction
# boundary and Package Fields; core/creative-assignment.json. Stock storyboard
# per_creative_conversion_attribution/create_media_buy_two_creatives declares
# both assignments but only checks schema and media_buy_id: effects are ungraded.
@create_library_assignments
Feature: Create traffics canonical library creative assignments
  Existing library creatives receive the same validation, durable assignment and
  ad-server attachment whichever accepted input arm identifies them.

  Background:
    Given a real seller with an approved library creative and an image product

  @T-UC-002-local-library-canonical
  Scenario: Canonical library input is assigned and trafficked on create
    When the buyer creates the buy using "canonical" library assignments
    Then the created package reports its library creative assignment
    And the library creative is durably assigned and trafficked once

  @T-UC-002-local-library-legacy-control
  Scenario: Legacy library input remains a real booking control
    When the buyer creates the buy using "legacy" library assignments
    Then the created package reports its library creative assignment
    And the library creative is durably assigned and trafficked once

  @T-UC-002-local-library-missing
  Scenario: A missing canonical library creative refuses before booking
    When the buyer creates the buy using "missing" library assignments
    Then the missing library creative is refused without commercial effects


  @T-UC-002-local-library-canonical-terms
  Scenario Outline: Canonical terms survive create, traffic and buyer readback
    When the buyer creates the buy using "<source>" library assignments
    Then the package retains the requested canonical assignment terms
    When the buyer reads the persisted canonical buy
    Then the readback retains and traffics the canonical assignment

    Examples:
      | source       |
      | canonical    |
      | duplicate    |
      | two-creatives |
      | zero         |
      | fractional   |
      | explicit100  |
      | local-refs   |
      | publisher-refs |
      | publisher-collision |
      | legacy-route |

  @T-UC-002-local-library-invalid-terms
  Scenario Outline: Invalid canonical library inputs fail without writes or vendor effects
    When the buyer creates the buy using "<source>" library assignments
    Then the canonical assignment is refused with "<code>" and no commercial effects

    Examples:
      | source         | code                  |
      | foreign        | CREATIVE_NOT_FOUND    |
      | conflict       | VALIDATION_ERROR      |
      | ambiguous      | VALIDATION_ERROR      |
      | rejected       | INVALID_STATE         |
      | format         | VALIDATION_ERROR      |
      | outside-route  | VALIDATION_ERROR      |
      | unsupported    | UNSUPPORTED_FEATURE   |
      | missing-inline | CREATIVE_NOT_FOUND    |

  @T-UC-002-local-library-approval-readback
  Scenario: Held canonical assignments survive approval and buyer readback
    When the buyer creates the buy using "manual" library assignments
    And the seller approves the held canonical buy
    And the buyer reads the persisted canonical buy
    Then the readback retains and traffics the canonical assignment


  @T-UC-002-local-library-inline-before-review
  Scenario: Inline and library assignments exist before the buy awaits approval
    When the buyer creates the buy using "manual-inline" library assignments
    Then the held buy already contains its materialized inline assignment
    When the seller approves the held canonical buy
    And the buyer reads the persisted canonical buy
    Then the readback retains and traffics the canonical assignment
