# Hand-authored feature, not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: the ad-server connection a seller's products sit on chooses the adapter for every
# adapter call (#2890, RFC #2529 §3 "Connections and placements"). The connection is the only
# store of the adapter type.
#
# get_products: a product that declares no delivery measurement or no channels takes its
# connection's adapter defaults. AdCP 3.2.7 core/product.json `delivery_measurement`:
# "Measurement vendors and methodology for delivery metrics"; core/product-filters.json
# `channels`: "Filter by advertising channels". The Mock and Google Ad Manager adapters declare
# different defaults (src/adapters/mock_ad_server.py, src/adapters/google_ad_manager.py), so each
# scenario fails when the defaults come from anywhere but the connection. The
# product_filter_behavior storyboard grades the channel filter on products that declare their
# channels, so the adapter-default fallback is ungraded.
#
# A connection whose adapter type the seller cannot build is a deployment misconfiguration, so
# the seller refuses the request rather than answering with the Mock adapter. AdCP 3.2.7
# enums/error-code.json CONFIGURATION_ERROR: "The seller's deployment is misconfigured in a way
# that prevents handling the request". Broadstreet is refused the same way until its adapter is
# built from its connection (#2523). Ungraded by the storyboards.
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/product.json pointer=/properties/delivery_measurement
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/product-filters.json pointer=/properties/channels
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/enums/error-code.json
Feature: The products' ad-server connection chooses the adapter (local)

  @T-CONNECTION-defaults-measurement @connection_product_defaults
  Scenario: A product with no delivery measurement announces its connection's adapter default
    Given a tenant is configured for product discovery
    And the seller's ad-server connection is the "google_ad_manager" adapter
    And the seller offers product "unmeasured" with no delivery measurement
    When the buyer requests products
    Then product "unmeasured" announces delivery measurement provider "google_ad_manager"

  @T-CONNECTION-defaults-channel-served @connection_product_defaults
  Scenario: A channel filter matches a product with no channels on a channel its connection's adapter serves
    Given a tenant is configured for product discovery
    And the seller's ad-server connection is the "google_ad_manager" adapter
    And the seller offers product "undeclared" with no channels
    When the buyer requests products filtering channels by "display"
    Then the buyer receives exactly the products "undeclared"

  @T-CONNECTION-defaults-channel-unserved @connection_product_defaults
  Scenario: A channel filter excludes a product with no channels on a channel its connection's adapter does not serve
    Given a tenant is configured for product discovery
    And the seller's ad-server connection is the "google_ad_manager" adapter
    And the seller offers product "undeclared" with no channels
    When the buyer requests products filtering channels by "streaming_audio"
    Then the buyer receives no products

  @T-CONNECTION-refused-get-products @connection_product_defaults
  Scenario: get_products is refused when the connection's adapter type is unknown
    Given a tenant is configured for product discovery
    And the seller's ad-server connection is the "__no_such_ad_server__" adapter
    And the seller offers product "unmeasured" with no delivery measurement
    When the buyer requests products
    Then the operation should fail with error code "CONFIGURATION_ERROR"

  @T-CONNECTION-refused-create @connection_buy
  Scenario Outline: create_media_buy is refused when the connection's adapter cannot be built - <adapter_type>
    Given a valid create_media_buy request
    And the account exists and is active
    And the seller's ad-server connection is the "<adapter_type>" adapter
    When the Buyer Agent sends the create_media_buy request
    Then the operation should fail with error code "CONFIGURATION_ERROR"

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |
      | broadstreet           |

  @T-CONNECTION-refused-update @connection_buy
  Scenario Outline: update_media_buy is refused when the connection's adapter cannot be built - <adapter_type>
    Given a valid create_media_buy request
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller's ad-server connection is the "<adapter_type>" adapter
    When the Buyer Agent changes the budget of the media buy it just created
    Then the operation should fail with error code "CONFIGURATION_ERROR"

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |
      | broadstreet           |

  @T-CONNECTION-refused-delivery @connection_buy
  Scenario Outline: get_media_buy_delivery is refused when the connection's adapter cannot be built - <adapter_type>
    Given a valid create_media_buy request
    And the account exists and is active
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the seller's ad-server connection is the "<adapter_type>" adapter
    When the Buyer Agent requests delivery for the media buy it just created
    Then the operation should fail with error code "CONFIGURATION_ERROR"

    Examples:
      | adapter_type          |
      | __no_such_ad_server__ |
      | broadstreet           |
