# AdCP create_media_buy.mdx Compatibility transaction boundary, core/creative-assignment.json.
# GAM v202608 LICA.manualCreativeRotationWeight is xsd:double; no integer conversion.
@create_library_assignments_gam
Feature: GAM receives representable canonical create assignments
  Background:
    Given a real seller with an approved library creative and an image product

  @T-UC-002-local-gam-canonical-terms
  Scenario Outline: GAM attaches the requested supported weight and committed route
    When the buyer creates the buy using "<source>" library assignments
    Then the package retains the requested canonical assignment terms

    Examples:
      | source       |
      | canonical    |
      | fractional   |
      | explicit100  |
      | two-creatives |
      | explicit100-pair |
      | local-refs   |
      | publisher-refs |

  @T-UC-002-local-gam-unsupported-terms
  Scenario Outline: GAM refuses unsupported terms before booking or assignment effects
    When the buyer creates the buy using "<source>" library assignments
    Then the canonical assignment is refused with "UNSUPPORTED_FEATURE" and no commercial effects
    And GAM received no booking or creative assignment write

    Examples:
      | source         |
      | zero           |
      | publisher-collision |


  @T-UC-002-local-gam-ownership-precedence
  Scenario: An unowned canonical creative is refused before GAM term capability checks
    When the buyer creates the buy using "foreign-zero" library assignments
    Then the canonical assignment is refused with "CREATIVE_NOT_FOUND" and no commercial effects
    And GAM received no booking or creative assignment write
