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
      | field           | text                                              |
      | axe_include_key | axe_include_key: This field is not accepted here. |
      | axe_macro_key   | axe_macro_key: This field is not accepted here.   |

  # A page that needs the seller's ad server refuses a seller with none, or with an unknown one,
  # with one refusal per record state (owner ruling 2026-12-20): no record, AdServerNotChosen; a
  # record naming an ad server this seller doesn't run, AdServerNotAvailable. Stored settings its
  # ad server's settings don't accept are an ad server not configured (owner ruling 2026-12-23),
  # AdServerNotConfigured, where a page answered CONFIGURATION_ERROR, a buyer's code. The error page
  # links back to the ad-server settings, where the record is repaired. Every page asks the one gate
  # (route_connection) and the admin error handler answers, so the rows differ by record state
  # alone. The product forms are chosen by the ad server, and a product saved for an ad server the
  # seller doesn't run is one every tool refuses. The targeting browser shows the AXE keys of the
  # connection its route names; it showed no keys for a seller with no record. The GAM reporting
  # page and the targeting browser show what only a configured ad server has (its reports, the
  # targeting it synced), so they also refuse a Google Ad Manager with no network code or
  # credential yet, AdServerNotConfigured: route_connection answers a configured connection
  # alone. The reporting page rendered for it, and every report it fetched answered 409.
  @T-ADMIN-ADSETTINGS-006
  Scenario Outline: The seller's <page> refuses a seller with <record>, linking to the ad-server settings
    Given the seller has a product
    And <record_state>
    When the operator opens the seller's <page>
    Then the page returns status 409
    And the page shows the "<refusal>" refusal
    And the page links back to the seller's ad-server settings

    Examples:
      | page               | record               | record_state                                           | refusal                 |
      | dashboard          | no ad-server record  | the tenant has no ad server configuration              | AdServerNotChosen       |
      | dashboard          | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server  | AdServerNotAvailable    |
      | add product form   | no ad-server record  | the tenant has no ad server configuration              | AdServerNotChosen       |
      | add product form   | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server  | AdServerNotAvailable    |
      | product edit form  | no ad-server record  | the tenant has no ad server configuration              | AdServerNotChosen       |
      | product edit form  | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server  | AdServerNotAvailable    |
      | GAM reporting page | no ad-server record  | the tenant has no ad server configuration              | AdServerNotChosen       |
      | GAM reporting page | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server  | AdServerNotAvailable    |
      | dashboard          | unreadable settings  | the seller's stored ad-server settings do not validate | AdServerNotConfigured   |
      | GAM reporting page | unreadable settings  | the seller's stored ad-server settings do not validate | AdServerNotConfigured   |
      | targeting browser  | no ad-server record  | the tenant has no ad server configuration              | AdServerNotChosen       |
      | targeting browser  | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server  | AdServerNotAvailable    |
      | targeting browser  | unreadable settings  | the seller's stored ad-server settings do not validate | AdServerNotConfigured   |
      | GAM reporting page | an unconfigured GAM  | the seller runs the "google_ad_manager" ad server      | AdServerNotConfigured   |
      | targeting browser  | an unconfigured GAM  | the seller runs the "google_ad_manager" ad server      | AdServerNotConfigured   |

  # A seller whose ad server is configured (a network code and a credential) sees the targeting
  # browser with the AXE keys that connection's settings hold (AdServerConnection.settings); the
  # page hands them to its script. It answered 500 for every seller with a record while it read the
  # record after its session closed.
  @T-ADMIN-ADSETTINGS-038
  Scenario: The seller's targeting browser shows the AXE keys its Google Ad Manager settings hold
    Given the seller runs the "google_ad_manager" ad server with:
      | field           | value             |
      | network_code    | 12345678          |
      | auth            | bdd-refresh-token |
      | axe_include_key | bdd_axe_i         |
      | axe_exclude_key | bdd_axe_e         |
      | axe_macro_key   | bdd_axe_m         |
    When the operator opens the seller's targeting browser
    Then the page returns status 200
    And the targeting browser shows the AXE keys:
      | key     | value     |
      | include | bdd_axe_i |
      | exclude | bdd_axe_e |
      | macro   | bdd_axe_m |

  # The reporting page is Google Ad Manager's, so a seller running another ad server is refused as
  # GAM's other routes refuse it (T-ADMIN-REFUSAL-070): its ad server doesn't report this way. Its
  # record needs no repair, so the page links back to the seller's dashboard.
  @T-ADMIN-ADSETTINGS-007
  Scenario: The GAM reporting page refuses a seller running another ad server, linking to its dashboard
    Given the seller runs the "mock" ad server
    When the operator opens the seller's GAM reporting page
    Then the page returns status 409
    And the page shows the "AdServerOperationUnsupported" refusal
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
      | no ad-server record  | the tenant has no ad server configuration             | AdServerNotChosen  |
      | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server | AdServerNotAvailable |

  # A new product starts with the configuration its seller's ad server seeds (#2523): Google Ad
  # Manager seeds its line-item defaults with a creative placeholder per slot the product's formats
  # state; the mock seeds none, since it reads none of GAM's keys. The add form declares an image
  # of 300x250.
  @T-ADMIN-ADSETTINGS-032
  Scenario Outline: A product saved for a seller running <ad_server> starts with the configuration that ad server seeds
    Given the seller holds a verified property of publisher "seeded-config-psatest.com"
    And the seller runs the "<ad_server>" ad server
    When the operator submits the add product form for "seeded-config-psatest.com:all_inventory" with:
      | field      | value               |
      | product_id | bdd_seeded_config   |
      | name       | Seeded Config Probe |
    Then product "bdd_seeded_config" is stored with <configuration>

    Examples:
      | ad_server         | configuration                                                  |
      | mock              | no ad-server configuration                                     |
      | google_ad_manager | Google Ad Manager's line-item defaults and a 300x250 placeholder |

  # A product is stored only with a configuration its seller's ad server can book: the save asks
  # the ad server the question create_media_buy asks before booking (validate_product_config), so
  # no buyer meets a stored configuration the ad server refuses (@T-UC-002-local-gam-product-config-refused).
  # Google Ad Manager books a line item at a priority from 1 to 16.
  @T-ADMIN-ADSETTINGS-041
  Scenario: A product saved with a configuration its seller's ad server cannot book is refused, and not stored
    Given the seller holds a verified property of publisher "refused-config-psatest.com"
    And the seller runs the "google_ad_manager" ad server
    When the operator submits the add product form for "refused-config-psatest.com:all_inventory" with:
      | field      | value                |
      | product_id | bdd_refused_config   |
      | name       | Refused Config Probe |
      | priority   | 99                   |
    Then the page returns status 400
    And the page shows the "InvalidFormInput" refusal
    And the page contains "priority must be an integer between 1 and 16"
    And no product "bdd_refused_config" is stored

  # A tenant gets its ad server the way an existing tenant changes it: every route that creates one
  # stores the posted settings through the adapter's own Settings, which say what a value may be.
  # Google Ad Manager's ids are numbers, and an API caller may send one as a number.
  @T-ADMIN-ADSETTINGS-009 @create-tenant
  Scenario Outline: A tenant <route> creates runs the ad server it was created with - <posted>
    When <route> is asked to create a tenant with <posted>
    Then that tenant is stored
    And that tenant's ad server is built as "<ad_server>" with:
      | field     | value   |
      | <setting> | <value> |

    Examples:
      | route                     | posted                                                                           | ad_server         | setting            | value     |
      | the tenant management API | {"ad_server": "google_ad_manager", "gam_network_code": 12345678}                 | google_ad_manager | network_code       | 12345678  |
      | the tenant management API | {"ad_server": "google_ad_manager", "gam_trafficker_id": 7654321}                 | google_ad_manager | trafficker_id      | 7654321   |
      | the tenant management API | {"ad_server": "google_ad_manager", "gam_refresh_token": "bdd-token"}             | google_ad_manager | auth.refresh_token | bdd-token |
      | the tenant management API | {"ad_server": "mock"}                                                            | mock              | currencies         | None      |
      | the create tenant form    | {"ad_server": "google_ad_manager", "gam_network_code": "12345678"}               | google_ad_manager | network_code       | 12345678  |
      | the create tenant form    | {"ad_server": "google_ad_manager", "gam_refresh_token": "bdd-token"}             | google_ad_manager | auth.refresh_token | bdd-token |
      | signup                    | {"adapter": "google_ad_manager"}                                                 | google_ad_manager | network_code       | None      |

  # A tenant created with no ad server has chosen none: no record is written, and its pages and
  # tools refuse it until its operator chooses one.
  @T-ADMIN-ADSETTINGS-028 @create-tenant
  Scenario: A tenant the create tenant form creates with no ad server has chosen none
    When the create tenant form is asked to create a tenant with {}
    Then that tenant is stored
    And that tenant has chosen no ad server

  # The API's update stores its values through the same settings, and keeps those it does not name.
  @T-ADMIN-ADSETTINGS-010 @json
  Scenario: A number the tenant management API updates a setting with is stored as the setting's text
    Given another tenant of this seller, signed in to Google Ad Manager with an OAuth token
    When the tenant management API updates that tenant's ad server with {"gam_network_code": 12345678}
    Then the page returns status 200
    And that tenant's ad server is built as "google_ad_manager" with:
      | field         | value          |
      | network_code  | 12345678       |
      | trafficker_id | bdd_trafficker |

  # A blank or null refresh token removes the OAuth token. A tenant signed in with a service
  # account has none to remove, and its key can't be read back from the seller, so the key is kept.
  @T-ADMIN-ADSETTINGS-011 @json
  Scenario Outline: A blank refresh token sent to the tenant management API removes an OAuth token and nothing else - <credential>, <token>
    Given another tenant of this seller, signed in to Google Ad Manager with <credential>
    When the tenant management API updates that tenant's ad server with {"gam_refresh_token": <token>}
    Then the page returns status 200
    And that tenant's ad server is built as "google_ad_manager" with:
      | field     | value   |
      | <setting> | <value> |

    Examples:
      | credential        | token | setting     | value           |
      | a service account | ""    | auth.method | service_account |
      | a service account | " "   | auth.method | service_account |
      | a service account | null  | auth.method | service_account |
      | an OAuth token    | ""    | auth        | None            |
      | an OAuth token    | " "   | auth        | None            |

  # The adapter settings route stores GAM's settings too, under the same rule (@T-ADMIN-ADSETTINGS-011):
  # a blank refresh token removes an OAuth token and keeps a service account's key, the same key.
  @T-ADMIN-ADSETTINGS-039 @json @adapter-config
  Scenario Outline: A blank refresh token sent to the adapter settings removes an OAuth token and nothing else - <credential>, <token>
    Given <signed in>
    When the adapter settings save the body {"adapter_type": "google_ad_manager", "config": {"gam_refresh_token": <token>}}
    Then the page returns status 200
    And the seller's ad server is built as "google_ad_manager" with:
      | field     | value   |
      | <setting> | <value> |

    Examples:
      | credential        | signed in                                                                                                    | token | setting           | value                                  |
      | a service account | the tenant is onboarded to Google Ad Manager with the service account "bdd-seller@bdd.iam.gserviceaccount.com" | ""    | auth.client_email | bdd-seller@bdd.iam.gserviceaccount.com |
      | a service account | the tenant is onboarded to Google Ad Manager with the service account "bdd-seller@bdd.iam.gserviceaccount.com" | " "   | auth.client_email | bdd-seller@bdd.iam.gserviceaccount.com |
      | an OAuth token    | the tenant is onboarded to Google Ad Manager                                                                 | ""    | auth              | None                                   |
      | an OAuth token    | the tenant is onboarded to Google Ad Manager                                                                 | " "   | auth              | None                                   |

  # The business-rules form also sets the ad server's approval setting. A tenant whose ad-server
  # settings the factory refuses has the whole form refused, before any of it is stored: the
  # settings are read before the policies are written, so the operator never gets an error for a
  # form that was half saved.
  @T-ADMIN-ADSETTINGS-042 @json
  Scenario Outline: The business-rules form is refused, and nothing of it stored, for a seller whose ad-server settings are refused - <state>
    Given <seller>
    When the settings page posts the business rules form by fetch with:
      | field                 | value                         |
      | order_name_template   | BDD unsaved {campaign_name}   |
      | human_review_required | true                          |
    Then the JSON error is the "<refusal>" refusal
    And the seller's stored order name template is not "BDD unsaved {campaign_name}"

    Examples:
      | state                | seller                                                 | refusal               |
      | an unknown ad server | the seller runs the "__no_such_ad_server__" ad server  | AdServerNotAvailable  |
      | unreadable settings  | the seller's stored ad-server settings do not validate | AdServerNotConfigured |

  # The GAM page takes the settings gam.Settings declares an operator posts under their own names
  # (POSTED_AS_NAMED). One the save leaves out keeps its value: the page's network-code save sends
  # the network code alone, and keeps the trafficker, the naming template and the AXE keys.
  @T-ADMIN-ADSETTINGS-043 @json
  Scenario: A GAM page save that names only the network code keeps the seller's other GAM settings
    Given the seller runs the "google_ad_manager" ad server with:
      | field               | value               |
      | network_code        | 12345678            |
      | trafficker_id       | 7654321             |
      | order_name_template | BDD {campaign_name} |
      | axe_include_key     | bdd_axe_include     |
    When the settings page saves the seller's GAM configuration with:
      | field        | value           |
      | auth_method  | service_account |
      | network_code | 87654321        |
    Then the page returns status 200
    And the seller's ad server is built as "google_ad_manager" with:
      | field               | value               |
      | network_code        | 87654321            |
      | trafficker_id       | 7654321             |
      | order_name_template | BDD {campaign_name} |
      | axe_include_key     | bdd_axe_include     |

  # The tenant management API's hard delete removes a tenant with every row it holds. A package
  # names its buy by (media_buy_id, tenant_id) and books its product by a key that refuses
  # deleting a booked product (fk_media_packages_product, #2964), so the delete removes the
  # packages before the buys and the products. A tenant holding a booked buy is the case that key
  # changes.
  @T-ADMIN-ADSETTINGS-044 @json
  Scenario: The tenant management API hard-deletes a tenant that holds a booked media buy
    Given another tenant of this seller
    And that tenant holds a media buy whose package books one of its products
    When the tenant management API hard-deletes that tenant
    Then the page returns status 200
    And that tenant, its products, its media buys and their packages are gone

  # The GAM page stores its settings under the same rule: a service-account save with no key keeps
  # a service account's key, which can't be read back from the seller to be entered again, and
  # removes an OAuth token, which is not a service account's credential.
  @T-ADMIN-ADSETTINGS-040 @json
  Scenario Outline: A service-account save on the GAM page with no key keeps a service account's key and removes an OAuth token - <credential>
    Given another tenant of this seller, signed in to Google Ad Manager with <credential>
    When the settings page saves that tenant's GAM configuration with:
      | field         | value           |
      | auth_method   | service_account |
      | network_code  | 12345678        |
      | trafficker_id | 7654321         |
    Then the page returns status 200
    And that tenant's ad server is built as "google_ad_manager" with:
      | field     | value   |
      | <setting> | <value> |

    Examples:
      | credential        | setting     | value           |
      | a service account | auth.method | service_account |
      | an OAuth token    | auth        | None            |

  # Google takes seconds to create the account and its key. What another operator saves in that
  # time is stored when the key arrives, so storing the key changes the credential alone. Google's
  # IAM service has no stand-in the live server could be pointed at, so this runs in process. The
  # seller's GAM holds a network code and no credential, so it is not configured yet: creating its
  # account reads the stored settings (stored_connection), which a seller in setup has.
  @T-ADMIN-ADSETTINGS-012 @json @gam-service-account
  Scenario: A setting saved while Google creates the seller's service account is kept
    Given the seller runs the "google_ad_manager" ad server with:
      | field        | value    |
      | network_code | 12345678 |
    And Google creates service accounts, and before it answers the settings page saves the seller's ad server as "google_ad_manager" with:
      | field             | value   |
      | gam_trafficker_id | 7654321 |
    When the settings page creates a GAM service account
    Then the page returns status 200
    And the seller's ad server is built as "google_ad_manager" with:
      | field         | value           |
      | network_code  | 12345678        |
      | trafficker_id | 7654321         |
      | auth.method   | service_account |

  # What a value may be is the settings' own rule, so it holds on every route that stores one.
  @T-ADMIN-ADSETTINGS-013 @json @adapter-config
  Scenario: A network currency is stored as its code, whichever route saves it
    When the adapter settings save a "google_ad_manager" config with "network_currency" set to " eur "
    Then the page returns status 200
    And the seller's ad server is built as "google_ad_manager" with:
      | field            | value |
      | network_currency | EUR   |

  # A currency is its three-letter ISO 4217 code. A value that isn't one is refused for its field,
  # never cut to three letters: "US Dollar" stored as "US " would refuse every buy in dollars.
  @T-ADMIN-ADSETTINGS-030 @json @adapter-config
  Scenario Outline: A network currency that is not a three-letter code is refused, and nothing is stored - <posted>
    When the adapter settings save a "google_ad_manager" config with "network_currency" set to "<posted>"
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field  | text                                                                      |
      | config | config.network_currency: This field does not match the required pattern. |
    And the seller's ad server is built as "mock" with:
      | field                    | value |
      | manual_approval_required | false |

    Examples:
      | posted    |
      | US Dollar |
      | US        |

  # The same page without its script posts a form, where a ticked box is "on" and an unticked one
  # is absent.
  @T-ADMIN-ADSETTINGS-014
  Scenario Outline: The settings page posted as a form saves a <box> manual approval box
    Given the seller runs the "mock" ad server with:
      | field                    | value    |
      | manual_approval_required | <before> |
    When the settings page's form saves the seller's ad server with <posted>
    Then the seller's ad server is built as "mock" with:
      | field                    | value   |
      | manual_approval_required | <after> |

    Examples:
      | box      | before | posted                                            | after |
      | ticked   | false  | {"adapter": "mock", "mock_manual_approval": "on"} | true  |
      | unticked | true   | {"adapter": "mock"}                               | false |

  # The page's script sends JSON, and only the settings the operator changed: the GAM setup form
  # its connection fields, the targeting browser one AXE key. Neither has an approval box, so a
  # setting the save does not name keeps its value, as every other setting does.
  @T-ADMIN-ADSETTINGS-015 @json
  Scenario Outline: A save from the settings page's script that sends no approval setting keeps it - <save>
    Given the seller runs the "google_ad_manager" ad server with:
      | field                    | value    |
      | network_code             | 12345678 |
      | manual_approval_required | true     |
    When the settings page saves the seller's ad server as "google_ad_manager" with:
      | field   | value   |
      | <field> | <value> |
    Then the page returns status 200
    And the seller's ad server is built as "google_ad_manager" with:
      | field                    | value   |
      | <setting>                | <value> |
      | manual_approval_required | true    |

    Examples:
      | save                            | field             | value    | setting         |
      | the GAM setup form              | gam_trafficker_id | 7654321  | trafficker_id   |
      | the targeting browser's AXE key | axe_include_key   | audience | axe_include_key |

  # The adapter settings route reads a JSON object whose config is the settings by name, as the
  # tenant management API reads its adapter_config (@T-ADMIN-REFUSAL-082). A body or a config that
  # is not an object is refused for that field, and the stored settings are kept.
  @T-ADMIN-ADSETTINGS-016 @json @adapter-config
  Scenario Outline: An adapter settings save whose <field> is not a JSON object is refused for that field - <posted>
    Given the seller runs the "mock" ad server with:
      | field                    | value |
      | manual_approval_required | true  |
    When the adapter settings save the body <posted>
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field   | text                          |
      | <field> | <field> must be a JSON object |
    And the seller's ad server is built as "mock" with:
      | field                    | value |
      | manual_approval_required | true  |

    Examples:
      | posted                                    | field  |
      | [1]                                       | body   |
      | "mock"                                    | body   |
      | {"adapter_type": "mock", "config": [1]}   | config |
      | {"adapter_type": "mock", "config": null}  | config |

  # The sync API's two lists run over every active seller whose configured ad server syncs
  # inventory: the tenants it syncs, and those whose last completed sync is more than a day old.
  # A seller whose ad server can't be resolved is listed in both with the refusal's code, under
  # the same names as the other rows of its list. A seller whose ad server doesn't sync inventory,
  # isn't configured, or is inactive is not this API's, and is in neither list. The lists hold
  # every seller in the database, so each Then reads the rows of this scenario's sellers.
  @T-ADMIN-ADSETTINGS-017 @json @sync-api
  Scenario: The sync API lists the sellers it syncs, and each one it refuses, under one shape per list
    Given the seller has other tenants:
      | name             | ad server                               |
      | Configured GAM   | google_ad_manager, configured           |
      | Unconfigured GAM | google_ad_manager                       |
      | Mock Seller      | mock                                    |
      | Inactive GAM     | google_ad_manager, configured, inactive |
      | Unknown Seller   | __no_such_ad_server__                   |
    When the sync API lists the tenants it syncs
    Then the page returns status 200
    And the listed rows of those tenants are:
      | tenant         | row                                                                                                                                         |
      | Configured GAM | {"name": "Configured GAM", "subdomain": "{subdomain}", "has_adapter_config": true, "last_sync": null, "gam_network_code": "11112222"} |
      | Unknown Seller | {"name": "Unknown Seller", "error_code": "AdServerNotAvailable"}                                                                    |
    When the sync API reports its statistics
    Then the page returns status 200
    And the stale rows of those tenants are:
      | tenant         | row                                                                                         |
      | Configured GAM | {"tenant_name": "Configured GAM", "last_sync": null}                                        |
      | Unknown Seller | {"tenant_name": "Unknown Seller", "last_sync": null, "error_code": "AdServerNotAvailable"}  |

  # The sync API's inventory sync asks the tenant's adapter for it (adapter.inventory_sync). An
  # inventory sync stores the custom targeting keys and fetches no values: a page reads a key's
  # values from GAM live when it asks for them, as the full sync and the inventory page's sync
  # already do. On main the route passed its limit by position into the flag that fetches values,
  # so every inventory sync fetched every key's values, up to 1000 each.
  @T-ADMIN-ADSETTINGS-018 @json @sync-api @gam
  Scenario: The sync API's inventory sync stores the custom targeting keys and fetches none of their values
    Given another tenant of this seller, on Google Ad Manager on a network its credentials reach
    When the sync API syncs that tenant's inventory
    Then the page returns status 200
    And the sync job's summary loads the custom targeting values on demand, having fetched none

  # A limit bounds what a sync fetches, and only a selective sync fetches values or bounds audience
  # segments. A full or inventory sync fetches neither, so a limit posted for one would be taken and
  # not applied. It is refused for its field, and no sync runs.
  @T-ADMIN-ADSETTINGS-021 @json @sync-api @gam
  Scenario Outline: The sync API refuses a limit posted for a sync that applies none - <sync_type>, <field>
    Given another tenant of this seller, on Google Ad Manager on a network its credentials reach
    When the sync API runs a "<sync_type>" sync of that tenant with "<field>" set to 5
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field   | text                                     |
      | <field> | <field> applies to a selective sync only |
    And the sync API's history of that tenant lists no sync job

    Examples:
      | sync_type | field                  |
      | full      | custom_targeting_limit |
      | inventory | custom_targeting_limit |
      | targeting | custom_targeting_limit |
      | full      | audience_segment_limit |
      | inventory | audience_segment_limit |

  # The sync API checks what it is sent before it asks the ad server: a kind list that is a string
  # would be read letter by letter, a limit in text would fail after the calls were made, and the
  # string "false" would count as forcing the sync.
  @T-ADMIN-ADSETTINGS-029 @json @sync-api @gam
  Scenario Outline: The sync API refuses a value that is not of its field's type - <field>
    Given another tenant of this seller, on Google Ad Manager on a network its credentials reach
    When the sync API is sent the body '<body>' for that tenant
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field   | text   |
      | <field> | <text> |
    And the sync API's history of that tenant lists no sync job

    Examples:
      | field                  | body                                                                                            | text                                                                                               |
      | sync_types             | {"sync_type": "selective", "sync_types": "ad_units"}                                            | sync_types must be a list drawn from ad_units, placements, labels, custom_targeting, audience_segments |
      | sync_types             | {"sync_type": "selective", "sync_types": ["ad_unit"]}                                           | sync_types must be a list drawn from ad_units, placements, labels, custom_targeting, audience_segments |
      | custom_targeting_limit | {"sync_type": "selective", "sync_types": ["custom_targeting"], "custom_targeting_limit": "many"} | custom_targeting_limit must be a number                                                            |
      | custom_targeting_limit | {"sync_type": "selective", "sync_types": ["custom_targeting"], "custom_targeting_limit": 0}      | custom_targeting_limit must be at least 1                                                          |
      | audience_segment_limit | {"sync_type": "selective", "sync_types": ["audience_segments"], "audience_segment_limit": -5}   | audience_segment_limit must be at least 1                                                          |
      | force                  | {"sync_type": "inventory", "force": "false"}                                                    | force must be true or false                                                                        |

  # The inventory page's sync applies no limit in any mode: its background sync fetches no
  # custom targeting values and bounds no audience segments. A limit posted to it is refused the
  # same way, and no sync runs. The page's selective-sync dialog no longer offers the two fields.
  @T-ADMIN-ADSETTINGS-022 @json @gam
  Scenario Outline: The inventory page's sync refuses a limit it would not apply - <field>
    Given another tenant of this seller, on Google Ad Manager on a network its credentials reach
    When the inventory page's sync of that tenant is asked for with "<field>" set to 5
    Then the page returns status 400
    And the JSON error is the "InvalidFormInput" refusal
    And the JSON issues are:
      | field   | text                                     |
      | <field> | <field> applies to a selective sync only |
    And the sync API's history of that tenant lists no sync job

    Examples:
      | field                  |
      | custom_targeting_limit |
      | audience_segment_limit |

  # Test Connection lists the advertisers of the network the tested credentials reach, through
  # the adapter built for those credentials before they are saved (AdServerConnection.unsaved, then
  # list_advertisers), as the advertiser list does for saved ones. In-process GAM is the stand-in
  # network; on e2e it is the configured network.
  @T-ADMIN-ADSETTINGS-019 @json @connection-test @gam
  Scenario: A GAM connection test lists the advertisers of the network the tested credentials reach
    Given another tenant of this seller, on Google Ad Manager on a network its credentials reach
    When the settings page tests that tenant's GAM connection with its service account
    Then the page returns status 200
    And the JSON response has "success" as true
    And the connection test lists the advertiser that network holds

  # A service account key saved on the GAM configuration page is the credential the seller's GAM
  # adapter signs in with (gam/auth.py _get_service_account_credentials). The record read back
  # builds gam.Adapter with the factory's real builders, not a stand-in, and that adapter reads the
  # network: it lists the network's advertisers. The tenant starts on GAM signed in by OAuth, so a
  # save that changed nothing would build an adapter that signs in by refresh token. No OAuth client
  # takes part. In-process GAM is the stand-in network; on e2e it is the configured network
  # (ToolingSettings.gam_suite_network), and Google answers the configured key.
  @T-ADMIN-ADSETTINGS-031 @json @gam
  Scenario: A GAM service account saved on the configuration page builds the GAM adapter, which reads the network
    Given another tenant of this seller, signed in to Google Ad Manager with an OAuth token
    When the GAM configuration page saves that tenant's service account key for a network it reaches
    Then the page returns status 200
    And that tenant's ad server is built as "google_ad_manager" with:
      | field       | value           |
      | auth.method | service_account |
    And that tenant's GAM adapter, built from its saved settings, lists the advertiser that network holds

  # A new tenant's principal is the advertiser of the ad server the tenant runs: its platform
  # mapping names that ad server's id, the key the adapter reads, with the advertiser chosen per
  # principal in the Admin UI (default_platform_mappings, the one writer of it). Signup's form
  # chooses Google Ad Manager. On main signup wrote a mapping of its own under the mock whatever
  # ad server was chosen, so a GAM seller's first principal named no GAM advertiser.
  @T-ADMIN-ADSETTINGS-020 @create-tenant
  Scenario Outline: The principal of a tenant <route> creates is mapped to the ad server it runs - <ad_server>
    When <route> is asked to create a tenant with <posted>
    Then that tenant is stored
    And that tenant's one principal is mapped to the "<ad_server>" ad server alone
    And that principal's advertiser on that ad server is still to be chosen

    Examples:
      | route                     | posted                             | ad_server         |
      | signup                    | {"adapter": "google_ad_manager"}   | google_ad_manager |
      | signup                    | {"adapter": "mock"}                | mock              |
      | the tenant management API | {"ad_server": "google_ad_manager"} | google_ad_manager |

  # The seller's settings page answers whether the seller runs Google Ad Manager from the
  # record: a record naming Google Ad Manager's id is a GAM seller, so the page marks the GAM
  # card current and shows the inventory sync status. The mock record is the control.
  @T-ADMIN-ADSETTINGS-024
  Scenario: The settings page of a seller whose record names Google Ad Manager shows it runs Google Ad Manager
    Given the seller runs the "google_ad_manager" ad server
    When the operator opens the seller's settings page
    Then the page returns status 200
    And the settings page marks the Google Ad Manager card as the current ad server
    And the settings page shows the inventory sync status
    And the settings page tells its script the seller runs Google Ad Manager

  @T-ADMIN-ADSETTINGS-025
  Scenario: The settings page of a seller whose record names the mock ad server does not show Google Ad Manager
    Given the seller runs the "mock" ad server
    When the operator opens the seller's settings page
    Then the page returns status 200
    And the settings page does not mark the Google Ad Manager card as the current ad server
    And the settings page does not show the inventory sync status
    And the settings page tells its script the seller does not run Google Ad Manager

  # Both orders sync routes, the sync API's and the orders browser's, answer a sync GAM completed
  # with the recorded job in the sync API's job shape: the answer the status route gives for the
  # same job, so its id, its status and the sync's summary beside the job's own fields. The
  # tenant's network is the stand-in, which holds no orders and no line items. Graded in process
  # only: the configured network's orders sync reads every order and line item in one request,
  # which doesn't finish within the admin client's read timeout (complete_orders_sync).
  @T-ADMIN-ADSETTINGS-035 @json @sync-api @gam
  Scenario: The sync API answers an orders sync GAM completed with its recorded job
    Given another tenant of this seller, on Google Ad Manager on a network its credentials reach
    When the sync API runs that tenant's orders sync to completion
    Then the page returns status 200
    And the JSON answer is that tenant's completed orders sync job, triggered by "api", as the status route answers it

  @T-ADMIN-ADSETTINGS-036 @json @gam
  Scenario: The orders browser answers an orders sync GAM completed with its recorded job
    Given another tenant of this seller, on Google Ad Manager on a network its credentials reach
    When the orders browser runs that tenant's orders sync to completion
    Then the page returns status 200
    And the JSON answer is that tenant's completed orders sync job, triggered by "admin_ui", as the status route answers it

  # A full sync runs the inventory sync and then the orders sync, and its recorded job's summary
  # carries what the orders sync read: the orders and line items the ad server holds, each stored
  # for the order reads. The stand-in network holds one order with one line item. Graded in process
  # only, as the orders sync routes are: the configured network's orders sync doesn't finish within
  # the admin client's read timeout (complete_full_sync).
  @T-ADMIN-ADSETTINGS-037 @json @sync-api @gam
  Scenario: A full sync's recorded job carries the orders the ad server returned
    Given another tenant of this seller, on Google Ad Manager on a network its credentials reach
    And that tenant's network holds order "7100001" with line item "7200001"
    When the sync API runs that tenant's full sync to completion
    Then the page returns status 200
    And the JSON answer is that tenant's completed full sync job, its orders summary counting 1 order and 1 line item
    And the sync API answers that tenant's stored order "7100001" with the one line item "7200001"

  # The chooser shows each ad server this seller runs as that ad server's own card
  # (adapters/<id>/chooser_card.html), and marks the one the seller's record names.
  @T-ADMIN-ADSETTINGS-033
  Scenario Outline: The settings page shows a card for each ad server, marking the seller's - <ad_server>
    Given the seller runs the "<ad_server>" ad server
    When the operator opens the seller's settings page
    Then the page returns status 200
    And the settings page shows the ad-server cards "google_ad_manager, mock", marking "<ad_server>" current

    Examples:
      | ad_server         |
      | mock              |
      | google_ad_manager |

  # A principal's registration with an ad server shows as that ad server's own badge
  # (adapters/<id>/registration_badge.html).
  @T-ADMIN-ADSETTINGS-034
  Scenario Outline: An advertiser registered with the mock ad server shows the mock's badge - <registration>
    Given the seller runs the "mock" ad server
    And the seller has an advertiser "bdd_mock_buyer" registered with the platform mappings <mappings>
    When the operator opens the seller's settings page
    Then the page returns status 200
    And the settings page shows advertiser "bdd_mock_buyer" with the platform badges "<badges>"

    Examples:
      | registration     | mappings                                  | badges           |
      | an advertiser id | {"mock": {"advertiser_id": "mock_adv_1"}} | Mock: mock_adv_1 |
      | no advertiser id | {"mock": {"enabled": true}}               | Mock             |

  # A tenant's public landing page, at the host it declares, shows the pending page until its ad
  # server is configured: for Google Ad Manager, a network code AND a credential. A tenant whose
  # record names an ad server this seller doesn't run is refused, and the visitor sees that refusal,
  # with its status (owner ruling 2026-12-20). The configured page names the tenant, so a crash page,
  # which is also not the pending page, fails the configured row.
  @T-ADMIN-ADSETTINGS-026
  Scenario Outline: A tenant's landing page is pending until its ad server is configured - <state>
    Given the deployment serves many tenants
    And another tenant of this seller named "Readiness Publisher", <state>
    When a visitor opens that tenant's landing page
    Then the page returns status 200
    And the landing page <shows> the pending configuration notice
    And the landing page names "Readiness Publisher"

    Examples:
      | state                                                       | shows         |
      | on Google Ad Manager with a network code and no credential | shows         |
      | on Google Ad Manager with a credential and no network code | shows         |
      | on Google Ad Manager with a network code and a credential  | does not show |

  # The landing page of a tenant the factory refuses shows that refusal, one per record state, as the
  # admin pages do (T-ADMIN-ADSETTINGS-006): stored settings that do not validate are an ad server
  # not configured (owner ruling 2026-12-23), where the page answered 500.
  @T-ADMIN-ADSETTINGS-027
  Scenario Outline: A tenant with <record> shows the refusal on its landing page
    Given the deployment serves many tenants
    And another tenant of this seller named "Readiness Publisher", <state>
    When a visitor opens that tenant's landing page
    Then the page returns status 409
    And the landing page shows the "<refusal>" refusal

    Examples:
      | record               | state                                                  | refusal               |
      | an unknown ad server | whose ad server is "__no_such_ad_server__"             | AdServerNotAvailable  |
      | no ad-server record  | with no ad server                                      | AdServerNotChosen     |
      | unreadable settings  | whose stored ad-server settings do not validate        | AdServerNotConfigured |
