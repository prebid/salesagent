# Hand-authored feature — not compiled from adcp-req
# Admin UI: what an inventory sync does to the inventory a tenant already holds (prebid/salesagent#2598)

Feature: BR-ADMIN-INVENTORY-SYNC An inventory sync and the inventory a tenant already holds
  As a seller's operator
  I want a sync to remove stored inventory only once Google Ad Manager has answered in full
  So that a sync that fails leaves my tenant able to take media buys

  # The background sync the Admin UI starts (src/services/background_sync_service.py
  # _run_sync_thread) fetches each inventory type from GAM and writes it as it goes. A full
  # sync then removes what GAM no longer returns, after its last fetch has returned. An
  # incremental sync fetches only what changed, so it removes nothing (#812). A sync that
  # fails ends its job failed and removes nothing. The setup checklist's Inventory Sync task
  # is complete while the tenant holds at least one item, and create_media_buy gates on it
  # (src/services/setup_checklist_service.py). The admin UI is not AdCP protocol, so no spec
  # section applies.
  #
  # Transports:
  #   - integration: Flask test_client (in-process, no Docker)
  #   - e2e: requests.Session against Docker stack (full deployment)
  #
  # GAM is the one system stood in for. The token endpoint that refuses the service account
  # is a real HTTP origin on both transports. The stand-in network whose listings a Given
  # scripts exists in-process only; on e2e that Given declares itself unsupported.

  Background:
    Given an admin user is authenticated for tenant "bdd_admin_tenant"

  # The tenant has no completed sync, so the incremental request runs as a full one.
  # The stats equal what the Given stored: the failed job is what shows the sync ran.
  @T-ADMIN-INVSYNC-001 @json @inventory-sync
  Scenario Outline: A sync that cannot sign in to GAM keeps the inventory the tenant holds
    Given another tenant of this seller, on a GAM service account whose token endpoint refuses its token
    And that tenant holds this synced inventory:
      | type      | id  | name     |
      | ad_unit   | 111 | Homepage |
      | placement | 222 | Top      |
      | label     | 333 | Brand    |
    When the settings page starts <sync> inventory sync of that tenant
    Then the page returns status 202
    And the started sync ends "failed"
    And that tenant's inventory stats are:
      | type      | status | count |
      | ad_unit   | ACTIVE | 1     |
      | placement | ACTIVE | 1     |
      | label     | ACTIVE | 1     |
    And that tenant's setup checklist shows "Inventory Sync" with "3 inventory items synced"

    Examples:
      | sync           |
      | a full         |
      | an incremental |

  @T-ADMIN-INVSYNC-002 @json @inventory-sync
  Scenario: A full sync that GAM refuses part-way keeps what it has not fetched and stores what it has
    Given another tenant of this seller, onboarded to Google Ad Manager
    And that tenant holds this synced inventory:
      | type      | id  | name         |
      | ad_unit   | 111 | Old Homepage |
      | placement | 222 | Top          |
    And Google Ad Manager lists these ad units:
      | id  | name     |
      | 111 | Homepage |
      | 112 | Sports   |
    And Google Ad Manager refuses the placement listing with "PermissionError.PERMISSION_DENIED"
    When the settings page starts a full inventory sync of that tenant
    Then the page returns status 202
    And the started sync ends "failed"
    And that tenant's inventory stats are:
      | type      | status | count |
      | ad_unit   | ACTIVE | 2     |
      | placement | ACTIVE | 1     |

  @T-ADMIN-INVSYNC-003 @json @inventory-sync
  Scenario: A full sync that GAM answers removes what GAM no longer lists, ad units included
    Given another tenant of this seller, onboarded to Google Ad Manager
    And that tenant holds this synced inventory:
      | type      | id  | name         |
      | ad_unit   | 111 | Old Homepage |
      | ad_unit   | 119 | Retired      |
      | placement | 222 | Top          |
      | label     | 333 | Brand        |
    And Google Ad Manager lists these ad units:
      | id  | name     |
      | 111 | Homepage |
      | 112 | Sports   |
    When the settings page starts a full inventory sync of that tenant
    Then the page returns status 202
    And the started sync ends "completed"
    And that tenant's inventory stats are:
      | type    | status | count |
      | ad_unit | ACTIVE | 2     |

  @T-ADMIN-INVSYNC-004 @json @inventory-sync
  Scenario: An incremental sync keeps what GAM did not return
    Given another tenant of this seller, onboarded to Google Ad Manager
    And that tenant completed an inventory sync a day ago
    And that tenant holds this synced inventory:
      | type      | id  | name         |
      | ad_unit   | 111 | Old Homepage |
      | ad_unit   | 119 | Unchanged    |
      | placement | 222 | Top          |
    And Google Ad Manager lists these ad units:
      | id  | name     |
      | 111 | Homepage |
    When the settings page starts an incremental inventory sync of that tenant
    Then the page returns status 202
    And the started sync ends "completed"
    And that tenant's inventory stats are:
      | type      | status | count |
      | ad_unit   | ACTIVE | 2     |
      | placement | ACTIVE | 1     |

  # GAMTargetingManager resolves a key name to its GAM id through the map the sync stores on
  # the adapter config (src/services/gam_inventory_service.py
  # _update_adapter_config_targeting_keys). The map holds the keys GAM lists now, and never a
  # key the same run removes.
  @T-ADMIN-INVSYNC-005 @json @inventory-sync
  Scenario: A full sync that GAM answers maps only the targeting keys GAM lists
    Given another tenant of this seller, onboarded to Google Ad Manager
    And that tenant holds this synced inventory:
      | type                 | id  | name   |
      | custom_targeting_key | 901 | legacy |
    And Google Ad Manager lists these ad units:
      | id  | name     |
      | 111 | Homepage |
    And Google Ad Manager lists these custom targeting keys:
      | id | name  |
      | 11 | genre |
    When the settings page starts a full inventory sync of that tenant
    Then the page returns status 202
    And the started sync ends "completed"
    And that tenant's inventory stats are:
      | type                 | status | count |
      | ad_unit              | ACTIVE | 1     |
      | custom_targeting_key | ACTIVE | 1     |
    And that tenant's GAM targeting key map is:
      | name  | id |
      | genre | 11 |
