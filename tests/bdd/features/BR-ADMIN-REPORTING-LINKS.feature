# Hand-authored feature — not compiled from adcp-req
# Admin UI BDD scenarios for the links that open a tenant's reporting and campaign pages (prebid/salesagent#2293)

Feature: BR-ADMIN-REPORTING-LINKS A link to a reporting page is shown only when the page answers
  As a publisher operating one tenant
  I want every reporting and campaign link on my pages to open a page that answers
  So that I am not sent to a page that refuses my tenant

  # GAM reporting answers only for a tenant on Google Ad Manager whose ad server is configured.
  # The tenant's adapter config record says which tenant is on Google Ad Manager (#2523: the
  # record is the one source for the ad server; the tenants.ad_server column is no longer read),
  # and the configured gate (route_connection) says whether its network code and credential are
  # there. Both pages that render the dashboard show the Reports link on those two
  # (DashboardService.reporting_available, which asks route_answers), and operations.reporting
  # refuses on the same two, so the link is shown exactly when the page answers.
  #
  # Transports (both run here, chosen at collection like BR-ADMIN-ACCOUNTS):
  #   - integration: Flask test_client (in-process, no Docker)
  #   - e2e: requests.Session against Docker stack (full deployment)

  Background:
    Given a target tenant with one catalogue product, one active media buy and an active member

  @T-ADMIN-REPORTLINK-001 @main-flow
  Scenario Outline: A tenant on Google Ad Manager is offered GAM reporting, and the page answers
    Given the target tenant is on Google Ad Manager, configured
    And the caller is an active member of the target tenant
    When the caller sends GET to the <page> of the target tenant
    Then the page returns status 200
    And the page links to the GAM reporting page of the target tenant
    And the GAM reporting page of the target tenant answers the caller with status 200

    Examples:
      | page             |
      | dashboard        |
      | advertisers page |

  # The Background's tenant runs the mock adapter.
  @T-ADMIN-REPORTLINK-002 @edge-case
  Scenario Outline: A tenant on another ad server is not offered GAM reporting, and the page refuses
    Given the caller is an active member of the target tenant
    When the caller sends GET to the <page> of the target tenant
    Then the page returns status 200
    And the page has no link to the GAM reporting page of the target tenant
    And the GAM reporting page of the target tenant answers the caller with status 409

    Examples:
      | page             |
      | dashboard        |
      | advertisers page |

  # A tenant on Google Ad Manager with no network code or credential yet is refused by the
  # reporting page (AdServerNotConfigured, its settings to finish), so no page links to it. The
  # dashboard showed the link on the record alone, to a page that answered 409.
  @T-ADMIN-REPORTLINK-004 @edge-case
  Scenario Outline: A tenant on Google Ad Manager not configured yet is not offered GAM reporting, and the page refuses
    Given the target tenant is on Google Ad Manager, not configured yet
    And the caller is an active member of the target tenant
    When the caller sends GET to the <page> of the target tenant
    Then the page returns status 200
    And the page has no link to the GAM reporting page of the target tenant
    And the GAM reporting page of the target tenant answers the caller with status 409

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

  # The creative review page shows each creative's status as the buyer reads it
  # (Creative.wire_status, the mapping list_creatives uses): a creative the buyer archived reads
  # Archived, though archive is archived_at beside its review state, which stays approved. Before
  # archive moved out of the status column the page read the stored status, archived.
  @T-ADMIN-REPORTLINK-005 @main-flow
  Scenario: The creative review page shows a creative the buyer archived as Archived
    Given the target tenant's media buy has an archived creative assigned
    And the caller is an active member of the target tenant
    When the caller sends GET to the creative review page of the target tenant
    Then the page returns status 200
    And the creative review page shows that creative as "Archived"
