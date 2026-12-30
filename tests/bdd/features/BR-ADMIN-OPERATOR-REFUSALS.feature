# Hand-authored feature — not compiled from adcp-req
# Admin UI: an expected refusal reaches the operator as its fixed text (#2571)

Feature: BR-ADMIN-OPERATOR-REFUSALS Expected refusals in the admin app
  As a super admin
  I want a value the seller refuses to be answered with what is wrong with it
  So that I can correct it, rather than see a server error

  # A refusal is an OperatorRefusal subclass (src/core/operator_errors.py). Its class
  # names its operator-facing text, MESSAGE; the exception's own text carries ids and the
  # refused value for the log. Routes let it escape, and the admin app's one error handler
  # (src/admin/utils/operator_errors.py) answers it with its class's STATUS and MESSAGE: JSON
  # for fetch and API callers, carrying any key the refusal names for them (its details, its
  # issues); for a browser, a flash on the page it came from, or the error page when it names
  # none. The status is the refusal's meaning, decided by the class it subclasses, never by
  # the route: a value the operator can change is 400, a record that does not exist 404, a
  # conflict with the current state 409, another system that failed 502, and a deployment
  # that lacks the configuration 503.
  #
  # Transports:
  #   - integration: Flask test_client (in-process, no Docker)
  #   - e2e: requests.Session against Docker stack (full deployment)

  Background:
    Given an admin user is authenticated for tenant "bdd_admin_tenant"

  @T-ADMIN-REFUSAL-001 @create-tenant @virtual-host
  Scenario: A virtual host the column refuses is shown on the create tenant form
    When the operator submits the create tenant form from the create tenant page with:
      | field        | value                               |
      | name         | Refused Host Seller                 |
      | subdomain    | refused_host_seller                 |
      | virtual_host | https://refused-host.example/agent  |
    Then the page returns status 200
    And the page is the create tenant form
    And the page shows the "InvalidVirtualHost" refusal
    And the answer does not echo the submitted "virtual_host"

  @T-ADMIN-REFUSAL-002 @create-tenant @virtual-host
  Scenario: With no page to go back to, the refusal is shown on the error page
    When the operator submits the create tenant form with no page to go back to, with:
      | field        | value                               |
      | name         | Refused Host Seller                 |
      | subdomain    | refused_host_seller                 |
      | virtual_host | https://refused-host.example/agent  |
    Then the page returns status 400
    And the page is the error page
    And the page shows the "InvalidVirtualHost" refusal
    And the answer does not echo the submitted "virtual_host"

  @T-ADMIN-REFUSAL-003 @json
  Scenario: A fetch() caller gets the refusal as JSON
    When the operator saves an OIDC configuration with:
      | field         | value     |
      | provider      | custom    |
      | client_id     | client-1  |
      | client_secret | secret-1  |
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "DiscoveryUrlRequired" refusal

  @T-ADMIN-REFUSAL-004 @json @virtual-host
  Scenario: An API caller is told which field was refused
    When the tenant management API is asked to create a tenant with:
      | field        | value                               |
      | name         | Refused Host Seller                 |
      | subdomain    | refused_host_seller                 |
      | ad_server    | mock                                |
      | virtual_host | https://refused-host.example/agent  |
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "InvalidVirtualHost" refusal
    And the JSON response has "field" as "virtual_host"
    And the answer does not echo the submitted "virtual_host"

  @T-ADMIN-REFUSAL-005 @json @tenant-user
  Scenario: A tenant's own admin gets the refusal, not a server error
    # Not a super admin: the access check reads the tenant's users row, and the route
    # runs after it, so what the route raises still reaches the error handler.
    Given the operator is signed in as "refusal-admin@bdd-refusals.example", an admin of the tenant
    When the operator saves an OIDC configuration with:
      | field         | value     |
      | provider      | custom    |
      | client_id     | client-1  |
      | client_secret | secret-1  |
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "DiscoveryUrlRequired" refusal

  @T-ADMIN-REFUSAL-008 @json @inventory-profile-form
  Scenario: A fetch() caller asking for a missing record gets the status as JSON
    # abort(404) and the other HTTP errors pass through the error handler, and a caller
    # that reads JSON gets them as JSON, so the page's script can show the error.
    When the inventory page deletes a profile that does not exist
    Then the page returns status 404
    And the JSON response has "success" as false
    And the JSON response has "error" as "Not Found"

  @T-ADMIN-REFUSAL-009 @json @inventory-sync
  Scenario Outline: A sync started while one is running is refused with the running sync's id - <spelling>
    # The settings page's script follows the sync it is given, so the refusal names it.
    # A record names Google Ad Manager by its adapter id alone (gam.ID), the one
    # spelling the adapter factory builds GAM for.
    Given the tenant is onboarded to Google Ad Manager
    And the tenant's ad-server record names Google Ad Manager "<spelling>"
    And the tenant's inventory sync "sync_bdd_already_running" is running
    When the settings page starts an inventory sync
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "SyncAlreadyRunning" refusal
    And the JSON response has "sync_id" as "sync_bdd_already_running"

    Examples:
      | spelling          |
      | google_ad_manager |

  # The answer's format is decided from the caller, never the route
  # (src/admin/utils/helpers.py caller_reads_json): only a browser asking for a page gets
  # HTML, so a script that sends curl's "Accept: */*", or no Accept at all, gets JSON.
  @T-ADMIN-REFUSAL-016 @json @inventory-sync
  Scenario Outline: A script that does not ask for a page gets a refusal as JSON
    Given another tenant of this seller, onboarded to Google Ad Manager
    And that tenant's inventory sync is running
    When a script starts that tenant's inventory sync with no body, sending Accept "<accept>"
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "SyncAlreadyRunning" refusal
    And the JSON response names that tenant's running sync

    Examples:
      | accept |
      | */*    |
      | (none) |

  # A running sync is judged by its last progress write, never by its age: one that reported
  # just now, through the write the sync's thread makes for each phase, refuses a new sync
  # however long ago it started. The jobs a stopped process left are failed in a unit of work
  # of their own, so the refusal does not undo that: the orders sync is recorded as failed.
  # An order approval is not this rule's to fail (src/services/sync_jobs.py SWEPT_SYNC_TYPES),
  # and neither is a further tenant's job, so both stay running.
  @T-ADMIN-REFUSAL-088 @json @inventory-sync
  Scenario: A sync still reporting progress refuses a new one, and only the stopped orders sync is failed
    Given another tenant of this seller, onboarded to Google Ad Manager
    And that tenant's inventory sync started three hours ago and reported progress just now
    And that tenant has an "orders" job left running two hours ago
    And that tenant has an "order_approval" job left running two hours ago
    And a further tenant has an "orders" job left running two hours ago
    When a script starts that tenant's inventory sync with no body, sending Accept "*/*"
    Then the page returns status 409
    And the JSON error is the "SyncAlreadyRunning" refusal
    And the JSON response names that tenant's running sync
    And the sync API reports that tenant's "orders" job as failed with "Sync thread died (stale after 1+ hour with no progress) - marked as failed to allow fresh sync"
    And the sync API reports that tenant's "order_approval" job as still running
    And the sync API reports the further tenant's "orders" job as still running

  # A route under /api whose handler reads a JSON body: a script that posts none is refused by
  # Flask (415), and that refusal is JSON too.
  @T-ADMIN-REFUSAL-024 @json @adapter-config
  Scenario Outline: A script that does not ask for a page gets an HTTP error as JSON
    When a script saves the adapter config with no body, sending Accept "<accept>"
    Then the page returns status 415
    And the JSON response has "success" as false
    And the JSON response has "error" as "Unsupported Media Type"

    Examples:
      | accept |
      | */*    |
      | (none) |

  # A browser asks for a page in one of two ways, and either is enough for HTML: a current
  # browser sends Sec-Fetch-Mode: navigate, and an older one an Accept that prefers text/html.
  @T-ADMIN-REFUSAL-025 @browser @create-tenant @virtual-host
  Scenario Outline: A browser's form post gets the refusal as a flash on its page
    When <browser> submits the create tenant form from the create tenant page with:
      | field        | value                               |
      | name         | Refused Host Seller                 |
      | subdomain    | refused_host_seller                 |
      | virtual_host | https://refused-host.example/agent  |
    Then the page returns status 200
    And the page is the create tenant form
    And the page shows the "InvalidVirtualHost" refusal

    Examples:
      | browser                                   |
      | a browser that sends only Sec-Fetch-Mode  |
      | a browser that sends only Accept          |

  @T-ADMIN-REFUSAL-010 @json @service-account
  Scenario: A service account for a tenant with no ad server configuration is refused
    Given the tenant has no ad server configuration
    When the settings page creates a GAM service account
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerNotChosen" refusal

  @T-ADMIN-REFUSAL-011 @json @service-account
  Scenario: A second service account for a tenant is refused
    Given the tenant is onboarded to Google Ad Manager with the service account "bdd-existing@sa.example"
    When the settings page creates a GAM service account
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "ServiceAccountAlreadyExists" refusal

  # Neither test deployment sets GCP_PROJECT_ID. The tenant's own state permits a service
  # account, so what refuses it is the deployment, before any GCP call.
  @T-ADMIN-REFUSAL-017 @json @service-account
  Scenario: A service account on a deployment with no GCP project is refused
    Given another tenant of this seller, onboarded to Google Ad Manager
    When the settings page creates a GAM service account for that tenant
    Then the page returns status 503
    And the JSON response has "success" as false
    And the JSON error is the "GCPProjectNotConfigured" refusal

  # Neither test deployment sets GAM_OAUTH_CLIENT_ID, so the refusal comes before any call to Google.
  @T-ADMIN-REFUSAL-018 @json @gam-oauth
  Scenario: Detecting a GAM network on a deployment with no GAM OAuth client is refused
    Given another tenant of this seller
    When the settings page detects that tenant's GAM network with the refresh token "bdd-refresh-token"
    Then the page returns status 503
    And the JSON response has "success" as false
    And the JSON error is the "GAMOAuthNotConfigured" refusal

  # An update that names no adapter changes the settings of the one the record names, so the
  # record is refused by its state. A named adapter the seller doesn't run is a value the operator
  # can change, refused on its field (InvalidFormInput).
  @T-ADMIN-REFUSAL-019 @json @adapter
  Scenario Outline: An adapter update that names no adapter, for a tenant with <record>, is refused
    Given <record_state>
    When the settings page saves that tenant's adapter without naming one
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "<refusal>" refusal

    Examples:
      | record               | record_state                                                                            | refusal              |
      | no ad-server record  | another tenant of this seller, with no ad server chosen                                 | AdServerNotChosen  |
      | an unknown ad server | another tenant of this seller, whose record names the "__no_such_ad_server__" ad server | AdServerNotAvailable |

  # The connection test runs the tenant's real Gemini model against the scripted model origin
  # (tests/e2e/scripted_llm_origin_service.py), which answers with the row's status. A status
  # the operator can act on is answered with the refusal chosen on it (settings.ai_refusal_for).
  @T-ADMIN-REFUSAL-020 @json @ai-test
  Scenario Outline: An AI provider that refuses the connection test is answered by its status
    Given the AI provider answers the connection test with HTTP <status>
    When the settings page tests the AI connection with that key
    Then the page returns status <answer>
    And the JSON response has "success" as false
    And the JSON error is the "<refusal>" refusal

    Examples:
      | status | answer | refusal                  |
      | 401    | 400    | AIProviderKeyRefused     |
      | 403    | 400    | AIProviderKeyRefused     |
      | 404    | 400    | AIModelNotFound          |
      | 429    | 502    | AIProviderRateLimited    |
      | 400    | 400    | AIProviderRefusedRequest |

  # The scripted model answers only after the connection test has stopped waiting
  # (settings.AI_CONNECTION_TEST_TIMEOUT_SECONDS), so this scenario takes that long to run.
  @T-ADMIN-REFUSAL-061 @json @ai-test
  Scenario: An AI provider that does not answer the connection test in time is answered as a timeout
    Given the AI provider answers the connection test only after the test stops waiting
    When the settings page tests the AI connection with that key
    Then the page returns status 502
    And the JSON response has "success" as false
    And the JSON error is the "AIProviderTimedOut" refusal

  @T-ADMIN-REFUSAL-022 @json @sync-api
  Scenario: A sync type the sync API does not run is refused for that field
    Given another tenant of this seller, onboarded to Google Ad Manager
    When the sync API is asked for a "bogus" sync of that tenant
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field     | text                                                      |
      | sync_type | sync_type must be one of full, inventory, targeting, selective |

  @T-ADMIN-REFUSAL-023 @json @sync-api
  Scenario: A selective sync that names no inventory types is refused for that field
    Given another tenant of this seller, onboarded to Google Ad Manager
    When the sync API is asked for a "selective" sync of that tenant
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field      | text                                        |
      | sync_types | sync_types is required for a selective sync |

  @T-ADMIN-REFUSAL-012 @json @inventory-profile-form
  Scenario: A profile a product is built from is not deleted from the list page
    Given the seller holds a verified property of publisher "pub-psatest.com"
    And a stored profile "in_use_by_fetch" declaring an image of 300x250
    And a product "built_from_in_use_by_fetch" built from the profile "in_use_by_fetch"
    When the inventory page deletes the profile "in_use_by_fetch"
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "InventoryProfileInUse" refusal
    And the profile "in_use_by_fetch" stores an image of 300x250

  @T-ADMIN-REFUSAL-013 @browser @inventory-profile-form
  Scenario: A profile a product is built from is not deleted by a form post
    Given the seller holds a verified property of publisher "pub-psatest.com"
    And a stored profile "in_use_by_form" declaring an image of 300x250
    And a product "built_from_in_use_by_form" built from the profile "in_use_by_form"
    When a browser form on the profiles list deletes the profile "in_use_by_form"
    Then the page returns status 200
    And the page shows the "InventoryProfileInUse" refusal
    And the profile "in_use_by_form" stores an image of 300x250

  @T-ADMIN-REFUSAL-014 @json @adapter-config
  Scenario: An adapter config the adapter's schema refuses is answered with where, not with the value
    # pydantic's own text and error dicts echo the submitted value, which can be a credential.
    When the adapter settings save a "mock" config with "manual_approval_required" set to "sk-live-0123456789abcdef"
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field  | text                                                          |
      | config | config.manual_approval_required: This field is the wrong type. |
    And the answer does not echo the submitted "manual_approval_required"

  @T-ADMIN-REFUSAL-015 @browser @referrer
  Scenario Outline: A refusal from a page the browser reads as another site's is shown on the error page
    # Only a same-site path is gone back to. A browser reads //host and /\host as another
    # site, so a Referer whose path starts with either names no page here, nor one whose
    # path does once URL-decoded. Nor does a Referer that is not this site's origin followed
    # by a path, such as one a URL parser would refuse.
    When the operator submits the create tenant form from the page "<page>" with:
      | field        | value                               |
      | name         | Refused Host Seller                 |
      | subdomain    | refused_host_seller                 |
      | virtual_host | https://refused-host.example/agent  |
    Then the page returns status 400
    And the page is the error page
    And the page shows the "InvalidVirtualHost" refusal

    Examples:
      | page                                       |
      | https://elsewhere.example/create_tenant    |
      | //elsewhere.example/create_tenant          |
      | /\\elsewhere.example/create_tenant         |
      | /%2F%2Felsewhere.example/create_tenant     |
      | //[elsewhere.example/create_tenant         |
      | /%2F[elsewhere.example/create_tenant       |
      | http://[elsewhere.example/create_tenant    |

  # A form the seller cannot save is refused with InvalidFormInput: its MESSAGE says the
  # form was refused, and each issue names a refused field in text the validator wrote,
  # never another exception's text. A browser is shown MESSAGE and every issue.

  @T-ADMIN-REFUSAL-006 @product-form @pricing
  Scenario: A pricing option the product form refuses is named on the form
    # The add form renders itself again rather than going back, so the GAM form can keep
    # what the operator typed.
    When the operator submits the add product form from its page with:
      | field           | value                 |
      | name            | Refused Pricing Probe |
      | pricing_model_0 | cpm_fixed             |
      | rate_0          |                       |
    Then the page returns status 200
    And the page is the add product form
    And the page shows the "InvalidFormInput" refusal
    And the page contains "Rate is required for fixed pricing (pricing option 0)"

  @T-ADMIN-REFUSAL-021 @product-form @pricing
  Scenario: A pricing option the product edit form refuses is named on the edit form
    # The edit form is answered by the error handler: back to the page it came from.
    Given another tenant of this seller
    And that tenant has a product
    When the operator submits that product's edit form from its page with:
      | field           | value     |
      | pricing_model_0 | cpm_fixed |
      | rate_0          |           |
    Then the page returns status 200
    And the page is the edit product form
    And the page shows the "InvalidFormInput" refusal
    And the page contains "Rate is required for fixed pricing (pricing option 0)"

  @T-ADMIN-REFUSAL-089 @product-form @pricing
  Scenario Outline: A malformed optional pricing value is named on the add product form
    When the operator submits the add product form from its page with:
      | field           | value   |
      | name            | Probe   |
      | pricing_model_0 | <model> |
      | floor_0         | 2.00    |
      | <field>         | <value> |
    Then the page returns status 200
    And the page is the add product form
    And the page shows the "InvalidFormInput" refusal
    And the page contains "<issue>"

    Examples:
      | model       | field            | value | issue                                |
      | cpm_auction | p25_0            | abc   | p25_0 must be a number               |
      | cpm_fixed   | min_spend_0      | 1,000 | min_spend_0 must be a number         |
      | cpp         | min_points_0     | nan   | min_points_0 must be a number        |
      | cpv         | view_threshold_0 | 1,50  | view_threshold_0 must be a number    |
      | cpv         | view_threshold_0 | 50    | view_threshold_0 must be at most 1.0 |
      | cpm_fixed   | pricing_model_x  | cpc   | pricing_model_x must be a number     |

  @T-ADMIN-REFUSAL-090 @product-form @pricing
  Scenario Outline: A malformed optional pricing value is named on the product edit form
    Given another tenant of this seller
    And that tenant has a product
    When the operator submits that product's edit form from its page with:
      | field           | value   |
      | pricing_model_0 | <model> |
      | floor_0         | 2.00    |
      | <field>         | <value> |
    Then the page returns status 200
    And the page is the edit product form
    And the page shows the "InvalidFormInput" refusal
    And the page contains "<issue>"

    Examples:
      | model       | field            | value | issue                                |
      | cpm_auction | p25_0            | abc   | p25_0 must be a number               |
      | cpm_fixed   | min_spend_0      | 1,000 | min_spend_0 must be a number         |
      | cpp         | min_points_0     | nan   | min_points_0 must be a number        |
      | cpv         | view_threshold_0 | 1,50  | view_threshold_0 must be a number    |
      | cpv         | view_threshold_0 | 50    | view_threshold_0 must be at most 1.0 |
      | cpm_fixed   | pricing_model_x  | cpc   | pricing_model_x must be a number     |

  @T-ADMIN-REFUSAL-007 @inventory-profile-form @format-options
  Scenario: Format options that are not JSON are refused with where the parse stopped
    # The edit form is answered by the error handler: back to the page it came from.
    Given the seller holds a verified property of publisher "pub-psatest.com"
    And a stored profile "unparsed_options" declaring an image of 300x250
    When the operator saves the edit form of profile "unparsed_options" from its page with format options "[{"
    Then the page returns status 200
    And the page shows the "InvalidFormInput" refusal
    And the page contains "format_options is not valid JSON at line 1, column 3"
    And the answer does not carry the JSON parser's text
    And the profile "unparsed_options" stores an image of 300x250

  # A refusal whose class-level text cannot say what went wrong carries details: lines this
  # seller wrote, which a fetch() caller gets under "details" and shows beside MESSAGE.

  @T-ADMIN-REFUSAL-026 @json @connection-test
  Scenario: A connection test that fails is refused with what the test saw
    # Nothing answers at a .invalid host (RFC 6761), so the test message is not delivered.
    Given another tenant of this seller, with the Slack webhook "https://hooks.bdd-refusals.invalid/services/T0/B0/x"
    When the settings page sends that tenant's Slack test message
    Then the page returns status 502
    And the JSON response has "success" as false
    And the JSON error is the "ConnectionTestFailed" refusal
    And the JSON details are:
      | text                          |
      | Slack webhook delivery failed |

  @T-ADMIN-REFUSAL-027 @json @connection-test
  Scenario: A Slack test for a tenant with no webhook is refused
    Given another tenant of this seller
    When the settings page sends that tenant's Slack test message
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "SlackWebhookNotConfigured" refusal

  # A GAM call that fails is GAMCallFailed (src/adapters/gam/client.py): its detail is the
  # sentence the fault was logged under, never GAM's own text. The refusal is the one Google
  # gives a service-account key for a network it cannot reach. In-process, GAM is the stand-in
  # network (tests/helpers/gam_client.py), which refuses getCurrentNetwork with that ApiError
  # reason. On e2e the tenant carries the configured network's key
  # (ToolingSettings.gam_suite_network) and keeps its own network code, so Google itself
  # refuses (AdminAccountEnv.serve_gam_network); with no GAM network configured, as on CI
  # (#2583), the Given declares itself unsupported.
  @T-ADMIN-REFUSAL-041 @json @connection-test @gam
  Scenario: A GAM connection test whose network lookup GAM refuses is answered as a failed GAM call
    Given another tenant of this seller, onboarded to Google Ad Manager with a service account key
    And Google Ad Manager refuses the current network lookup with "AuthenticationError.NETWORK_NOT_FOUND"
    When the settings page tests that tenant's GAM connection with its service account
    Then the page returns status 502
    And the JSON response has "success" as false
    And the JSON error is the "GAMCallFailed" refusal
    And the JSON details are the logged failure "GAM current network lookup failed" with a reference
    And the answer does not carry GAM's fault text

  # The operator picked a network from several, so detection asks GAM who the refresh token's
  # user is on it. In-process, the deployment's GAM OAuth client and Google's token exchange
  # are stand-ins (AdminAccountEnv.serve_gam_oauth_client). On e2e the Given declares itself
  # unsupported, even with a GAM network configured: no setting carries an OAuth client or a
  # refresh token, and googleads sends the refresh to Google's own token endpoint.
  @T-ADMIN-REFUSAL-044 @json @gam-oauth @gam
  Scenario: A GAM network detection whose user lookup GAM refuses is answered as a failed GAM call
    Given another tenant of this seller
    And the deployment has a GAM OAuth client
    And Google Ad Manager refuses the current user lookup with "QuotaError.EXCEEDED_QUOTA"
    When the settings page detects that tenant's GAM network "12345678" with the refresh token "bdd-refresh-token"
    Then the page returns status 502
    And the JSON response has "success" as false
    And the JSON error is the "GAMCallFailed" refusal
    And the JSON details are the logged failure "GAM current user lookup failed" with a reference
    And the answer does not carry GAM's fault text

  # A mistyped or revoked refresh token: Google refuses the token exchange (RefreshError).
  # That is the operator's to fix, so both routes that exchange a token answer with a
  # refusal. The stand-ins, and the e2e gap, are the ones the scenario above describes.
  @T-ADMIN-REFUSAL-059 @json @gam-oauth @gam
  Scenario: Detecting a GAM network with a refresh token Google rejects is refused
    Given another tenant of this seller
    And the deployment has a GAM OAuth client
    And Google rejects the refresh token
    When the settings page detects that tenant's GAM network with the refresh token "bdd-revoked-refresh-token"
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "InvalidGAMRefreshToken" refusal

  @T-ADMIN-REFUSAL-060 @json @connection-test @gam-oauth @gam
  Scenario: A GAM connection test with a refresh token Google rejects is refused
    Given another tenant of this seller
    And the deployment has a GAM OAuth client
    And Google rejects the refresh token
    When the settings page tests that tenant's GAM connection with the refresh token "bdd-revoked-refresh-token"
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "InvalidGAMRefreshToken" refusal

  # Once the connection works, the test builds the GAM adapter to fetch companies and the
  # current user, which is optional. A network GAM lists with no network code yet makes the
  # adapter refuse its configuration (AdCPConfigurationError): the test still succeeds, with
  # a warning that carries the error's code-table message.
  @T-ADMIN-REFUSAL-064 @json @connection-test @gam-oauth @gam
  Scenario: A GAM connection test whose optional resource fetch is refused still succeeds, with a warning
    Given another tenant of this seller
    And the deployment has a GAM OAuth client
    And Google Ad Manager lists one network for the refresh token, which has no network code yet
    When the settings page tests that tenant's GAM connection with the refresh token "bdd-refresh-token"
    Then the page returns status 200
    And the JSON response has "success" as true
    And the JSON warning is "Connected but couldn't fetch all resources." then the "CONFIGURATION_ERROR" error's message

  # Neither test deployment sets APPROXIMATED_API_KEY.
  @T-ADMIN-REFUSAL-028 @json @approximated
  Scenario: A DNS widget token on a deployment with no Approximated key is refused
    Given another tenant of this seller
    When the settings page asks for that tenant's DNS widget token
    Then the page returns status 503
    And the JSON response has "success" as false
    And the JSON error is the "ApproximatedNotConfigured" refusal

  # Setup mode is disabled only from an SSO sign-in, so a tenant cannot lock itself out.
  @T-ADMIN-REFUSAL-029 @json @setup-mode
  Scenario: Disabling setup mode without an SSO sign-in is refused
    Given another tenant of this seller
    When the users page disables that tenant's setup mode
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "SSOSignInRequired" refusal

  @T-ADMIN-REFUSAL-030 @json @setup-mode
  Scenario: Disabling setup mode for a tenant whose SSO is not enabled is refused
    Given another tenant of this seller
    And the operator signed in through that tenant's SSO
    When the users page disables that tenant's setup mode
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "SSONotEnabled" refusal

  # A stored AI configuration that names a provider and no key turns AI off for the tenant
  # (TenantAIConfig.from_tenant), whatever key the deployment itself holds.
  @T-ADMIN-REFUSAL-031 @json @ai-review
  Scenario: An AI review for a tenant whose AI cannot run is refused with why
    Given another tenant of this seller, whose AI configuration names "anthropic" with no key
    When the creative review page asks for an AI review of that tenant's creative "bdd_unreviewed_creative"
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AIReviewUnavailable" refusal
    And the JSON details are:
      | text              |
      | AI not configured |

  # core/product.json format_options: a product that spans several publishers and omits
  # placements[] "MUST therefore be the common intersection accepted across every selected
  # publisher/property scope". The repository and the product and profile forms refuse a
  # product outside it with one class, whose details name the product and each option scoped
  # to one publisher.
  @T-ADMIN-REFUSAL-042 @json @product-form @format-options
  Scenario: A product edit that scopes a format option to one of the product's two publishers is refused
    Given another tenant of this seller
    And that tenant has a product "two_publishers" sold across two publishers
    When a script saves that product's edit form adding the first publisher's leaderboard option
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "FormatOptionsOutsideCommonIntersection" refusal
    And the JSON details are:
      | text                                                               |
      | Product: two_publishers                                            |
      | Scoped to one publisher: leaderboard (first-publisher-psatest.com) |

  @T-ADMIN-REFUSAL-032 @json @inventory-sync
  Scenario: Resetting a stuck sync when no sync is running is refused
    Given another tenant of this seller
    When the settings page resets that tenant's stuck inventory sync
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "NoRunningSyncToReset" refusal

  @T-ADMIN-REFUSAL-033 @json @accounts
  Scenario: A status change for an account that does not exist is refused as not found
    When the admin sends a status change request for an account that does not exist
    Then the page returns status 404
    And the JSON response has "success" as false
    And the JSON error is the "AccountNotFound" refusal

  @T-ADMIN-REFUSAL-036 @json @connection-test
  Scenario: A Slack test for a tenant that does not exist is refused as not found
    When the settings page sends the Slack test message of a tenant that does not exist
    Then the page returns status 404
    And the JSON response has "success" as false
    And the JSON error is the "TenantNotFound" refusal

  # Each kind of record has one RecordNotFound subclass, named by the repository for that kind
  # and raised by its require() when the lookup finds no row. Its MESSAGE is the answer.
  @T-ADMIN-REFUSAL-040 @json @record-not-found
  Scenario Outline: A request for a <record> that does not exist is refused as not found
    When a page's script asks for a <record> that does not exist
    Then the page returns status 404
    And the JSON response has "success" as false
    And the JSON error is the "<refusal>" refusal

    Examples:
      | record               | refusal                     |
      | principal            | PrincipalNotFound           |
      | product              | ProductNotFound             |
      | creative             | CreativeNotFound            |
      | signals agent        | SignalsAgentNotFound        |
      | workflow step        | WorkflowStepNotFound        |
      | GAM order            | OrderNotFound               |
      | GAM line item        | LineItemNotFound            |
      | sync job             | SyncJobNotFound             |
      | inventory assignment | InventoryAssignmentNotFound |

  @T-ADMIN-REFUSAL-037 @json @authorized-domains
  Scenario: An authorized domain the tenant already authorizes is refused as a conflict
    Given another tenant of this seller, authorizing the domain "authorized.bdd-refusals.example"
    When the users page adds the authorized domain "authorized.bdd-refusals.example" to that tenant
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "DomainAlreadyAuthorized" refusal

  # The deployment's SUPER_ADMIN_DOMAIN is the operator's own, and no tenant may authorize
  # it. Both test deployments name operator.bdd-refusals.example: docker-compose.e2e.yml on
  # the live stack, and the Given on the app in this process. The refusal compares the
  # domain as it would be stored (lower-cased, no trailing dot), so every spelling of it is
  # refused, on every page that authorizes a domain.
  @T-ADMIN-REFUSAL-038 @json @authorized-domains @super-admin-domain
  Scenario Outline: The users page refuses the deployment's super-admin domain, however it is spelled - <spelling>
    Given the deployment's super-admin domain is "operator.bdd-refusals.example"
    And another tenant of this seller, authorizing the domain "authorized.bdd-refusals.example"
    When the users page adds the authorized domain "<spelling>" to that tenant
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "SuperAdminDomainRefused" refusal
    And that tenant authorizes only the domain "authorized.bdd-refusals.example"

    Examples:
      | spelling                       |
      | operator.bdd-refusals.example  |
      | Operator.BDD-Refusals.Example  |
      | operator.bdd-refusals.example. |

  @T-ADMIN-REFUSAL-039 @browser @authorized-domains @super-admin-domain
  Scenario Outline: The settings page refuses the deployment's super-admin domain, however it is spelled - <spelling>
    Given the deployment's super-admin domain is "operator.bdd-refusals.example"
    And another tenant of this seller, authorizing the domain "authorized.bdd-refusals.example"
    When the settings page's form adds the authorized domain "<spelling>" to that tenant, from no page
    Then the page returns status 400
    And the page is the error page
    And the page shows the "SuperAdminDomainRefused" refusal
    And that tenant authorizes only the domain "authorized.bdd-refusals.example"

    Examples:
      | spelling                       |
      | operator.bdd-refusals.example  |
      | Operator.BDD-Refusals.Example  |
      | operator.bdd-refusals.example. |

  @T-ADMIN-REFUSAL-034 @json @authorized-domains
  Scenario: An authorized domain that names no domain is refused for that field
    When the users page adds an authorized domain without naming one
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field  | text               |
      | domain | domain is required |

  @T-ADMIN-REFUSAL-035 @json @gam-config
  Scenario: A GAM configuration with a network code that is not a number is refused for that field
    Given another tenant of this seller
    When the settings page saves that tenant's GAM configuration with:
      | field         | value             |
      | auth_method   | oauth             |
      | network_code  | not-a-number      |
      | refresh_token | bdd-refresh-token |
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field        | text                         |
      | network_code | Network code must be numeric |

  # GAM's settings are written only to a record that names GAM. A tenant running another ad
  # server keeps it, and GAM sign-in stores nothing on its record (owner ruling 2026-12-15: sign-in
  # never changes a record's ad server; a record holds one adapter's settings, #2523). On main
  # the token was stored on the other adapter's record.
  @T-ADMIN-REFUSAL-069 @json @gam-config
  Scenario: A GAM configuration for a tenant running another ad server is refused as a conflict
    Given another tenant of this seller
    When the settings page saves that tenant's GAM configuration with:
      | field         | value             |
      | auth_method   | oauth             |
      | network_code  | 12345678          |
      | refresh_token | bdd-refresh-token |
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AnotherAdServerChosen" refusal
    And that tenant's ad server is built as "mock" with:
      | field                    | value |
      | manual_approval_required | false |

  # A record naming an id no adapter has is refused as an unknown ad server, as on every other path
  # (UnknownAdServerError, AdServerNotAvailable to the operator), and the save stores nothing. It
  # answered AnotherAdServerChosen.
  @T-ADMIN-REFUSAL-085 @json @gam-config
  Scenario: A GAM configuration for a tenant whose record names an unknown ad server is refused as a conflict
    Given another tenant of this seller, whose record names the "__no_such_ad_server__" ad server
    When the settings page saves that tenant's GAM configuration with:
      | field         | value             |
      | auth_method   | oauth             |
      | network_code  | 12345678          |
      | refresh_token | bdd-refresh-token |
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerNotAvailable" refusal
    And that tenant's record names the "__no_such_ad_server__" ad server, with no settings

  # A request that needs the tenant's GAM connection is refused by one class, AdServerNotConfigured,
  # wherever it is asked: configured_connections (src.core.adapter_factory) is the one readiness check.
  # The tenant chose GAM and stores its network code, but no credentials (OAuth or service account).
  @T-ADMIN-REFUSAL-053 @json @gam-not-connected
  Scenario Outline: A request for <request> of a tenant whose GAM is not connected is refused as a conflict
    Given another tenant of this seller, on Google Ad Manager with no credentials
    When a page's script asks for <request> of that tenant
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerNotConfigured" refusal

    Examples:
      | request                       |
      | the GAM custom targeting keys |
      | an orders sync                |
      | an inventory sync             |
      | the GAM advertisers           |
      | the GAM reporting             |
      | an advertiser's GAM summary   |
      | the GAM country breakdown     |
      | the GAM ad unit breakdown     |

  @T-ADMIN-REFUSAL-054 @json @gam-not-connected @sync-api
  Scenario Outline: The sync API refuses <sync> of a tenant whose GAM is not connected as a conflict
    Given another tenant of this seller, on Google Ad Manager with no credentials
    When the sync API is asked for <sync> of that tenant
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerNotConfigured" refusal

    Examples:
      | sync              |
      | an inventory sync |
      | an orders sync    |

  # Each state of the tenant's record has one refusal on GAM's own routes, raised by the adapter
  # factory: no record, AdServerNotChosen, and an unknown ad server, AdServerNotAvailable
  # (T-ADMIN-REFUSAL-072, -073); GAM not configured, AdServerNotConfigured (T-ADMIN-REFUSAL-053,
  # -054); another ad server, AdServerOperationUnsupported, a conflict: the tenant's ad server
  # doesn't do this work, as an adapter operation it doesn't offer answers (T-ADMIN-REFUSAL-083).
  # Only a write of GAM's settings to another ad server's record says to choose GAM first
  # (AnotherAdServerChosen, T-ADMIN-REFUSAL-069). On main the sync and reporting routes answered a
  # tenant on another ad server with 400 and their own sentences.
  # The six GAM reporting routes refuse first, before any other read (route_connection),
  # so a principal's reports name a principal the tenant does not have: before, those two routes
  # looked the principal up first and answered 404 "Principal not found".
  @T-ADMIN-REFUSAL-070 @json @gam-not-chosen
  Scenario Outline: A request for <request> of a tenant running another ad server is refused as a conflict
    Given another tenant of this seller
    When a page's script asks for <request> of that tenant
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerOperationUnsupported" refusal

    Examples:
      | request                       |
      | the GAM custom targeting keys |
      | an orders sync                |
      | the GAM reporting             |
      | an advertiser's GAM summary   |
      | the GAM country breakdown     |
      | the GAM ad unit breakdown     |
      | a principal's GAM reporting   |
      | a principal's GAM summary     |
      | a GAM service account         |
      | a GAM connection test         |

  # A principal's reports are its GAM advertiser's. On a tenant whose GAM can report, the two
  # principal routes read the principal next, after route_connection, which reads
  # the seller's settings and asks GAM nothing. A principal registered with no GAM advertiser is
  # the operator's to fix, and both routes refuse it before any report runs.
  @T-ADMIN-REFUSAL-084 @json @gam
  Scenario Outline: A request for <request> of an advertiser with no GAM advertiser is refused
    Given another tenant of this seller, onboarded to Google Ad Manager
    And that tenant has an advertiser "bdd_unmapped_principal" registered with no Google Ad Manager advertiser
    When a page's script asks for <request> of that tenant's advertiser "bdd_unmapped_principal"
    Then the page returns status 400
    And the JSON response has "error" as "Principal does not have a GAM advertiser ID configured"

    Examples:
      | request                     |
      | a principal's GAM reporting |
      | a principal's GAM summary   |

  # The orders sync is still GAM's own code until it moves behind an adapter operation with
  # products and inventory. It answers another ad server's tenant as the inventory sync does
  # (T-ADMIN-REFUSAL-083): the tenant's ad server doesn't do this work. On main, and before this
  # change, it said AnotherAdServerChosen, as though the operator had to switch ad servers.
  @T-ADMIN-REFUSAL-071 @json @gam-not-chosen @sync-api
  Scenario: The sync API refuses an orders sync of a tenant running another ad server as a conflict
    Given another tenant of this seller
    When the sync API is asked for an orders sync of that tenant
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerOperationUnsupported" refusal

  # An inventory sync is the tenant's adapter's to offer (adapter.inventory_sync), and an adapter
  # that syncs no inventory, such as the mock, refuses it: AdServerOperationUnsupported. Both
  # entry points answer the same: the inventory page's sync answered AnotherAdServerChosen, as
  # though the tenant had chosen the wrong ad server for an operation only GAM offers.
  @T-ADMIN-REFUSAL-083 @json @sync-api
  Scenario Outline: An inventory sync of a tenant whose ad server syncs no inventory is refused as a conflict - <entry>
    Given another tenant of this seller
    When <request>
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerOperationUnsupported" refusal

    Examples:
      | entry          | request                                                    |
      | inventory page | a page's script asks for an inventory sync of that tenant  |
      | sync API       | the sync API is asked for an inventory sync of that tenant |

  # A tenant with no ad-server record has no ad server to sync. Both inventory-sync entry points
  # refuse it the same way: the factory's gate, answered AdServerNotChosen, a conflict, as
  # T-ADMIN-REFUSAL-019 refuses an adapter update for that tenant.
  @T-ADMIN-REFUSAL-068 @json @adapter @sync-api
  Scenario Outline: An inventory sync of a tenant with no ad server chosen is refused as a conflict - <entry>
    Given another tenant of this seller, with no ad server chosen
    When <request>
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerNotChosen" refusal

    Examples:
      | entry          | request                                                    |
      | inventory page | a page's script asks for an inventory sync of that tenant  |
      | sync API       | the sync API is asked for an inventory sync of that tenant |

  # A route that needs the tenant's ad server names a tenant it cannot build one for by the same
  # refusal per record state as every operator page (seller_refusal): no record,
  # AdServerNotChosen; a record naming an ad server this seller doesn't run,
  # AdServerNotAvailable. GAM not configured is T-ADMIN-REFUSAL-053. The ad-server analysis
  # answered a tenant with no record with invented audiences.
  @T-ADMIN-REFUSAL-072 @json @adapter
  Scenario Outline: A request for <request> of a tenant with no ad server chosen is refused as a conflict
    Given another tenant of this seller, with no ad server chosen
    When a page's script asks for <request> of that tenant
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerNotChosen" refusal

    Examples:
      | request                       |
      | the GAM advertisers           |
      | the GAM custom targeting keys |
      | an orders sync                |
      | the GAM reporting             |
      | an advertiser's GAM summary   |
      | the GAM country breakdown     |
      | the GAM ad unit breakdown     |
      | a GAM service account         |
      | a GAM connection test         |
      | the ad server analysis        |

  @T-ADMIN-REFUSAL-073 @json @adapter
  Scenario Outline: A request for <request> of a tenant whose ad server is unknown is refused as a conflict
    Given another tenant of this seller, whose record names the "__no_such_ad_server__" ad server
    When a page's script asks for <request> of that tenant
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerNotAvailable" refusal

    Examples:
      | request                       |
      | the GAM advertisers           |
      | the GAM custom targeting keys |
      | an orders sync                |
      | an inventory sync             |
      | the GAM reporting             |
      | an advertiser's GAM summary   |
      | the GAM country breakdown     |
      | the GAM ad unit breakdown     |
      | a GAM service account         |
      | a GAM connection test         |
      | the ad server analysis        |

  # T-ADMIN-REFUSAL-068 grades the sync API's inventory sync of a tenant with no record.
  @T-ADMIN-REFUSAL-074 @json @adapter @sync-api
  Scenario Outline: The sync API refuses <sync> of a tenant with <record> as a conflict
    Given <record_state>
    When the sync API is asked for <sync> of that tenant
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "<refusal>" refusal

    Examples:
      | sync              | record               | record_state                                                                            | refusal              |
      | an orders sync    | no ad-server record  | another tenant of this seller, with no ad server chosen                                 | AdServerNotChosen  |
      | an inventory sync | an unknown ad server | another tenant of this seller, whose record names the "__no_such_ad_server__" ad server | AdServerNotAvailable |
      | an orders sync    | an unknown ad server | another tenant of this seller, whose record names the "__no_such_ad_server__" ad server | AdServerNotAvailable |

  # A GAM connection test refuses what the tenant's settings lack as a conflict, naming it in a
  # detail, before any call to Google.
  @T-ADMIN-REFUSAL-075 @json @connection-test @gam
  Scenario Outline: A GAM service-account connection test of a tenant with <missing> is refused as a conflict
    Given <tenant_state>
    When the settings page tests that tenant's GAM connection with its service account
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "AdServerNotConfigured" refusal
    And the JSON details are:
      | detail   |
      | <detail> |

    Examples:
      | missing                                | tenant_state                                                                | detail                                                                                                                           |
      | no service account                     | another tenant of this seller, on Google Ad Manager with no credentials     | No service account configured for this tenant. Please configure service account credentials first.                                |
      | a service account and no network code | another tenant of this seller, on a GAM service account with no network code | Network code is required for service account authentication. Please configure the GAM network code first. |

  @T-ADMIN-REFUSAL-076 @json @connection-test @gam
  Scenario Outline: A GAM connection test whose request cannot be used is refused for that field - <field>
    Given another tenant of this seller, on Google Ad Manager with no credentials
    When the settings page tests that tenant's GAM connection with the auth method "<auth_method>" and no refresh token
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field   | text   |
      | <field> | <text> |

    Examples:
      | field         | auth_method | text                                                 |
      | refresh_token | oauth       | Refresh token is required for OAuth authentication   |
      | auth_method   | passkey     | auth_method must be one of oauth, service_account    |

  # The line item routes show what the orders sync stored; they never ask GAM. A line item
  # it did not store is refused by GAMLineItemRepository.require, as a script's request is
  # in T-ADMIN-REFUSAL-040.
  @T-ADMIN-REFUSAL-055 @record-not-found
  Scenario: The page of a GAM line item the orders sync did not store shows the refusal on the error page
    When the operator opens the page of a GAM line item that is not stored, with no page to go back to
    Then the page returns status 404
    And the page is the error page
    And the page shows the "LineItemNotFound" refusal

  # A stored line item is answered from its own columns: the goal from primary_goal_units, the
  # delivery from the stats_* columns.
  @T-ADMIN-REFUSAL-065 @json @gam-line-item
  Scenario: A GAM line item the orders sync stored is answered with its goal and delivery
    Given the orders sync stored the GAM line item "987654" with:
      | column             | value  |
      | primary_goal_units | 100000 |
      | stats_impressions  | 4200   |
      | stats_clicks       | 21     |
      | stats_ctr          | 0.005  |
    When a page's script asks for the stored GAM line item "987654"
    Then the page returns status 200
    And the JSON line item has:
      | field                 | value    |
      | id                    | "987654" |
      | goal_units            | 100000   |
      | impressions_delivered | 4200     |
      | clicks_delivered      | 21       |
      | ctr                   | 0.005    |

  # Every GAM client is built from the tenant's stored connection, so a tenant on a service
  # account asks GAM as that account (GAMClientManager, from GAM's settings). Its token endpoint
  # here records the JWT-bearer request and refuses it, so the GAM call fails right after.
  @T-ADMIN-REFUSAL-066 @json @gam-service-account
  Scenario Outline: A request for <request> of a tenant on a GAM service account asks GAM as that account
    Given another tenant of this seller, on a GAM service account whose token endpoint refuses its token
    When a page's script asks for <request> of that tenant
    Then the page returns status 500
    And the JSON response has "success" as false
    And the JSON error is an unexpected error with a reference
    And the service account's token endpoint was asked for a token as that service account

    Examples:
      | request                       |
      | the GAM custom targeting keys |
      | the GAM reporting             |

  # The orders browser's Sync Orders button runs the same orders sync as the sync API
  # (GAMOrdersService.sync_tenant_orders_as_job): a recorded job, failed when GAM fails.
  @T-ADMIN-REFUSAL-067 @json @gam-service-account
  Scenario: An orders sync for a tenant on a GAM service account is recorded as failed when GAM refuses the account
    Given another tenant of this seller, on a GAM service account whose token endpoint refuses its token
    When a page's script asks for an orders sync of that tenant
    Then the page returns status 500
    And the JSON response has "success" as false
    And the JSON response has "status" as "failed"
    And the JSON error is that tenant's orders sync failure with a reference
    And the sync API reports the answered sync job as failed, with the answered error
    And the service account's token endpoint was asked for a token as that service account

  # A URL the operator enters is stored now and fetched later, so outbound egress policy
  # refuses it at ingest with EgressUrlRefused (src/admin/utils/url_policy.py). Its details
  # name the field; nothing says why the address was refused, because that reason maps the
  # seller's network for whoever supplied the URL (AdCP L1 security.mdx, webhook URL
  # validation, point 6). 169.254.169.254 is a cloud metadata address: the policy refuses it
  # whatever the deployment's egress settings.

  @T-ADMIN-REFUSAL-056 @browser
  Scenario: An agent URL the egress policy refuses is shown on the add form with its field
    When the operator submits the add creative agent form from its page with:
      | field     | value                         |
      | name      | Refused Egress Agent          |
      | agent_url | https://169.254.169.254/agent |
    Then the page returns status 200
    And the page is the add creative agent form
    And the page shows the "EgressUrlRefused" refusal
    And the page flashes the error "Agent URL"
    And the answer does not echo the submitted "agent_url"

  @T-ADMIN-REFUSAL-057 @json
  Scenario: A fetch() caller is told which URL the egress policy refused
    When the operator saves an OIDC configuration with:
      | field         | value                                                    |
      | provider      | custom                                                   |
      | client_id     | client-1                                                 |
      | client_secret | secret-1                                                 |
      | discovery_url | https://169.254.169.254/.well-known/openid-configuration |
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "EgressUrlRefused" refusal
    And the JSON details are:
      | text               |
      | OIDC discovery URL |
    And the answer does not echo the submitted "discovery_url"

  @T-ADMIN-REFUSAL-058 @json
  Scenario: An API caller is told which webhook URL the egress policy refused
    When the tenant management API is asked to create a tenant with:
      | field             | value                               |
      | name              | Refused Egress Seller               |
      | subdomain         | refused_egress_seller               |
      | ad_server         | mock                                |
      | virtual_host      | refused-egress.example.com          |
      | creator_email     | operator@refused-egress.example.com |
      | slack_webhook_url | https://169.254.169.254/hook        |
    Then the page returns status 400
    And the JSON response has "success" as false
    And the JSON error is the "EgressUrlRefused" refusal
    And the JSON details are:
      | text              |
      | Slack webhook URL |
    And the answer does not echo the submitted "slack_webhook_url"

  # Approving a media buy books it at the ad server. When the approval stops on a typed error,
  # the operator gets a refusal whose details are that error's lines: its code and message,
  # the request field it names, and one line per problem. The class is decided by the error.
  # A refusal before booking leaves the buy awaiting approval, and the buy's own state is what
  # conflicts with booking it (409). An ad server that fails the booking is another system
  # that failed (502).

  @T-ADMIN-REFUSAL-045 @json @media-buy-approval
  Scenario: A media buy whose creative its product refuses is refused at approval with the creative's error lines
    Given another tenant of this seller, holding a media buy awaiting approval whose product accepts images of 728x90
    And that media buy's package is assigned the approved 300x250 image creative "cr_approval_misfit"
    When the workflow page approves that media buy's approval step
    Then the page returns status 409
    And the JSON response has "success" as false
    And the JSON error is the "MediaBuyApprovalRefused" refusal
    And the JSON details are the "CREATIVE_SIZE_MISMATCH" error's line, then:
      | text                                               |
      | field packages[0].creative_ids[0]                  |
      | creative cr_approval_misfit CREATIVE_SIZE_MISMATCH |
    And that media buy still awaits approval

  @T-ADMIN-REFUSAL-043 @json @media-buy-approval
  Scenario: A media buy the ad server fails to book is refused at approval as the ad server's failure
    Given another tenant of this seller, holding a media buy awaiting approval
    And that tenant's ad server fails every media buy it is asked to create
    When the workflow page approves that media buy's approval step
    Then the page returns status 502
    And the JSON response has "success" as false
    And the JSON error is the "MediaBuyBookingFailed" refusal
    And the JSON details are only the "SERVICE_UNAVAILABLE" error's line

  # An ad server is chosen by its id, and the seller runs the ones its registry holds. Every route
  # that stores a choice asks the same lookup, so a tenant can't be created with an ad server that
  # every tool and page would then refuse. The refusal names the field the caller posted.
  @T-ADMIN-REFUSAL-077 @json @create-tenant @adapter
  Scenario Outline: A tenant <route> is asked to create with an ad server this seller doesn't run is refused - <posted>
    When <route> is asked to create a tenant with <posted>
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field   | text                                          |
      | <field> | <field>: names no ad server this seller runs  |
    And that tenant is not stored

    Examples:
      | route                     | posted                                  | field     |
      | the tenant management API | {"ad_server": "__no_such_ad_server__"}  | ad_server |
      | the tenant management API | {"ad_server": {"id": "mock"}}           | ad_server |
      | the create tenant form    | {"ad_server": "__no_such_ad_server__"}  | ad_server |
      | signup                    | {"adapter": "__no_such_ad_server__"}    | adapter   |

  # The tenant management API requires a name, a subdomain, an ad server and a virtual host, and
  # a null value is no value. Each one left out or sent null is refused for that field: the
  # default principal the API creates is mapped to the tenant's ad server, so a tenant with no
  # ad server is made on the create tenant form, which creates no principal.
  @T-ADMIN-REFUSAL-086 @json @create-tenant @adapter
  Scenario Outline: A tenant the tenant management API is asked to create with a required field missing is refused for that field - <posted>
    When the tenant management API is asked to create a tenant with <posted>
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field   | text                             |
      | <field> | <field>: This field is required. |
    And that tenant is not stored

    Examples:
      | posted                                       | field        |
      | {"ad_server": null}                          | ad_server    |
      | {}                                           | ad_server    |
      | {"ad_server": "mock", "virtual_host": null}  | virtual_host |

  # The advertisers page's script posts an advertiser's platform mappings. Each key is the id of an
  # ad server this seller runs (one of its own connections, not any ad server the deployment
  # registers), there is at least one, and none is empty; anything else is refused for the field
  # and the advertiser keeps the mappings it had. Nothing is stored under a key none of the
  # seller's ad servers reads.
  @T-ADMIN-REFUSAL-087 @json @adapter
  Scenario Outline: Platform mappings the advertisers page posts are refused unless each names an ad server this seller runs - <case>
    Given the seller runs the "mock" ad server
    And the seller has an advertiser "bdd_mapped_buyer" registered with the platform mappings {"mock": {"advertiser_id": "mock_adv_1"}}
    When the advertisers page saves advertiser "bdd_mapped_buyer"'s platform mappings as <posted>
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field             | text   |
      | platform_mappings | <text> |
    And advertiser "bdd_mapped_buyer" is still registered with the platform mappings {"mock": {"advertiser_id": "mock_adv_1"}}

    Examples:
      | case                                           | posted                                                                     | text                                                                     |
      | an ad server this seller doesn't run           | {"kevel": {"advertiser_id": "1"}}                                          | platform_mappings.kevel: names no ad server this seller runs             |
      | a registered ad server this seller doesn't run | {"google_ad_manager": {"advertiser_id": "1"}}                              | platform_mappings.google_ad_manager: names no ad server this seller runs |
      | beside one it runs                             | {"mock": {"advertiser_id": "mock_adv_2"}, "kevel": {"advertiser_id": "1"}} | platform_mappings.kevel: names no ad server this seller runs             |
      | no ad server                                   | {}                                                                         | platform_mappings: This field has too few entries.                       |
      | an empty mapping                               | {"mock": {}}                                                               | platform_mappings.mock: This field has too few entries.                  |
      | not an object                                  | ["mock"]                                                                   | platform_mappings: This field is the wrong type.                         |

  @T-ADMIN-REFUSAL-078 @json @adapter
  Scenario Outline: A choice of an ad server this seller doesn't run is refused by <page>, and the seller keeps its own
    When <page> saves the seller's ad server as "__no_such_ad_server__"
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field   | text                                          |
      | <field> | <field>: names no ad server this seller runs  |
    And the seller's ad server is built as "mock" with:
      | field      | value |
      | currencies | None  |

    Examples:
      | page                        | field        |
      | the adapter settings script | adapter_type |
      | the settings page script    | adapter      |

  # A value the ad server's settings refuse is answered with the field the caller posted, under the
  # name it was posted by, never as a server error. A setting of another ad server is one of them:
  # storing nothing for it silently would tell the caller it was saved.
  @T-ADMIN-REFUSAL-079 @json @create-tenant @adapter
  Scenario Outline: A tenant created with an ad-server setting that can't be stored is refused for that field - <posted>
    When the tenant management API is asked to create a tenant with <posted>
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field   | text              |
      | <field> | <field>: <reason> |
    And that tenant is not stored

    Examples:
      | posted                                                                         | field                        | reason                           |
      | {"ad_server": "google_ad_manager", "gam_network_code": {"id": 1}}              | gam_network_code             | This field is the wrong type.    |
      | {"ad_server": "google_ad_manager", "gam_manual_approval_required": null}       | gam_manual_approval_required | This field is the wrong type.    |
      | {"ad_server": "google_ad_manager", "gam_refresh_token": 5}                     | gam_refresh_token            | This field is the wrong type.    |
      | {"ad_server": "mock", "gam_network_code": "12345678"}                          | gam_network_code             | This field is not accepted here. |

  @T-ADMIN-REFUSAL-080 @json @adapter
  Scenario Outline: An update of <tenant> with an ad-server setting that can't be stored is refused for that field - <posted>
    Given <tenant>
    When the tenant management API updates that tenant's ad server with <posted>
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field          | text                             |
      | adapter_config | adapter_config.<field>: <reason> |
    And that tenant's ad server is built as "<ad_server>" with:
      | field                    | value |
      | manual_approval_required | false |

    Examples:
      | tenant                                                                          | posted                                 | field                        | reason                           | ad_server         |
      | another tenant of this seller, signed in to Google Ad Manager with an OAuth token | {"gam_trafficker_id": [1]}             | gam_trafficker_id            | This field is the wrong type.    | google_ad_manager |
      | another tenant of this seller, signed in to Google Ad Manager with an OAuth token | {"gam_manual_approval_required": null} | gam_manual_approval_required | This field is the wrong type.    | google_ad_manager |
      | another tenant of this seller, signed in to Google Ad Manager with an OAuth token | {"mock_manual_approval": true}         | mock_manual_approval         | This field is not accepted here. | google_ad_manager |
      | another tenant of this seller                                                   | {"gam_network_code": "12345678"}       | gam_network_code             | This field is not accepted here. | mock              |
      | another tenant of this seller                                                   | {"gam_refresh_token": ""}              | gam_refresh_token            | This field is not accepted here. | mock              |

  # The update's adapter_config is the settings by name: a JSON object. Anything else is refused
  # for that field, as a body that is not an object is, and the stored settings are kept.
  @T-ADMIN-REFUSAL-082 @json @adapter
  Scenario Outline: An update whose adapter_config is not an object is refused for that field - <posted>
    Given another tenant of this seller, signed in to Google Ad Manager with an OAuth token
    When the tenant management API updates that tenant's ad server with <posted>
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field          | text                                 |
      | adapter_config | adapter_config must be a JSON object |
    And that tenant's ad server is built as "google_ad_manager" with:
      | field         | value          |
      | trafficker_id | bdd_trafficker |

    Examples:
      | posted     |
      | "12345678" |
      | [1]        |
      | null       |

  @T-ADMIN-REFUSAL-081 @json @adapter
  Scenario: An update of the ad-server settings of a tenant with no ad server chosen is refused as a conflict
    Given another tenant of this seller, with no ad server chosen
    When the tenant management API updates that tenant's ad server with {"gam_network_code": "12345678"}
    Then the page returns status 409
    And the JSON error is the "AdServerNotChosen" refusal
