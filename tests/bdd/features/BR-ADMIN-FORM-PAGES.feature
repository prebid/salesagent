# Hand-authored feature — not compiled from adcp-req
# Admin UI BDD scenarios for the method a form page submits on (prebid/salesagent#2293)

Feature: BR-ADMIN-FORM-PAGES A form page submits on POST alone
  As a publisher operating one tenant
  I want a form page to change my data only when its form is posted
  So that a request the admin app treats as a read never creates or edits an account, an advertiser, an agent or a tenant

  # A form page and its submit are two views on one path: the page is registered for GET and
  # the submit for POST, so the router decides which runs. Flask answers HEAD from the GET
  # rule. HEAD is a safe method (SAFE_METHODS in src/admin/csrf.py): it carries no CSRF token
  # and passes the role check a viewer passes, so no view may write on it. A link checker
  # sends HEAD to every link on a page.
  #
  # Nine views once served both methods from one function and rendered the form under
  # `if request.method == "GET":`, so HEAD ran the submit (#2293).
  #
  # Transports (both run here, chosen at collection like BR-ADMIN-ACCOUNTS):
  #   - integration: Flask test_client (in-process, no Docker)
  #   - e2e: requests.Session against Docker stack (full deployment)

  Background:
    Given a target tenant with one catalogue product, one active media buy and an active member

  # The edit forms open rows the first Given adds; the advertiser is the media buy's. The
  # last step counts the tenant's rows, audit_logs included, and compares every column of
  # the rows the forms write.
  @T-ADMIN-FORM-001 @edge-case
  Scenario Outline: A HEAD request to a form page of the target tenant submits nothing
    Given the target tenant holds an account, a creative agent and a signals agent
    And the caller is an active member of the target tenant
    When the caller sends HEAD to the <route> of the target tenant
    Then the page returns status 200
    And the target tenant's stored data is unchanged

    Examples:
      | route                      |
      | create account form        |
      | edit account form          |
      | create advertiser form     |
      | edit advertiser form       |
      | create creative agent form |
      | edit creative agent form   |
      | create signals agent form  |
      | edit signals agent form    |

  # The create tenant page names no tenant and admits a super admin alone. This request
  # carries the filled-in form, so a view that submitted it would store the tenant.
  @T-ADMIN-FORM-002 @edge-case
  Scenario: A HEAD request that carries the create tenant form creates no tenant
    Given the caller is a super admin of a different tenant with no membership in the target tenant
    When the caller sends HEAD to the create tenant page, carrying the filled-in form
    Then the page returns status 200
    And the deployment holds no tenant the form names
