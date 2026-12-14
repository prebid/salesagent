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
# sandbox account is answered by the simulating adapter whatever the record names (sandbox.mdx
# 3.2.7 :11, :229).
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
# the seller deletes that product, no ad server can be resolved for the buy. An update of that
# buy is refused with CONFIGURATION_ERROR, and a delivery read answers for the other buys and
# reports this one in errors[] (get-media-buy-delivery-response.json `errors`: "Task-specific
# errors and warnings (e.g., missing delivery data, reporting platform issues)").
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/product.json pointer=/properties/delivery_measurement
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/product-filters.json pointer=/properties/channels
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/enums/error-code.json
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/advanced-topics/sandbox.mdx
Feature: One factory builds every adapter from the tenant's ad-server record (local)

  @T-ADAPTER-FACTORY-channel-served @ad_server_factory_products
  Scenario Outline: A channel filter matches a product with no channels on a channel its ad server serves - <adapter_type>
    Given a tenant is configured for product discovery
    And the tenant runs the "<adapter_type>" ad server
    And the seller offers product "undeclared" with no channels
    When the buyer requests products filtering channels by "<channel>"
    Then the buyer receives exactly the products "undeclared"

    Examples:
      | adapter_type      | channel         |
      | mock              | streaming_audio |
      | google_ad_manager | olv             |
      | kevel             | retail_media    |

  @T-ADAPTER-FACTORY-channel-unserved @ad_server_factory_products
  Scenario: A channel filter excludes a product with no channels on a channel its ad server does not serve
    Given a tenant is configured for product discovery
    And the tenant runs the "google_ad_manager" ad server
    And the seller offers product "undeclared" with no channels
    When the buyer requests products filtering channels by "streaming_audio"
    Then the buyer receives no products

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

  @T-ADAPTER-FACTORY-live-built @ad_server_factory_buys
  Scenario: create_media_buy on a production account builds the adapter the record names
    Given a valid create_media_buy request with packages
    And the account exists and is active
    And the tenant runs the "kevel" ad server
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR
    And the response error field is advertiser_id

  @T-ADAPTER-FACTORY-refused-create @ad_server_factory_buys
  Scenario Outline: create_media_buy is refused when the seller cannot build its ad server - <adapter_type>
    Given a valid create_media_buy request with packages
    And the account exists and is active
    And the tenant runs the "<adapter_type>" ad server
    When the Buyer Agent sends the create_media_buy request
    Then the response contains error code CONFIGURATION_ERROR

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

  @T-ADAPTER-FACTORY-no-record @ad_server_factory_buys
  Scenario: get_media_buy_delivery is refused when the tenant has no ad-server record
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the tenant has no ad-server record
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR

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

  @T-ADAPTER-FACTORY-product-deleted-update @ad_server_factory_buys
  Scenario: update_media_buy is refused when the seller deleted the buy's product
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller deletes the product of the media buy it just created
    When the Buyer Agent changes the budget of the media buy it just created
    Then the response contains error code CONFIGURATION_ERROR

  @T-ADAPTER-FACTORY-product-deleted-delivery @ad_server_factory_buys
  Scenario: get_media_buy_delivery reports a buy whose product the seller deleted
    Given a valid create_media_buy request with packages
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller deletes the product of the media buy it just created
    When the Buyer Agent requests delivery for the media buy it just created
    Then the response reports the media buy it just created in errors with code CONFIGURATION_ERROR and recovery terminal
