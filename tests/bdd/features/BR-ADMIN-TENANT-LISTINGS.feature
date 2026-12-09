# Hand-authored feature — not compiled from adcp-req
# Admin UI: the listings of every tenant a deployment holds, and the detail of one

Feature: BR-ADMIN-TENANT-LISTINGS The deployment's tenant listings show the tenants their filters keep
  As the operator of a seller deployment
  I want the all-tenants index and the tenant management API to list the tenants the deployment holds
  So that I can find the tenants that name no ad server or have sold nothing, and see which have an adapter configured

  # The all-tenants index (render_super_admin_index in src/admin/blueprints/core.py) lists the
  # active tenants by name to a super admin, through the two filters its form sends
  # (templates/index.html). The Configuration filter keeps the tenants that name an ad server
  # ("configured") or that name none or an empty one ("not-configured"); the Activity filter
  # keeps the tenants that hold a media buy ("has-activity") or hold none ("no-activity"); "all"
  # keeps every tenant. The page says how many tenants it shows, of how many the filters keep,
  # and which page that is when there is more than one.
  #
  # Each example sends the query the page itself sends: its form submits both filters at once,
  # and its paging links add "page" and "per_page" to them.
  #
  # The tenant management API's list (GET /api/v1/tenant-management/tenants) names every
  # tenant, active or not, newest first, with whether it has an adapter configuration. Its
  # detail (GET /api/v1/tenant-management/tenants/<id>) answers for one tenant, active or
  # not: its stored columns and settings, how many principals it holds, and its adapter
  # configuration when it has one, with the network fields a Google Ad Manager one carries.
  #
  # The rows are seeded in an order that is neither by name nor by creation time, and the
  # newest tenant comes last by name, so a listing in the wrong order shows a different list.
  #
  # The deployment holds the Background's tenants and no other: this env stores no tenant of
  # its own. Each filter keeps two of the four active tenants and the two together keep one, so
  # a total that ignored a filter would say 4 or 2. The inactive tenant names an ad server and
  # holds a media buy, so an index that listed inactive tenants would show it under
  # "configured" and "has-activity".
  #
  # Transports (both run here, chosen at collection like BR-ADMIN-ACCOUNTS):
  #   - integration: Flask test_client (in-process, no Docker)
  #   - e2e: requests.Session against Docker stack (full deployment)

  Background:
    Given the deployment serves many tenants
    And the deployment holds the tenants:
      | name                 | ad server         | media buy | active | adapter config | created                   |
      | Charlie Unwired Busy | (none)            | yes       | yes    | no             | 2026-01-03T09:00:00+00:00 |
      | Alpha Wired Busy     | mock              | yes       | yes    | yes            | 2026-01-01T09:00:00+00:00 |
      | Echo Closed Busy     | mock              | yes       | no     | no             | 2026-01-05T09:00:00+00:00 |
      | Bravo Wired Idle     | google_ad_manager | no        | yes    | yes            | 2026-01-02T09:00:00+00:00 |
      | Delta Unwired Idle   | (empty)           | no        | yes    | no             | 2026-01-04T09:00:00+00:00 |

  @T-ADMIN-LIST-001 @main-flow
  Scenario Outline: The all-tenants index shows the page asked for of the active tenants its two filters keep, and how many they keep
    Given the operator is signed in as "listing-admin@bdd-super-admin.example", found a super admin just now
    When the operator opens the admin home page with the query "<query>"
    Then the page returns status 200
    And the index lists the tenants "<names>"
    And the index says "<count line>"

    Examples:
      | query                                                    | names                                                                        | count line                             |
      | configured=all&activity=all                              | Alpha Wired Busy, Bravo Wired Idle, Charlie Unwired Busy, Delta Unwired Idle | Showing: 4 of 4 accounts               |
      | configured=configured&activity=all                       | Alpha Wired Busy, Bravo Wired Idle                                           | Showing: 2 of 2 accounts               |
      | configured=not-configured&activity=all                   | Charlie Unwired Busy, Delta Unwired Idle                                     | Showing: 2 of 2 accounts               |
      | configured=all&activity=has-activity                     | Alpha Wired Busy, Charlie Unwired Busy                                       | Showing: 2 of 2 accounts               |
      | configured=all&activity=no-activity                      | Bravo Wired Idle, Delta Unwired Idle                                         | Showing: 2 of 2 accounts               |
      | configured=configured&activity=has-activity              | Alpha Wired Busy                                                             | Showing: 1 of 1 accounts               |
      | configured=not-configured&activity=no-activity           | Delta Unwired Idle                                                           | Showing: 1 of 1 accounts               |
      | page=2&per_page=1&configured=all&activity=all            | Bravo Wired Idle                                                             | Showing: 1 of 4 accounts (page 2 of 4) |
      | page=2&per_page=1&configured=not-configured&activity=all | Delta Unwired Idle                                                           | Showing: 1 of 2 accounts (page 2 of 2) |

  @T-ADMIN-LIST-002 @main-flow
  Scenario: The tenant management API lists every tenant, newest first, with whether it has an adapter configuration
    When the tenant management API is asked for its list of tenants
    Then the page returns status 200
    And the tenant list is "Echo Closed Busy, Delta Unwired Idle, Charlie Unwired Busy, Bravo Wired Idle, Alpha Wired Busy", each as stored, with whether it has an adapter configuration

  @T-ADMIN-LIST-003 @main-flow
  Scenario Outline: The tenant management API answers for one tenant with everything it stores of it
    When the tenant management API is asked for the tenant "<name>"
    Then the page returns status 200
    And the tenant detail is that of "<name>", as stored

    Examples:
      | name                 | what the tenant is                                         |
      | Bravo Wired Idle     | has a Google Ad Manager adapter configuration, no principal |
      | Alpha Wired Busy     | has a mock adapter configuration and one principal          |
      | Charlie Unwired Busy | has no adapter configuration                                |
      | Echo Closed Busy     | is inactive                                                 |

  @T-ADMIN-LIST-004 @error
  Scenario: The tenant management API answers 404 for a tenant the deployment does not hold
    When the tenant management API is asked for a tenant the deployment does not hold
    Then the page returns status 404
    And the answer says the tenant was not found
