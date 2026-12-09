Feature: The operator is shown the registered connection's actual readiness
  # Internal operator contract from GH #2523/RFC #2529, not an AdCP wire claim.
  # Existing adapter connection_readiness and inventory-sync capabilities own the facts.
  # Both admin transports grade real persisted inputs and returned HTML; no vendor dial.

  Background:
    Given the deployment serves many tenants

  @T-ADMIN-CONNECTION-001 @admin_connection_readiness @requires_db
  Scenario Outline: Checklist and platform list agree for <case>
    Given the operator's connection state is "<case>"
    When the operator opens the connection checklist and platform tenant list
    Then the ad server task is "<connected>" with guidance "<guidance>"
    And the inventory task is "<inventory>"
    And the platform list reports the same connection readiness and completion counts
    And currency and product setup tasks appear only for a ready connection

    Examples:
      | case                           | connected  | guidance       | inventory  |
      | missing connection             | incomplete | No ad server   | absent     |
      | unknown connection             | incomplete | not registered | absent     |
      | excluded connection            | incomplete | not registered | absent     |
      | configured Mock                | complete   | none           | complete   |
      | configured GAM alias           | complete   | none           | incomplete |
      | configured GAM service account | complete   | none           | incomplete |
      | GAM without network            | incomplete | network code   | absent     |
      | GAM without authentication     | incomplete | authentication | absent     |
      | GAM OAuth fallback            | complete   | none           | incomplete |
      | configured Kevel               | complete   | none           | complete   |
      | Kevel without credentials      | incomplete | api key        | absent     |
      | Triton connector               | incomplete | live connector | absent     |
      | Triton alias connector         | incomplete | live connector | absent     |
      | configured Broadstreet         | complete   | none           | complete   |
      | Broadstreet without network    | incomplete | network id     | absent     |
      | Broadstreet without credentials| incomplete | api key        | absent     |
      | GAM with inventory             | complete   | none           | complete   |

  @T-ADMIN-CONNECTION-002 @admin_connection_readiness @requires_db
  Scenario Outline: The setup page displays the selected connection and its current sync
    Given the operator's connection state is "<case>"
    And an inventory item and a "<sync>" sync are stored for the operator's tenant
    When the operator opens the tenant settings page
    Then the settings page selects "<adapter>" and shows "<inventory>" inventory status

    Examples:
      | case                 | sync      | adapter           | inventory |
      | configured GAM alias | running   | google_ad_manager | running   |
      | configured GAM alias | completed | google_ad_manager | synced    |
      | configured Mock      | running   | mock              | absent    |
      | missing connection   | running   | none              | absent    |

  @T-ADMIN-CONNECTION-003 @admin_connection_readiness @requires_db
  Scenario Outline: The dashboard uses synced order status for the selected connection
    Given the operator's connection state is "<case>"
    And a media buy has a canceled synced order and one ready line item
    When the operator opens the tenant dashboard
    Then that buy's status shows "<status>" synced order details

    Examples:
      | case                 | status  |
      | configured GAM alias | visible |
      | configured Mock      | absent  |
      | missing connection   | absent  |
