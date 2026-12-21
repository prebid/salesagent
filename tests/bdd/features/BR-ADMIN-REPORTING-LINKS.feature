# Hand-authored feature — not compiled from adcp-req
# Admin UI BDD scenarios for the links that open a tenant's reporting and campaign pages (prebid/salesagent#2293)

Feature: BR-ADMIN-REPORTING-LINKS A link to a reporting page is shown only when the page answers
  As a publisher operating one tenant
  I want every reporting and campaign link on my pages to open a page that answers
  So that I am not sent to a page that refuses my tenant

  # GAM reporting answers only for a tenant on Google Ad Manager, and Tenant.is_gam_tenant
  # says which tenant that is: its ad server column, or the adapter its adapter config names.
  # Both pages that render the dashboard show the Reports link on that property
  # (DashboardService.uses_gam), and operations.reporting refuses on it, so the link is
  # shown exactly when the page answers.
  #
  # Transports (both run here, chosen at collection like BR-ADMIN-ACCOUNTS):
  #   - integration: Flask test_client (in-process, no Docker)
  #   - e2e: requests.Session against Docker stack (full deployment)

  Background:
    Given a target tenant with one catalogue product, one active media buy and an active member

  @T-ADMIN-REPORTLINK-001 @main-flow
  Scenario Outline: A tenant on Google Ad Manager is offered GAM reporting, and the page answers
    Given the target tenant is on Google Ad Manager, named by its <setting>
    And the caller is an active member of the target tenant
    When the caller sends GET to the <page> of the target tenant
    Then the page returns status 200
    And the page links to the GAM reporting page of the target tenant
    And the GAM reporting page of the target tenant answers the caller with status 200

    Examples:
      | setting        | page             |
      | ad server      | dashboard        |
      | adapter config | dashboard        |
      | ad server      | advertisers page |
      | adapter config | advertisers page |

  # The Background's tenant runs the mock adapter.
  @T-ADMIN-REPORTLINK-002 @edge-case
  Scenario Outline: A tenant on another ad server is not offered GAM reporting, and the page refuses
    Given the caller is an active member of the target tenant
    When the caller sends GET to the <page> of the target tenant
    Then the page returns status 200
    And the page has no link to the GAM reporting page of the target tenant
    And the GAM reporting page of the target tenant answers the caller with status 400

    Examples:
      | page             |
      | dashboard        |
      | advertisers page |

  # The creative review page links each campaign a creative runs in. The link opens the
  # campaign's own page, which every tenant has, and not the GAM reporting page.
  @T-ADMIN-REPORTLINK-003 @main-flow
  Scenario: A creative's campaign link opens the media buy page on a tenant that is not on Google Ad Manager
    Given the target tenant's media buy has a creative assigned
    And the caller is an active member of the target tenant
    When the caller sends GET to the creative review page of the target tenant
    Then the page returns status 200
    And the page links to the media buy page of the target tenant
    And the page has no link to the GAM reporting page of the target tenant
    And the media buy page of the target tenant answers the caller with status 200
