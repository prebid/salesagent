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

  @T-ADMIN-ADSETTINGS-001 @json
  Scenario: The mock ad server's settings saved on the settings page are the settings it is built with
    Given the seller runs the "mock" ad server
    When the settings page saves the seller's ad server as "mock" with:
      | field                | value |
      | mock_manual_approval | true  |
    Then the page returns status 200
    And the seller's ad server is built as "mock" with:
      | field                    | value |
      | manual_approval_required | true  |

  # Switching the ad server starts the record's settings afresh: the mock's are not GAM's.
  @T-ADMIN-ADSETTINGS-002 @json
  Scenario: Google Ad Manager settings saved on the settings page are the settings it is built with
    Given the seller runs the "mock" ad server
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
