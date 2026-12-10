# Hand-authored operator UI contract, not an AdCP task or storyboard mandate.
# P18-P19: real selected connection, served editor and durable generic saves.
# Both existing admin transports are required; no vendor execution is claimed.

Feature: BR-ADMIN-PRODUCT-CONNECTION Product authoring follows the stored connection
  As a seller operator
  I want the product editor to use my configured Broadstreet connection
  So that a stale GAM choice cannot select GAM's inventory form or save path

  Background:
    Given an admin user is authenticated for tenant "bdd_admin_tenant"
    And this tenant has a configured Broadstreet connection despite its legacy GAM choice

  @T-ADMIN-PRODUCT-CONNECTION-001
  Scenario Outline: The stored Broadstreet connection selects both product editors
    Given this tenant already has the Broadstreet editor product "broadstreet_editor"
    When the operator opens the "<operation>" product editor for "broadstreet_editor"
    Then the product form offers Broadstreet zones and pacing instead of GAM inventory

    Examples:
      | operation |
      | add       |
      | edit      |

  @T-ADMIN-PRODUCT-CONNECTION-002
  Scenario: Broadstreet product creation and editing preserve the generic saved configuration
    When the operator creates Broadstreet product "broadstreet_authored" named "Broadstreet Created" at a flat rate
    Then Broadstreet product "broadstreet_authored" is stored as "Broadstreet Created" with its image and flat rate
    When the operator opens the "edit" product editor for "broadstreet_authored"
    Then the product form offers Broadstreet zones and pacing instead of GAM inventory
    When the operator renames Broadstreet product "broadstreet_authored" to "Broadstreet Updated" through its edit form
    Then Broadstreet product "broadstreet_authored" keeps its saved configuration and flat rate under "Broadstreet Updated"

  @T-ADMIN-PRODUCT-CONNECTION-INVENTORY
  Scenario: The operator can browse and sync inventory using the stored Broadstreet connection
    When the inventory page is opened
    Then the inventory page offers publisher, profile, browser and sync controls
