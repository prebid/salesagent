# LOCALLY-ADDED: operator provisioning and Admin routing, issue #2260.
# These are deployment contracts, not additional AdCP requirements. The token
# probe uses the existing list_accounts wire operation through every transport.
@first_run_setup
Feature: An operator explicitly provisions a new installation

  @T-FIRST-RUN-STARTUP
  Scenario Outline: Serving starts without creating tenants
    Given a fresh installation with migrations <migration_state>
    When the deployment starts with SKIP_MIGRATIONS <skip_migrations>
    Then the healthy installation contains no tenants

    Examples:
      | migration_state | skip_migrations |
      | unapplied       | unset           |
      | applied         | set             |

  @T-FIRST-RUN-DEMO
  Scenario: The explicit demo command prints a working buyer credential
    Given a fresh installation with migrations applied
    When the operator runs the demo command and a buyer presents its printed credential
    Then exactly the demo tenant exists and the buyer receives its empty account list

  @T-FIRST-RUN-EXISTING
  Scenario: The demo command preserves an existing installation
    Given a fresh installation with migrations applied
    And an existing sole tenant named acme
    When the operator runs the demo command
    Then every application row is unchanged and no credential is printed

  @T-FIRST-RUN-ADMIN-EMPTY
  Scenario Outline: Admin entry points work before a tenant exists
    Given a fresh installation with migrations applied
    When a browser opens the installation path <path>
    Then the browser receives status <status> with destination <destination>

    Examples:
      | path    | status | destination |
      | /       | 302    | /login      |
      | /login  | 200    | login       |
      | /admin/ | 302    | /login      |

  @T-FIRST-RUN-ADMIN-SOLE
  Scenario Outline: Admin entry points find a sole tenant whose id is not default
    Given a fresh installation with migrations applied
    And an existing sole tenant named acme
    When a browser opens the installation path <path>
    Then the browser receives status <status> with destination <destination>

    Examples:
      | path    | status | destination  |
      | /       | 200    | acme         |
      | /login  | 200    | acme-login   |
      | /admin/ | 302    | /tenant/acme |
