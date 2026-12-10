@registered-connection
Feature: A buyer's sandbox booking uses the seller's selected ad server for validation
  @T-UC-002-selected-connection-pricing
  Scenario Outline: The selected connection grades the package pricing before simulation - <connection>
    Given a valid create_media_buy request
    And the request targets a sandbox account
    And the seller stores the "<connection>" connection for this booking
    And the requested package selects the publisher's CPA option
    When the Buyer Agent sends the create_media_buy request
    Then the buyer receives the unsupported CPA problem with the supported models "<supported>"

    Examples:
      | connection        | supported                         |
      | gam               | CPC,CPM,FLAT_RATE,VCPM             |
      | google_ad_manager | CPC,CPM,FLAT_RATE,VCPM             |
      | mock              | CPC,CPCV,CPM,CPP,CPV,FLAT_RATE,VCPM |
      | kevel             | CPM                               |
      | broadstreet       | CPM,FLAT_RATE                     |
      | triton            | CPM                               |
      | triton_digital    | CPM                               |

  @T-UC-002-selected-connection-refusal
  Scenario Outline: The sandbox booking refuses a non-ad-server connection - <connection>
    Given a valid create_media_buy request
    And the request targets a sandbox account
    And the seller stores the "<connection>" connection for this booking
    When the Buyer Agent sends the create_media_buy request
    Then the error code should be "CONFIGURATION_ERROR"
    And the error recovery should be "terminal"

    Examples:
      | connection      |
      | unknown_adapter |
      | creative_engine |

  @T-UC-002-selected-connection-simulation
  Scenario: A valid sandbox booking leaves the configured campaign receiver untouched
    Given a valid create_media_buy request
    And the request targets a sandbox account
    And the seller stores the "triton_digital" connection for this booking
    And the selected campaign receiver has recorded a control request
    When the Buyer Agent sends the create_media_buy request
    Then the sandbox account owns the returned buy and package
    And the selected campaign receiver still contains only its control request

  @T-UC-002-selected-connection-live-readiness
  Scenario Outline: A production booking reports the selected connector's missing input - <connection>
    Given a valid create_media_buy request
    And the request targets a production account
    And the seller stores the "<connection>" connection for this booking
    When the Buyer Agent sends the create_media_buy request
    Then the buyer receives the terminal connection error for "<field>"

    Examples:
      | connection     | field          |
      | kevel          | network_id     |
      | triton         | live_connector |
      | triton_digital | live_connector |
