# Hand-authored feature, not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: one factory builds every ad-server adapter from the tenant's adapter_config
# record (#2523, RFC #2529 §3), and nothing falls back to the mock adapter.
#
# get_products: a product that declares no channels or no delivery measurement takes the
# defaults of the adapter its tenant's record names. AdCP 3.2.7 core/product-filters.json
# `channels`: "Filter by advertising channels"; core/product.json `delivery_measurement`:
# "Measurement vendors and methodology for delivery metrics". The adapters declare different
# defaults (src/adapters/mock_ad_server.py, google_ad_manager.py, kevel.py), so each example
# fails when the defaults come from anywhere but the record. The product_filter_behavior
# storyboard grades the channel filter on products that declare their channels, so the
# adapter-default fallback is ungraded by the storyboards.
#
# create_media_buy on a production account builds the adapter the record names. A Kevel record
# with no credentials, for a principal with no Kevel advertiser, refuses at construction with
# CONFIGURATION_ERROR naming that setting, which tells on the wire that the Kevel adapter was
# built. Google Ad Manager is graded where it runs for real (local-gam-seller.feature): a GAM
# record without synced inventory is refused by the setup gate before an adapter is built. A
# sandbox account is answered by the simulating adapter whatever registered ad server the record
# names (sandbox.mdx 3.2.7 :11, :232); an unknown one is refused, as everywhere.
#
# An ad server the seller cannot build is a deployment misconfiguration, so the seller refuses
# the request rather than answering with the mock adapter. AdCP 3.2.7 enums/error-code.json
# CONFIGURATION_ERROR: "The seller's deployment is misconfigured in a way that prevents
# handling the request". An unknown ad server is refused everywhere, get_products included.
# Broadstreet, until #2024 builds it from its configuration, and a live Triton configuration,
# until #2539 repairs its adapter, are refused wherever an adapter is built: by the three buy
# tools. Their class-level facts still answer, so get_products keeps listing their products
# (docs/design/ad-server-boundary.md, "Getting an adapter"). Ungraded by the storyboards.
#
# A tenant with no ad-server record, and a Google Ad Manager record with no network code, are
# the same deployment misconfiguration, refused with the setting named where there is one. A
# record naming the "gam" alias builds Google Ad Manager, which then refuses for want of
# credentials. A stored buy reaches its ad server through the products its packages book; when
# the seller deletes that product, the buyer still sees no change: the buy keeps updating and
# reporting delivery (#2483). Those two scenarios are strict xfails until #2483 lands; meanwhile
# the seller refuses the update with CONFIGURATION_ERROR, reports the buy in a delivery read with
# zero metrics, and answers a snapshot read with SNAPSHOT_UNSUPPORTED for its packages, each read
# with its seller-specific advisory X_PREBID_PERSISTED_VALUE_UNRENDERABLE (terminal): a success
# response cannot carry CONFIGURATION_ERROR (enums/error-code.json, "Wire placement"), and
# transport-errors.mdx "Seller-Specific Error Codes" gives the X_{VENDOR}_{CODE} spelling. The
# interim scenarios grade those answers until #2483 rewrites them.
#
# The scenarios are the factory's decision table, one row per case: the record (none, unknown,
# registered but unbuildable, buildable) by the account (sandbox or not) by the path (class
# facts for get_products, a built adapter for create, update, delivery and get_media_buys with
# snapshots). A sandbox account is decided before the record, so its rows include the ad
# servers the seller cannot build.
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/product.json pointer=/properties/delivery_measurement
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/product-filters.json pointer=/properties/channels
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/enums/error-code.json
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/advanced-topics/sandbox.mdx
Feature: One factory builds every adapter from the tenant's ad-server record (local)

  # One row per ad server: a filter on a channel its adapter serves matches the product, and a
  # filter on one it does not serve excludes it. The second request is what grades the adapter's
  # defaults: with none, a product that declares no channels has no basis to be excluded.
  # Broadstreet and Triton are ad servers the seller cannot build; their class facts still answer.
  @T-ADAPTER-FACTORY-channel-served @ad_server_factory_products
  Scenario Outline: A channel filter on a product with no channels follows its ad server's channels - <adapter_type>
    Given a tenant is configured for product discovery
    And the tenant runs the "<adapter_type>" ad server
    And the seller offers product "undeclared" with no channels
    When the Buyer Agent sends a get_products request with channels filter <served>
    Then the buyer receives exactly the products "undeclared"
    When the Buyer Agent sends a get_products request with channels filter <unserved>
    Then the buyer receives no products

    Examples:
      | adapter_type      | served          | unserved        |
      | mock              | streaming_audio | retail_media    |
      | google_ad_manager | olv             | streaming_audio |
      | kevel             | retail_media    | olv             |
      | broadstreet       | display         | olv             |
      | triton            | podcast         | display         |

  @T-ADAPTER-FACTORY-measurement @ad_server_factory_products
  Scenario Outline: A product with no delivery measurement announces its ad server's default - <adapter_type>
    Given a tenant is configured for product discovery
    And the tenant runs the "<adapter_type>" ad server
    And the seller offers product "unmeasured" with no delivery measurement
    When the buyer requests products
    Then product "unmeasured" announces delivery measurement provider "<provider>"

    Examples:
      | adapter_type      | provider          |
      | mock              | mock              |
      | google_ad_manager | google_ad_manager |

  # A tenant with no ad-server record has no adapter: its products take the generic defaults
  # (provider "publisher"), not the mock adapter's, and get_products still lists them.
  @T-ADAPTER-FACTORY-no-record-products @ad_server_factory_products
  Scenario: get_products answers a tenant with no ad-server record with the generic defaults
    Given a tenant is configured for product discovery
    And the tenant has no ad server configuration
    And the seller offers product "unmeasured" with no delivery measurement
    When the buyer requests products
    Then product "unmeasured" announces delivery measurement provider "publisher"

  @T-ADAPTER-FACTORY-refused-get-products @ad_server_factory_products
  Scenario: get_products is refused when the tenant's ad server is unknown
    Given a tenant is configured for product discovery
    And the tenant runs the "__no_such_ad_server__" ad server
    And the seller offers product "unmeasured" with no delivery measurement
    When the buyer requests products
    Then the response contains error code CONFIGURATION_ERROR

  @T-ADAPTER-FACTORY-unbuildable-listed @ad_server_factory_products
  Scenario: get_products lists the products of a tenant whose ad server the seller cannot build
    Given a tenant is configured for product discovery
    And the tenant runs the "broadstreet" ad server
    And the seller offers product "undeclared" with no channels
    When the buyer requests products
    Then the buyer receives exactly the products "undeclared"

  # The seller's settings page answers whether the seller runs Google Ad Manager from the
  # record, in any registry spelling: a record naming the "gam" alias is a GAM seller, so the
  # page marks the GAM card current and shows the inventory sync status, as for the canonical
  # name. The mock record is the control.
  @T-ADAPTER-FACTORY-gam-settings @ad_server_factory_products
  Scenario Outline: The settings page of a seller whose record names "<adapter_type>" shows it runs Google Ad Manager
    Given a tenant is configured for product discovery
    And the tenant runs the "<adapter_type>" ad server
    When the seller opens the settings page
    Then the settings page marks the Google Ad Manager card as the current ad server
    And the settings page shows the inventory sync status
    And the settings page tells its script the seller runs Google Ad Manager

    Examples:
      | adapter_type      |
      | gam               |
      | google_ad_manager |

  @T-ADAPTER-FACTORY-gam-settings-control @ad_server_factory_products
  Scenario: The settings page of a seller whose record names the mock ad server does not show Google Ad Manager
    Given a tenant is configured for product discovery
    And the tenant runs the "mock" ad server
    When the seller opens the settings page
    Then the settings page does not mark the Google Ad Manager card as the current ad server
    And the settings page does not show the inventory sync status
    And the settings page tells its script the seller does not run Google Ad Manager

  # GAM sign-in stores its credentials on the tenant's own record and keeps the record's ad
  # server (owner ruling 2026-12-15): a seller running the mock ad server who saves a GAM
  # sign-in keeps running the mock until its operator switches the ad server.
  @T-ADAPTER-FACTORY-gam-sign-in-keeps-ad-server @ad_server_factory_products
  Scenario: A seller running the mock ad server who saves a Google Ad Manager sign-in keeps running the mock
    Given a tenant is configured for product discovery
    And the tenant runs the "mock" ad server
    When the seller saves a Google Ad Manager sign-in on the settings page
    And the seller opens the settings page
    Then the settings page tells its script the seller does not run Google Ad Manager

  @T-ADAPTER-FACTORY-live-built @ad_server_factory_buys
  Scenario: create_media_buy on a production account builds the adapter the record names
    Given a valid create_media_buy request with packages
    And the account exists and is active
    And the tenant runs the "kevel" ad server
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR
    And the response error field is advertiser_id

  # The setup gate refuses first: the setup checklist marks the ad server not configured when
  # the factory does not build it (AdServerAccount.buildable: Broadstreet until #2024, live
  # Triton until #2539) or refuses it (a type outside the registry), and create_media_buy is
  # gated on that task. The factory's own build refusal is graded by -refused-update,
  # -refused-delivery and -refused-snapshot, which no setup gate precedes, and through
  # create_media_buy by -sandbox-unknown-create below.
  @T-ADAPTER-FACTORY-refused-create @ad_server_factory_buys
  Scenario Outline: create_media_buy is refused when the seller cannot build its ad server - <adapter_type>
    Given a valid create_media_buy request with packages
    And the account exists and is active
    And the tenant runs the "<adapter_type>" ad server
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR
    And the wire error CONFIGURATION_ERROR details missing_tasks should be ["ad_server_connected"]

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |
      | broadstreet           |
      | triton                |

  @T-ADAPTER-FACTORY-sandbox @ad_server_factory_buys
  Scenario Outline: create_media_buy on a sandbox account is answered by the simulating adapter - <adapter_type>
    Given a valid create_media_buy request with packages
    And the tenant runs the "<adapter_type>" ad server
    And the request targets a sandbox account
    When the Buyer Agent sends the create_media_buy request
    Then the response status should be "completed"

    Examples:
      | adapter_type      |
      | google_ad_manager |
      | kevel             |
      | broadstreet       |
      | triton            |

  # The factory's refusal of an unknown ad server, through create_media_buy. A sandbox account
  # skips the setup gate's ad-server tasks (_REAL_PLATFORM_TASKS), so the request reaches the
  # factory, and the sandbox decision does not reach past the registry: the factory refuses it.
  @T-ADAPTER-FACTORY-sandbox-unknown-create @ad_server_factory_buys
  Scenario: create_media_buy on a sandbox account is refused by the factory when the tenant's ad server is unknown
    Given a valid create_media_buy request with packages
    And the tenant runs the "__no_such_ad_server__" ad server
    And the request targets a sandbox account
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names no missing setup task

  # The sandbox decision does not reach past the registry: an unknown ad server is refused
  # everywhere, a sandbox account included, as it is on a production account. A buy on a sandbox
  # account whose tenant's record later names an unknown ad server is refused on update, where
  # the simulating adapter would otherwise answer.
  @T-ADAPTER-FACTORY-sandbox-unknown @ad_server_factory_buys
  Scenario: update_media_buy on a sandbox account is refused when the tenant's ad server is unknown
    Given a valid create_media_buy request with packages
    And the request targets a sandbox account
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "__no_such_ad_server__" ad server
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR

  @T-ADAPTER-FACTORY-refused-update @ad_server_factory_buys
  Scenario Outline: update_media_buy is refused when the seller cannot build its ad server - <adapter_type>
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "<adapter_type>" ad server
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |
      | broadstreet           |
      | triton                |

  @T-ADAPTER-FACTORY-refused-delivery @ad_server_factory_buys
  Scenario Outline: get_media_buy_delivery is refused when the seller cannot build its ad server - <adapter_type>
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "<adapter_type>" ad server
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |
      | broadstreet           |
      | triton                |

  # A snapshot comes from the adapter the tenant's record names, built for the buy's account.
  # get-media-buys-response.json (v3.2.7) requires as_of, staleness_seconds, impressions and
  # spend on a snapshot; with one, a package names no snapshot_unavailable_reason.
  @T-ADAPTER-FACTORY-snapshot @ad_server_factory_buys
  Scenario: get_media_buys with snapshots reads each package's snapshot from the ad server the record names
    Given a valid create_media_buy request with packages
    And the account exists and is active
    And the tenant runs the "mock" ad server
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    When the Buyer Agent requests the media buy it just created with its package snapshots
    Then every package of the media buy it just created carries a snapshot

  # A seller whose ad server reports no realtime delivery answers get_media_buys with snapshots
  # SNAPSHOT_UNSUPPORTED for every package, with no snapshot (get_media_buys.mdx v3.2.7,
  # SNAPSHOT_UNSUPPORTED: "the seller does not support package snapshots for this
  # integration"). Kevel's adapter declares no realtime reporting, and the buy, created on the
  # mock ad server, books products the seller holds, so the answer comes from the built adapter.
  @T-ADAPTER-FACTORY-snapshot-unsupported @ad_server_factory_buys
  Scenario: get_media_buys with snapshots answers SNAPSHOT_UNSUPPORTED from an ad server without realtime reporting
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "kevel" ad server
    And the buyer is advertiser "kevel-advertiser-1" at its "kevel" ad server
    When the Buyer Agent requests the media buy it just created with its package snapshots
    Then every package of the media buy it just created answers SNAPSHOT_UNSUPPORTED and carries no snapshot
    And the response's errors carry no X_PREBID_PERSISTED_VALUE_UNRENDERABLE

  # get_media_buys builds the buys' adapters only for snapshots. Until #2895 answers an ad server
  # the seller cannot build per package (SNAPSHOT_UNSUPPORTED), it refuses the whole read.
  @T-ADAPTER-FACTORY-refused-snapshot @ad_server_factory_buys
  Scenario Outline: get_media_buys with snapshots is refused when the seller cannot build its ad server - <adapter_type>
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "<adapter_type>" ad server
    When the Buyer Agent requests the media buy it just created with its package snapshots
    Then the response contains error code CONFIGURATION_ERROR

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |
      | broadstreet           |

  @T-ADAPTER-FACTORY-no-record-snapshot @ad_server_factory_buys
  Scenario: get_media_buys with snapshots is refused when the tenant has no ad-server record
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant has no ad server configuration
    When the Buyer Agent requests the media buy it just created with its package snapshots
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant

  @T-ADAPTER-FACTORY-no-record @ad_server_factory_buys
  Scenario: get_media_buy_delivery is refused when the tenant has no ad-server record
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant has no ad server configuration
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant

  @T-ADAPTER-FACTORY-gam-alias @ad_server_factory_buys
  Scenario: A record naming the "gam" alias builds the Google Ad Manager adapter
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "gam" ad server
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR
    And the response error field is authentication

  @T-ADAPTER-FACTORY-gam-no-network @ad_server_factory_buys
  Scenario: A Google Ad Manager record with no network code is refused naming that setting
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "google_ad_manager" ad server with no network code
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR
    And the response error field is network_code

  # The seller removing a product does not change what a buyer of a buy booked on it sees:
  # the buy keeps updating and reporting delivery (#2483: "A buy whose product was archived
  # keeps updating and reporting delivery"; "Products are archived, not deleted"). Until
  # #2483 stores each package's placement, the buy reaches its ad server only through its
  # products: the seller refuses the update with CONFIGURATION_ERROR, and reports the buy's
  # delivery with zero metrics and an advisory. Both scenarios are strict xfails against #2483
  # (tests/bdd/conftest.py _XFAIL_TAGS) and graduate when it lands.
  @T-ADAPTER-FACTORY-product-removed-update @ad_server_factory_buys
  Scenario: update_media_buy succeeds after the seller removes the buy's product
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller deletes the product of the media buy it just created
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response should succeed

  @T-ADAPTER-FACTORY-product-removed-delivery @ad_server_factory_buys
  Scenario: get_media_buy_delivery reports a buy after the seller removes its product
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller deletes the product of the media buy it just created
    When the Buyer Agent requests delivery for the media buy it just created
    Then the delivery report covers the media buy it just created, with no error

  # What holds before #2483 and after it. The read reports the buy: get_media_buy_delivery.mdx:19
  # (AdCP 3.2.7) "the seller returns the buy in media_buy_deliveries with zero or partial
  # metrics; the seller does not omit it". And a successful response never carries
  # CONFIGURATION_ERROR in its errors[]: enums/error-code.json gives that code a failed response
  # only ("Wire placement. The deployment cannot produce a success artifact, so sellers MUST flip
  # transport-level failure markers").
  @T-ADAPTER-FACTORY-product-removed-delivery-no-configuration-error @ad_server_factory_buys
  Scenario: get_media_buy_delivery after the seller removes a buy's product reports the buy, with no CONFIGURATION_ERROR in a success
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller deletes the product of the media buy it just created
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response should succeed
    And the delivery report covers the media buy it just created
    And the response's errors carry no CONFIGURATION_ERROR

  # Interim: rewritten when #2483 graduates -product-removed-*. What a buyer gets today for a buy
  # whose product the seller removed (owner ruling 2026-12-15). The update is refused
  # CONFIGURATION_ERROR, terminal: the buy reaches no ad server, a seller-side defect the buyer
  # cannot repair (AdCP 3.2.7 enums/error-code.json). Ungraded by the storyboards.
  @T-ADAPTER-FACTORY-product-removed-update-interim @ad_server_factory_buys
  Scenario: update_media_buy after the seller removes the buy's product is refused CONFIGURATION_ERROR (interim)
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller deletes the product of the media buy it just created
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the media buy it just created

  # Interim: rewritten when #2483 graduates -product-removed-*. The delivery read reports the buy
  # with zero metrics (get_media_buy_delivery.mdx:19, AdCP 3.2.7) and one terminal advisory for
  # seller-owned stored state naming it (X_PREBID_PERSISTED_VALUE_UNRENDERABLE, local policy).
  # Ungraded by the storyboards.
  @T-ADAPTER-FACTORY-product-removed-delivery-interim @ad_server_factory_buys
  Scenario: get_media_buy_delivery after the seller removes a buy's product reports it with zero metrics and an advisory (interim)
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller deletes the product of the media buy it just created
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response should succeed
    And the delivery report covers the media buy it just created, with zero impressions and zero spend
    And response.errors[] should carry exactly 1 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    And the response's advisory names the media buy it just created at "media_buy_deliveries[0]"

  # Interim: rewritten when #2483 graduates -product-removed-*. A snapshot read answers
  # SNAPSHOT_UNSUPPORTED for the buy's packages (get_media_buys.mdx:651, AdCP 3.2.7:
  # "SNAPSHOT_UNSUPPORTED: the seller does not support package snapshots for this integration"),
  # with the same advisory. Ungraded by the storyboards.
  @T-ADAPTER-FACTORY-product-removed-snapshot-interim @ad_server_factory_buys
  Scenario: get_media_buys with snapshots after the seller removes a buy's product answers SNAPSHOT_UNSUPPORTED and an advisory (interim)
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller deletes the product of the media buy it just created
    When the Buyer Agent requests the media buy it just created with its package snapshots
    Then every package of the media buy it just created answers SNAPSHOT_UNSUPPORTED and carries no snapshot
    And response.errors[] should carry exactly 1 advisories with code "X_PREBID_PERSISTED_VALUE_UNRENDERABLE" and recovery "terminal"
    And the response's advisory names the media buy it just created at "media_buys[0]"

  # Interim: rewritten when #2483 graduates -product-removed-*. The seller's scheduled delivery
  # report carries the delivery read's answer: the buy with zero metrics and the advisory naming
  # it, with partial_data set (get-media-buy-delivery-response.json, AdCP 3.2: "Indicates if any
  # media buys in this webhook have missing/delayed data"). Publishers commit to one notification
  # per reporting period (optimization-reporting.mdx, 3.2.7, "Publisher Commitment"), so the report
  # is sent, not dropped. Ungraded by the storyboards.
  @T-ADAPTER-FACTORY-product-removed-webhook-interim @ad_server_factory_webhook
  Scenario: The scheduled delivery report after the seller removes a buy's product reports it with zero metrics, partial data and an advisory (interim)
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller deletes the product of the media buy it just created
    When the seller's scheduler sends the delivery report of the media buy it just created
    Then the scheduled report covers the media buy it just created with zero impressions and zero spend, marked partial data, with one advisory naming it
