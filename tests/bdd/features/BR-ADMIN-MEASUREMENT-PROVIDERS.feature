Feature: The selected connection determines whether the seller must name a measurement provider

  Background:
    Given an admin user is authenticated for tenant "bdd_admin_tenant"

  @T-ADMIN-MEASUREMENT-PROVIDERS-001
  Scenario Outline: An operator removes the last configured measurement provider
    Given the tenant used "<legacy>" and now has a "<selected>" connection with a named measurement provider
    When the settings page posts the business rules form by fetch with:
      | field                          | value |
      | _measurement_providers_section | on    |
    Then the page returns status <status>
    And the tenant has <count> named measurement providers

    Examples:
      | legacy            | selected          | status | count |
      | google_ad_manager | mock              | 400    | 1     |
      | mock              | gam               | 200    | 0     |
      | mock              | google_ad_manager | 200    | 0     |
      | mock              | mock              | 400    | 1     |
