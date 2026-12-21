# Hand-authored feature — not compiled from adcp-req
# Admin UI: an ad server's settings, saved on the settings page, are what its adapter is built with (#2523)

Feature: BR-ADMIN-AD-SERVER-SETTINGS An ad server's saved settings build its adapter
  As a super admin
  I want the settings I save for the seller's ad server to be the ones it runs with
  So that what the settings page saves is what the seller's adapter uses

  # Each adapter declares its settings (its module's Settings), and the record keeps them as one
  # document. The settings page writes them through the record's adapter (settings.update_adapter);
  # the factory reads them back with the adapter's Settings (settings_of) and builds the adapter
  # with them (#2523, RFC #2529). Each scenario saves through the page and builds the seller's ad
  # server as production does, with the ad server stood in for at the factory's builder, and
  # reads the settings the adapter was built with. Admin behavior, not AdCP: ungraded by the
  # storyboards.
  #
  # Transports:
  #   - integration: Flask test_client (in-process, no Docker)
  #   - e2e: requests.Session against Docker stack (full deployment)

  Background:
    Given an admin user is authenticated for tenant "bdd_admin_tenant"

  # The page changes the settings it posts and keeps the rest: the stored currencies and delivery
  # simulation are not defaults, so a save that replaced the document would lose them.
  @T-ADMIN-ADSETTINGS-001 @json
  Scenario: The mock ad server's settings saved on the settings page are the settings it is built with
    Given the seller runs the "mock" ad server with:
      | field                       | value |
      | currencies                  | EUR   |
      | delivery_simulation.enabled | true  |
    When the settings page saves the seller's ad server as "mock" with:
      | field                | value |
      | mock_manual_approval | true  |
    Then the page returns status 200
    And the seller's ad server is built as "mock" with:
      | field                       | value |
      | manual_approval_required    | true  |
      | currencies                  | EUR   |
      | delivery_simulation.enabled | true  |

  # Switching the ad server starts the record's settings afresh: the mock's are not GAM's. The
  # mock's stored settings are not defaults, so a switch that kept the document would build GAM
  # from the mock's settings, which GAM's settings refuse.
  @T-ADMIN-ADSETTINGS-002 @json
  Scenario: Google Ad Manager settings saved on the settings page are the settings it is built with
    Given the seller runs the "mock" ad server with:
      | field                       | value |
      | currencies                  | EUR   |
      | delivery_simulation.enabled | true  |
    When the settings page saves the seller's ad server as "google_ad_manager" with:
      | field               | value             |
      | gam_network_code    | 12345678          |
      | gam_trafficker_id   | 7654321           |
      | gam_refresh_token   | bdd-refresh-token |
      | network_currency    | eur               |
      | gam_manual_approval | true              |
    Then the page returns status 200
    And the seller's ad server is built as "google_ad_manager" with:
      | field                    | value             |
      | network_code             | 12345678          |
      | trafficker_id            | 7654321           |
      | auth.method              | oauth             |
      | auth.refresh_token       | bdd-refresh-token |
      | network_currency         | EUR               |
      | manual_approval_required | true              |

  # A seller whose record names an ad server the registry doesn't hold is refused for itself alone
  # (owner ruling 2026-12-20): its row on the index shows its refusal, AdServerNotAvailable ("no
  # adapter configured" would be false for a record that names one), where its status would be,
  # and the other rows still render. Named to sort first, so both rows
  # are on the index's first page.
  @T-ADMIN-ADSETTINGS-003
  Scenario: The tenant index shows a seller whose ad server is unknown as its refusal, beside a configured one
    Given the deployment serves many tenants
    And the operator is signed in as "bdd-ad-server-admin@bdd-super-admin.example", found a super admin just now
    And another tenant of this seller named "000 Configured Seller", whose ad server is "mock"
    And another tenant of this seller named "000 Unknown Ad Server Seller", whose ad server is "__no_such_ad_server__"
    When the operator opens the admin home page
    Then the page returns status 200
    And the tenant index shows "000 Configured Seller" as configured
    And the tenant index shows "000 Unknown Ad Server Seller" refused with AdServerNotAvailable

  # The settings page of such a seller shows the same refusal above the ad-server chooser, and its
  # operator repairs the record there: choosing an ad server the seller runs builds it.
  @T-ADMIN-ADSETTINGS-004 @json
  Scenario: A seller whose ad server is unknown is repaired on its settings page
    Given the seller runs the "__no_such_ad_server__" ad server
    When the operator opens the seller's settings page
    Then the page returns status 200
    And the settings page shows the ad server's refusal AdServerNotAvailable above the ad-server chooser
    When the settings page saves the seller's ad server as "mock" with:
      | field                | value |
      | mock_manual_approval | true  |
    Then the page returns status 200
    And the seller's ad server is built as "mock" with:
      | field                    | value |
      | manual_approval_required | true  |

  # The AXE keys are Google Ad Manager's custom-targeting keys; no other ad server has them, so the
  # settings page refuses them for a seller running the mock, naming each field, and stores nothing.
  @T-ADMIN-ADSETTINGS-005 @json
  Scenario: The AXE keys are refused for a seller running the mock ad server
    Given the seller runs the "mock" ad server
    When the settings page saves the seller's ad server as "mock" with:
      | field           | value     |
      | axe_include_key | bdd_axe_i |
      | axe_macro_key   | bdd_axe_m |
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field           | text                             |
      | axe_include_key | axe_include_key: GAM's setting   |
      | axe_macro_key   | axe_macro_key: GAM's setting     |

  # A page that needs the seller's ad server refuses a seller with none, or with an unknown one,
  # with one refusal per record state (owner ruling 2026-12-20): no record, NoAdapterConfigured; a
  # record naming an ad server this seller doesn't run, AdServerNotAvailable. The error page links
  # back to the ad-server settings, where the record is repaired. Every page asks the one gate
  # (AdServerAccount.of) and the admin error handler answers, so the rows differ by record state
  # alone. The product forms are chosen by the ad server, and a product saved for an ad server the
  # seller doesn't run is one every tool refuses.
  @T-ADMIN-ADSETTINGS-006
  Scenario Outline: The seller's <page> refuses a seller with <record>, linking to the ad-server settings
    Given the seller has a product
    And <record_state>
    When the operator opens the seller's <page>
    Then the page returns status 409
    And the page shows the "<refusal>" refusal
    And the page links back to the seller's ad-server settings

    Examples:
      | page               | record               | record_state                                          | refusal              |
      | dashboard          | no ad-server record  | the tenant has no ad server configuration             | NoAdapterConfigured  |
      | dashboard          | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server | AdServerNotAvailable |
      | add product form   | no ad-server record  | the tenant has no ad server configuration             | NoAdapterConfigured  |
      | add product form   | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server | AdServerNotAvailable |
      | product edit form  | no ad-server record  | the tenant has no ad server configuration             | NoAdapterConfigured  |
      | product edit form  | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server | AdServerNotAvailable |
      | GAM reporting page | no ad-server record  | the tenant has no ad server configuration             | NoAdapterConfigured  |
      | GAM reporting page | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server | AdServerNotAvailable |

  # The reporting page is Google Ad Manager's, so a seller running another ad server is refused as
  # GAM's other routes refuse it (T-ADMIN-REFUSAL-070). Its record needs no repair, so the page
  # links back to the seller's dashboard.
  @T-ADMIN-ADSETTINGS-007
  Scenario: The GAM reporting page refuses a seller running another ad server, linking to its dashboard
    Given the seller runs the "mock" ad server
    When the operator opens the seller's GAM reporting page
    Then the page returns status 409
    And the page shows the "AnotherAdServerChosen" refusal
    And the page links back to the seller's dashboard

  # The form an operator had open when the record changed. Nothing is stored for an ad server the
  # seller doesn't run.
  @T-ADMIN-ADSETTINGS-008
  Scenario Outline: A product saved for a seller with <record> is refused, and nothing is stored
    Given the seller holds a verified property of publisher "refused-save-psatest.com"
    And <record_state>
    When the operator submits the add product form for "refused-save-psatest.com:all_inventory" with:
      | field      | value              |
      | product_id | bdd_refused_save   |
      | name       | Refused Save Probe |
    Then the page returns status 409
    And the page shows the "<refusal>" refusal
    And no product "bdd_refused_save" is stored

    Examples:
      | record               | record_state                                          | refusal              |
      | no ad-server record  | the tenant has no ad server configuration             | NoAdapterConfigured  |
      | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server | AdServerNotAvailable |
