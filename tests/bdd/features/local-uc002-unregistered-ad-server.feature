# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: a tenant whose adapter_config record names an ad server no adapter serves
# is refused when the buyer creates a media buy, never served by the mock adapter. The rows
# are the registry keys of the four adapters removed by #2523 (Kevel, Triton Digital,
# Broadstreet, Xandr): a tenant whose record still names one of them reaches this refusal
# until its adapter returns on the new adapter layer.
#
# AdCP 3.2.7 enums/error-code.json: CONFIGURATION_ERROR is "The seller's deployment is
# misconfigured in a way that prevents handling the request — the buyer cannot fix it,
# retrying will not help, and reporting to the seller's operator is the only remediation",
# and its enumMetadata gives recovery "terminal". The Then reads the code and that recovery
# off the wire envelope.
#
# "the request targets a production account" keeps the buy off the sandbox route, which
# answers with the simulating adapter before the tenant's ad server is read.
#
# @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/enums/error-code.json
Feature: A tenant whose ad server no adapter serves is refused (local)

  @T-UC-002-local-unregistered-ad-server-refused @extension @live-ad-server
  Scenario Outline: A buy on a tenant whose ad server is "<ad_server>" is refused, not booked on the mock
    Given a valid create_media_buy request with packages
    And the tenant runs the "<ad_server>" ad server
    And the request targets a production account
    When the Buyer Agent sends the create_media_buy request
    Then the response is compliant with the create_media_buy error spec
    And the error code should be "CONFIGURATION_ERROR"
    And no media buy is persisted for the tenant

    Examples:
      | ad_server      |
      | kevel          |
      | triton         |
      | triton_digital |
      | broadstreet    |
      | xandr          |
