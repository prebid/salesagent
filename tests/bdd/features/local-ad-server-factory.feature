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
# defaults (src/adapters/mock/adapter.py, src/adapters/gam/adapter.py), so each example
# fails when the defaults come from anywhere but the record. The product_filter_behavior
# storyboard grades the channel filter on products that declare their channels, so the
# adapter-default fallback is ungraded by the storyboards.
#
# create_media_buy on a production account builds the adapter the record names. A record naming
# an ad server the seller cannot build is refused by the setup gate, before an adapter is built.
# Google Ad Manager is graded where it runs for real (local-gam-seller.feature): a GAM record
# without synced inventory is refused by the setup gate before an adapter is built. A
# sandbox account is answered by the simulating adapter whatever registered ad server the record
# names (sandbox.mdx 3.2.7 :11, :232); an unknown one is refused, as everywhere.
#
# Asking for the seller's ad server returns it or refuses: a tenant with no ad-server record and
# a record naming an unknown ad server are one answer, a deployment misconfiguration, so the
# seller refuses every request, get_products, get_adcp_capabilities and list_creative_formats
# included, rather than answering with the mock adapter or generic defaults (owner ruling
# 2026-12-20). AdCP 3.2.7 enums/error-code.json CONFIGURATION_ERROR: "The seller's deployment is
# misconfigured in a way that prevents handling the request". Ungraded by the storyboards.
#
# A tenant with no ad-server record, and a Google Ad Manager record with no network code, are
# the same deployment misconfiguration, refused with the setting named where there is one. A
# Google Ad Manager record with no credentials builds Google Ad Manager, which then refuses for
# want of them. A record names its ad server by the adapter module's id alone (the module's
# ID): any other spelling is an unknown ad server. A stored buy reaches its ad server through the
# products its packages book, so the seller cannot delete a product a buy books (#2964): the
# buyer's buy keeps updating and reporting delivery.
#
# The scenarios are the factory's decision table, one row per case: the record (none, unknown,
# an adapter id) by the account (sandbox or not) by the path (class facts for get_products,
# get_adcp_capabilities and list_creative_formats, a built adapter for create, update, delivery
# and get_media_buys with snapshots; sync_creatives resolves formats and pushes creatives).
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/product.json pointer=/properties/delivery_measurement
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/product-filters.json pointer=/properties/channels
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/enums/error-code.json
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/advanced-topics/sandbox.mdx
Feature: One factory builds every adapter from the tenant's ad-server record (local)

  # One row per ad server: a filter on a channel its adapter serves matches the product, and a
  # filter on one it does not serve excludes it. The second request is what grades the adapter's
  # defaults: with none, a product that declares no channels has no basis to be excluded.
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

  # A seller with no ad-server record, or a record naming an ad server the registry doesn't hold,
  # has no adapter to take defaults, formats or capabilities from, so every tool refuses it with
  # CONFIGURATION_ERROR, terminal (owner ruling 2026-12-20, docs/design/ad-server-boundary.md
  # "Work that has no product"). AdCP 3.2.7 enums/error-code.json CONFIGURATION_ERROR: "The
  # seller's deployment is misconfigured in a way that prevents handling the request". Before the
  # ruling get_products answered both with the generic defaults; on main an unknown ad server got
  # an advisory from get_adcp_capabilities. Ungraded by the storyboards.
  @T-ADAPTER-FACTORY-no-ad-server-products @ad_server_factory_products
  Scenario Outline: get_products is refused for a tenant with <record>
    Given a tenant is configured for product discovery
    And <record_state>
    And the seller offers product "unmeasured" with no delivery measurement
    When the buyer requests products
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant
    And the error recovery should be "terminal"

    Examples:
      | record                    | record_state                                         |
      | no ad-server record       | the tenant has no ad server configuration            |
      | an unknown ad server      | the tenant runs the "__no_such_ad_server__" ad server |

  @T-ADAPTER-FACTORY-no-ad-server-capabilities @ad_server_factory_capabilities
  Scenario Outline: get_adcp_capabilities is refused for a tenant with <record>
    Given a tenant is resolvable from the request context
    And <record_state>
    When the Buyer Agent calls get_adcp_capabilities
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant
    And the error recovery should be "terminal"

    Examples:
      | record                    | record_state                                         |
      | no ad-server record       | the tenant has no ad server configuration            |
      | an unknown ad server      | the tenant runs the "__no_such_ad_server__" ad server |

  @T-ADAPTER-FACTORY-no-ad-server-formats @ad_server_factory_formats
  Scenario Outline: list_creative_formats is refused for a tenant with <record>
    Given the creative agent registry has formats across multiple categories
    And <record_state>
    When the Buyer Agent requests all formats with no filters
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant
    And the error recovery should be "terminal"

    Examples:
      | record                    | record_state                                         |
      | no ad-server record       | the tenant has no ad server configuration            |
      | an unknown ad server      | the tenant runs the "__no_such_ad_server__" ad server |

  # sync_creatives resolves the creatives' formats against the seller's ad server before it writes,
  # so a refused sync stores nothing: the buyer's library, read back, does not hold the creative.
  @T-ADAPTER-FACTORY-no-ad-server-sync @ad_server_factory_sync
  Scenario Outline: sync_creatives is refused for a tenant with <record>, and stores nothing
    Given the buyer syncs a 300x250 image creative "cr-refused" showing "https://example.com/banner.png"
    And <record_state>
    When the Buyer Agent syncs the creative with assignments
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant
    And the error recovery should be "terminal"
    And list_creatives lists no creative "cr-refused"

    Examples:
      | record                    | record_state                                         |
      | no ad-server record       | the tenant has no ad server configuration            |
      | an unknown ad server      | the tenant runs the "__no_such_ad_server__" ad server |

  # The setup gate refuses a seller whose ad server is not configured: the setup checklist's
  # ad-server task asks the adapter's settings (is_configured), which for Google Ad Manager need a
  # network code AND a credential, and create_media_buy is gated on that task. Each row lacks one
  # half. missing_tasks is this seller's own details key, not a pinned one. On main, selecting GAM
  # was enough for the task.
  @T-ADAPTER-FACTORY-refused-create @ad_server_factory_buys
  Scenario Outline: create_media_buy is refused when the seller's ad server is not configured - <record>
    Given a valid create_media_buy request with packages
    And the account exists and is active
    And <record_state>
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR
    And the wire error CONFIGURATION_ERROR details missing_tasks should be ["ad_server_connected"]

    Examples:
      | record                                  | record_state                                                                     |
      | Google Ad Manager with no credential    | the tenant runs the "google_ad_manager" ad server                                |
      | Google Ad Manager with no network code  | the tenant runs the "google_ad_manager" ad server with a credential and no network code |

  # A seller whose record names an ad server the registry doesn't hold has no checklist to gate
  # on: the factory's own refusal answers, CONFIGURATION_ERROR, terminal (owner ruling
  # 2026-12-20). The factory's refusal is also graded by -refused-update, -refused-delivery and
  # -refused-snapshot, which no setup gate precedes.
  @T-ADAPTER-FACTORY-unknown-create @ad_server_factory_buys
  Scenario: create_media_buy is refused for a seller whose ad server is unknown
    Given a valid create_media_buy request with packages
    And the account exists and is active
    And the tenant runs the "__no_such_ad_server__" ad server
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant
    And the error recovery should be "terminal"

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

  # The factory's refusal of an unknown ad server, through create_media_buy. A sandbox account
  # skips the setup gate's ad-server tasks (_REAL_PLATFORM_TASKS), so the request reaches the
  # factory, and the sandbox decision does not reach past the registry: the factory refuses it.
  # Its details name the tenant and nothing else, which the setup gate's refusal (missing_tasks)
  # does not.
  @T-ADAPTER-FACTORY-sandbox-unknown-create @ad_server_factory_buys
  Scenario: create_media_buy on a sandbox account is refused by the factory when the tenant's ad server is unknown
    Given a valid create_media_buy request with packages
    And the tenant runs the "__no_such_ad_server__" ad server
    And the request targets a sandbox account
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant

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
    And the refusal names the tenant

  @T-ADAPTER-FACTORY-refused-update @ad_server_factory_buys
  Scenario Outline: update_media_buy is refused when the seller cannot build its ad server - <adapter_type>
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "<adapter_type>" ad server
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant
    And get_media_buys reports the media buy it just created at the budget and revision it was created with

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |

  @T-ADAPTER-FACTORY-refused-delivery @ad_server_factory_buys
  Scenario Outline: get_media_buy_delivery is refused when the seller cannot build its ad server - <adapter_type>
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "<adapter_type>" ad server
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR
    And the refusal names the tenant

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |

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
    And the refusal names the tenant

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |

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

  @T-ADAPTER-FACTORY-gam-no-credentials @ad_server_factory_buys
  Scenario: A Google Ad Manager record with no credentials builds the Google Ad Manager adapter, which refuses naming them
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant runs the "google_ad_manager" ad server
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

  # A product a buy books is not deleted (#2964). The buy reaches its ad server through it, so the
  # seller's delete route refuses the deletion, naming a buy that books it, and the database's key
  # refuses the same row (fk_media_packages_product). The buyer's buy then keeps reporting and
  # updating as before: get_media_buy_delivery.mdx:19 (AdCP 3.2.7) "the seller returns the buy in
  # media_buy_deliveries ... the seller does not omit it", and a successful response carries no
  # CONFIGURATION_ERROR (enums/error-code.json, "Wire placement. The deployment cannot produce a
  # success artifact"). The seller retires such a product by archiving it (below). The refusal
  # is the operator's, so ungraded by the storyboards.
  @T-ADAPTER-FACTORY-booked-product-kept-delivery @ad_server_factory_buys
  Scenario: get_media_buy_delivery reports a buy whose product the seller asked to delete, which the seller refused
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller asks to delete the product of the media buy it just created
    Then the seller's deletion of the product is refused, naming the media buy that books it
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response should succeed
    And the delivery report covers the media buy it just created
    And the response's errors carry no CONFIGURATION_ERROR

  @T-ADAPTER-FACTORY-booked-product-kept-update @ad_server_factory_buys
  Scenario: update_media_buy changes the budget of a buy whose product the seller asked to delete, which the seller refused
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller asks to delete the product of the media buy it just created
    Then the seller's deletion of the product is refused, naming the media buy that books it
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response should succeed

  @T-ADAPTER-FACTORY-booked-product-kept-snapshot @ad_server_factory_buys
  Scenario: get_media_buys with snapshots answers a snapshot for each package of a buy whose product the seller asked to delete, which the seller refused
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller asks to delete the product of the media buy it just created
    Then the seller's deletion of the product is refused, naming the media buy that books it
    When the Buyer Agent requests the media buy it just created with its package snapshots
    Then every package of the media buy it just created carries a snapshot

  # The seller's scheduled delivery report covers the buy, as the delivery read does: publishers
  # commit to one notification per reporting period (optimization-reporting.mdx, 3.2.7,
  # "Publisher Commitment").
  @T-ADAPTER-FACTORY-booked-product-kept-webhook @ad_server_factory_webhook
  Scenario: The scheduled delivery report covers a buy whose product the seller asked to delete, which the seller refused
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller asks to delete the product of the media buy it just created
    Then the seller's deletion of the product is refused, naming the media buy that books it
    When the seller's scheduler sends the delivery report of the media buy it just created
    Then the scheduled report covers the media buy it just created, with no advisory and no partial data

  # A product any buy ever booked is retired by archiving it (#2483: "A product is archived, never
  # deleted"; Patrick, #3000). The operator archives the buy's only product through the admin
  # console. Buyers then no longer see it or book it, and every buy that books it keeps working.
  # A new buy naming it is refused PRODUCT_UNAVAILABLE: create_media_buy.mdx (AdCP 3.2.7) Error
  # Handling, "The product ... has no current inventory ... choose another product", and
  # enums/error-code.json "The requested product is sold out or no longer available", recovery
  # correctable. The product still resolves for the buys that book it, so it is not
  # PRODUCT_NOT_FOUND ("unknown or ... not resolvable"). No storyboard grades a retired product.
  @T-ADAPTER-FACTORY-archived-product-booking-refused @ad_server_factory_buys
  Scenario: A new buy naming a product the seller archived is refused as unavailable
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller archives the product of the media buy it just created
    When the Buyer Agent books another media buy on the archived product
    Then the response contains error code PRODUCT_UNAVAILABLE
    And the error recovery should be "correctable"

  @T-ADAPTER-FACTORY-archived-product-pause @ad_server_factory_buys
  Scenario: A serving buy whose only product the seller archived still pauses
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the media buy it just created is active, as the seller's scheduler leaves it
    And the seller archives the product of the media buy it just created
    When the Buyer Agent pauses the media buy it just created
    Then the response should succeed

  # get_media_buy_delivery.mdx:19 (AdCP 3.2.7): "the seller returns the buy in
  # media_buy_deliveries ... the seller does not omit it".
  @T-ADAPTER-FACTORY-archived-product-completed-delivery @ad_server_factory_buys
  Scenario: A completed buy whose only product the seller archived still reports its delivery
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller archives the product of the media buy it just created
    And the media buy it just created is completed, as the seller's scheduler leaves it
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response should succeed
    And the delivery report covers the media buy it just created
    And the response's errors carry no CONFIGURATION_ERROR

  # The seller's scheduled delivery report covers the buy, as the delivery read does
  # (optimization-reporting.mdx, 3.2.7, "Publisher Commitment").
  @T-ADAPTER-FACTORY-archived-product-webhook @ad_server_factory_webhook
  Scenario: The scheduled delivery report covers a buy whose only product the seller archived
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller archives the product of the media buy it just created
    When the seller's scheduler sends the delivery report of the media buy it just created
    Then the scheduled report covers the media buy it just created, with no advisory and no partial data

  # #2483 Grading: "A buy whose product was archived keeps updating and reporting delivery, and
  # get_products no longer lists the product." The update and delivery half is this scenario; the
  # get_products half is the next, on the discovery env.
  @T-ADAPTER-FACTORY-archived-product-kept-update @ad_server_factory_buys
  Scenario: A buy whose product the seller archived keeps updating and reporting delivery
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller archives the product of the media buy it just created
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response should succeed
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response should succeed
    And the delivery report covers the media buy it just created

  @T-ADAPTER-FACTORY-archived-product-not-offered @ad_server_factory_products
  Scenario: get_products no longer lists a product the seller archived
    Given a tenant is configured for product discovery
    And the tenant runs the "mock" ad server
    And the seller offers product "kept" with no delivery measurement
    And the seller offers product "retired" with no delivery measurement
    And the seller archives product "retired"
    When the buyer requests products
    Then the buyer receives product "kept" and not product "retired"
