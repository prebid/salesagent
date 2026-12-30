# Hand-authored feature — not compiled from adcp-req.
#
# LOCALLY-ADDED (survives BR-*.feature regeneration).
#
# What it grades: a buyer's get_media_buy_delivery for a buy a Google Ad Manager seller
# booked, while GAM has not finished reporting the period. AdCP 3.2.7
# get_media_buy_delivery.mdx line 19: "If delivery data for a buy is genuinely unavailable
# (e.g., the ad server has not yet reported a flight), the seller returns the buy in
# `media_buy_deliveries` with zero or partial metrics; the seller does not omit it". Line 148
# and line 659 scope `reporting_delayed` to webhook context, and
# get-media-buy-delivery-response.json defines `expected_availability` as "only present when
# status is reporting_delayed", so a buyer's pull carries the buy's lifecycle status and no
# `expected_availability`. The same schema's `errors` holds "reporting platform issues", so a
# report job GAM fails is an `errors[]` entry for that buy.
#
# The delivery_reporting storyboard's get_delivery step ("media_buy_deliveries array with at
# least one entry") runs against the Mock adapter, so the storyboard runner never reaches a
# GAM seller. These scenarios grade that obligation for a GAM seller, with the real
# gam.Adapter adapter and only Google's SOAP client and report download stood in. The
# buyer observes the outcome on the get_media_buy_delivery response.
#
# Transports: a2a, mcp and rest. On e2e the tenant
# sells on the GAM network the environment configures, and each GAM Then reads it back
# (tests/harness/gam_network.py); a Given the configured network cannot be made into
# declares that with its own reason (GamSellerMixin).
#
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/get_media_buy_delivery.mdx
# @source repo=adcp ref=v3.2.14 path=dist/compliance/3.2.14/protocols/media-buy/scenarios/delivery_reporting.yaml pointer=/phases/simulate_and_verify
Feature: get_media_buy_delivery reports a Google Ad Manager buy while GAM has not finalised the period (local)

  # The requests name no dates, so their window ends now: a period GAM has not finalised.

  @T-UC-004-local-gam-unfinished-period @extension
  Scenario: A buy GAM is still reporting is returned with the figures GAM has so far
    Given the seller reports delivery from Google Ad Manager, which has reported 1200 impressions and 4.80 spend so far for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include "mb-001" with 1200 impressions and 4.8 spend
    And the response should include the media buy status "active"
    And the media_buy_deliveries entry for "mb-001" omits the "expected_availability" field
    And the response should not include an error for "mb-001"

  @T-UC-004-local-gam-nothing-reported @extension
  Scenario: A buy GAM has not reported yet is returned with zero delivery
    Given the seller reports delivery from Google Ad Manager, which has reported nothing yet for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response should include "mb-001" with zero impressions and zero spend
    And the response should not include an error for "mb-001"

  @T-UC-004-local-gam-report-failed @extension
  Scenario: A GAM report job that fails is a reporting platform issue for that buy
    Given the seller reports delivery from Google Ad Manager, which fails the report job for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response errors include code "SERVICE_UNAVAILABLE" for media buy "mb-001"
    # Whether the buy is also returned in media_buy_deliveries with zero metrics (line 19) is #2404.

  # The report's days are the network's own (Network.timeZone). A network that refuses to name its
  # time zone leaves the seller no day boundaries to report on, so it is a reporting platform issue
  # for the buy, like a failed report job, and never figures bucketed on a zone the seller guessed.
  @T-UC-004-local-gam-time-zone-refused @extension
  Scenario: A network that refuses to name its time zone is a reporting platform issue for that buy
    Given the seller reports delivery from Google Ad Manager, on a network that refuses to name its time zone with "AuthenticationError.NETWORK_API_ACCESS_DISABLED", which has reported 1200 impressions and 4.80 spend so far for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response is compliant with the get_media_buy_delivery spec
    And the response errors include code "SERVICE_UNAVAILABLE" for media buy "mb-001"

  # A buy on a sandbox account is read from the simulating adapter, never from Google Ad Manager,
  # whatever account the request names. docs/media-buy/advanced-topics/sandbox.mdx (AdCP 3.2.7)
  # :11 "Sandbox is account-level, not per-request" and :232 "MUST NOT make real ad platform API
  # calls". get_media_buy_delivery takes an optional account ("When omitted, returns data across
  # all accessible accounts"), so a read naming none reaches buys on every account, and each buy's
  # own account decides. :235 "MUST return realistic response shapes with simulated data": the
  # simulator has delivered figures of its own for the buy, which no ad server holds, so only a
  # read the simulator answered returns them. That Then reads the wire, so this scenario runs on
  # every transport.
  @T-UC-004-local-gam-sandbox-buy-read-from-simulator @extension
  Scenario: A delivery read naming no account returns a buy on a sandbox account with the simulator's figures
    Given the seller reports delivery from Google Ad Manager for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And the media buy "mb-001" is on a sandbox account of its buyer's
    And the seller's simulator has delivered 640 impressions and 2.56 spend for media buy "mb-001"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response should include "mb-001" with 640 impressions and 2.56 spend
    And the response should not include an error for "mb-001"

  # The read that does not reach GAM. GAM has reported figures for the buyer's advertiser, so a
  # read that reached GAM would ask its report service. GAM keeps no record of the requests it
  # served, so this runs in-process, as the other "GAM was asked nothing" scenarios do.
  @T-UC-004-local-gam-sandbox-buy-read-naming-no-account @extension
  Scenario: A delivery read naming no account reads a buy on a sandbox account from the simulator, and asks Google Ad Manager nothing
    Given the seller reports delivery from Google Ad Manager, which has reported 1200 impressions and 4.80 spend so far for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And the media buy "mb-001" is on a sandbox account of its buyer's
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001"]
    Then the response should not include an error for "mb-001"
    And Google Ad Manager was asked nothing after the seller sold through it

  # A read naming no account over a buyer's buys on two live accounts and one sandbox account.
  # get_media_buy_delivery.mdx (AdCP 3.2.7) :58: "When omitted, returns data across all
  # accessible accounts", and each buy's own account decides where it is read. sandbox.mdx :11
  # "Sandbox is account-level, not per-request" and :232 "MUST NOT make real ad platform API
  # calls": the buy on the sandbox account is read from the simulator, beside the two live buys
  # GAM reports. The simulator's figures for it are its own, which no ad server holds, and the
  # Thens read the wire, so this scenario runs on every transport.
  @T-UC-004-local-gam-mixed-accounts-read-naming-no-account @extension
  Scenario: A delivery read naming no account returns buys on two live accounts and one sandbox account, the sandbox buy with the simulator's figures
    Given the seller reports delivery from Google Ad Manager for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And a media buy "mb-002" owned by "buyer-001" with status "active"
    And the media buy "mb-002" is on another active account of its buyer's
    And a media buy "mb-003" owned by "buyer-001" with status "active"
    And the media buy "mb-003" is on a sandbox account of its buyer's
    And the seller's simulator has delivered 640 impressions and 2.56 spend for media buy "mb-003"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001", "mb-002", "mb-003"]
    Then the response should include delivery data for "mb-001"
    And the response should include delivery data for "mb-002"
    And the response should include "mb-003" with 640 impressions and 2.56 spend
    And the response should not include an error for "mb-001"
    And the response should not include an error for "mb-002"
    And the response should not include an error for "mb-003"

  # The same read, graded on what GAM was asked. GAM has reported figures for the buyer's
  # advertiser, and the seller reads each buy GAM reports with one report job for that
  # advertiser, so the jobs count the buys whose read reached GAM: the two live buys, and not
  # the sandbox one. The jobs name the advertiser, not the buy, and GAM keeps no record of the
  # requests it served, so this runs in-process, as the other "GAM was asked" scenarios do.
  @T-UC-004-local-gam-mixed-accounts-gam-asked-for-live-buys-only @extension
  Scenario: A delivery read naming no account asks Google Ad Manager about the buys on live accounts only
    Given the seller reports delivery from Google Ad Manager, which has reported 1200 impressions and 4.80 spend so far for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And a media buy "mb-002" owned by "buyer-001" with status "active"
    And the media buy "mb-002" is on another active account of its buyer's
    And a media buy "mb-003" owned by "buyer-001" with status "active"
    And the media buy "mb-003" is on a sandbox account of its buyer's
    And the seller's simulator has delivered 640 impressions and 2.56 spend for media buy "mb-003"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001", "mb-002", "mb-003"]
    Then the response should include "mb-001" with 1200 impressions and 4.8 spend
    And the response should include "mb-002" with 1200 impressions and 4.8 spend
    And the response should include "mb-003" with 640 impressions and 2.56 spend
    And Google Ad Manager was asked to run 2 delivery reports, each for the buyer's advertiser "3000001"
    And Google Ad Manager read delivery for ["mb-001", "mb-002"] and the simulator for ["mb-003"], each acting for the owner of media buy "mb-001" on no account

  # The same read after the buyer lost its grant to mb-002's account: a read naming no account
  # reaches only the accounts the buyer can use now (get_media_buy_delivery.mdx, AdCP 3.2.7, :58
  # "When omitted, returns data across all accessible accounts"). mb-002 is not returned, and no
  # adapter is asked about it. In process, as its sibling above.
  @T-UC-004-local-gam-mixed-accounts-grant-revoked @extension
  Scenario: A delivery read naming no account after the buyer lost one live account's grant asks no adapter about that account's buy
    Given the seller reports delivery from Google Ad Manager, which has reported 1200 impressions and 4.80 spend so far for the buyer's advertiser "3000001"
    And a media buy "mb-001" owned by "buyer-001" with status "active"
    And a media buy "mb-002" owned by "buyer-001" with status "active"
    And the media buy "mb-002" is on another active account of its buyer's
    And the buyer no longer holds a grant to the account of media buy "mb-002"
    And a media buy "mb-003" owned by "buyer-001" with status "active"
    And the media buy "mb-003" is on a sandbox account of its buyer's
    And the seller's simulator has delivered 640 impressions and 2.56 spend for media buy "mb-003"
    When the Buyer Agent requests delivery metrics for media_buy_ids ["mb-001", "mb-002", "mb-003"]
    Then the response should include "mb-001" with 1200 impressions and 4.8 spend
    And the response should not include delivery data for "mb-002"
    And the response should include "mb-003" with 640 impressions and 2.56 spend
    And Google Ad Manager read delivery for ["mb-001"] and the simulator for ["mb-003"], each acting for the owner of media buy "mb-001" on no account
