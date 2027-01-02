# Hand-authored feature — not compiled from adcp-req
# Admin UI BDD scenario for the operator's media buy page (prebid/salesagent#2647)

Feature: BR-ADMIN-MEDIA-BUY-PAGE The operator's media buy page shows what the seller recorded
  As a publisher operating one tenant
  I want the media buy page to show each package's budget as the seller records it
  So that the page agrees with what get_media_buys tells the buyer after an update

  # A package's budget has one record: the media_packages.budget column. update_media_buy
  # writes it (src/core/tools/media_buy_update.py) and get_media_buys reads it
  # (src/core/tools/media_buy_list.py). package_config keeps the budget the package was
  # created with, which an update does not change. The admin UI is not AdCP protocol, so
  # no spec section applies; the column being the seller's one budget record is the rule.
  #
  # The admin harness drives admin pages and cannot call update_media_buy, so the Given
  # stores the row an updated package holds: the column at the new budget and
  # package_config at the creation budget.

  Background:
    Given an admin user is authenticated for tenant "test-tenant"

  @T-ADMIN-MBPAGE-001 @main-flow
  Scenario: The page shows a package's budget after an update changed it
    Given the buy "mb_updated" holds package "pkg_001" with a budget of 7000, created with 5000
    When the operator opens the page of the buy "mb_updated"
    Then the page shows the package "pkg_001" with the budget "$7000.00"

  # The page's delivery metrics are read as the buy's owner on the buy's own account, through
  # the adapter of the buy's ad-server connection (docs/design/ad-server-boundary.md, "Work outside
  # a request"). The seller's mock ad server answers with the figures the Given seeds.
  @T-ADMIN-MBPAGE-002 @main-flow
  Scenario: The page shows an active buy's delivery figures
    Given the buy "mb_live" is active, and its ad server reports 1200 impressions and 34.50 spend
    When the operator opens the page of the buy "mb_live"
    Then the page shows delivery of "1,200" impressions and "USD 34.50" spend

  # A buy whose product the seller deleted reaches no ad server until #2483 archives products
  # instead. The page shows what the delivery read reports for it, as the daily delivery report
  # does: zero figures and the advisory for seller-owned stored state (docs/design/
  # ad-server-boundary.md, "Products under a live buy").
  @T-ADMIN-MBPAGE-003
  Scenario: The page shows a buy whose product was deleted with zero figures and the delivery read's advisory
    Given the buy "mb_live" is active, and its ad server reports 1200 impressions and 34.50 spend
    And the seller deleted the product of the buy "mb_live"
    When the operator opens the page of the buy "mb_live"
    Then the page shows delivery of "0" impressions and "USD 0.00" spend
    And the delivery figures carry the advisory X_PREBID_PERSISTED_VALUE_UNRENDERABLE

  # A seller whose record names an ad server this deployment doesn't run: the page names the
  # factory's refusal by its operator face, as the tenant index and the settings page do.
  @T-ADMIN-MBPAGE-005
  Scenario: The page renders a buy on a seller whose ad server is unknown, naming the refusal where the metrics would be
    Given the buy "mb_live" is active, and its ad server reports 1200 impressions and 34.50 spend
    And the seller runs the "__no_such_ad_server__" ad server
    When the operator opens the page of the buy "mb_live"
    Then the page shows no delivery figures, and names the refusal AdServerNotAvailable

  # An ad server that fails the delivery read: the read reports the buy's advisory (SERVICE_UNAVAILABLE)
  # and no figures, and the page names it where the figures would be.
  @T-ADMIN-MBPAGE-006
  Scenario: The page renders a buy whose ad server fails the delivery read, naming the advisory where the metrics would be
    Given the buy "mb_live" is active, and its ad server reports 1200 impressions and 34.50 spend
    And the seller's ad server fails every delivery read
    When the operator opens the page of the buy "mb_live"
    Then the page shows no delivery figures, and names the advisory SERVICE_UNAVAILABLE

  # An approved buy before its flight has no delivery to report: the delivery read answers nothing
  # for a buy whose status is pending_start (src/core/tools/media_buy_delivery.py,
  # delivery_for_media_buy), whatever its ad server would answer. The page says so in the card
  # where the figures would be.
  @T-ADMIN-MBPAGE-007
  Scenario: The page of an approved buy that has not started says no delivery is reported yet
    Given the buy "mb_future" is approved, starts next week, and its ad server reports 1200 impressions and 34.50 spend
    When the operator opens the page of the buy "mb_future"
    Then the page shows no delivery figures, and says no delivery is reported yet

  # The card shows the delivery read's row for the buy, so it carries what the buyer's read does:
  # spend in the buy's own currency and the clicks the ad server reported, with the CTR derived
  # from them. AdCP 3.2.7 media-buy/get-media-buy-delivery-response.json, media_buy_deliveries[].currency:
  # "For AdCP-authored buys it MUST equal the media-buy currency"; core/delivery-metrics.json: ctr is
  # "Click-through rate (clicks/impressions)", maximum 1, which the page shows as a percentage
  # (get_media_buy_delivery.mdx prints `(delivery.totals.ctr * 100).toFixed(2)`%).
  # @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/media-buy/get-media-buy-delivery-response.json pointer=/properties/media_buy_deliveries/items/properties/currency
  # @source repo=adcp ref=v3.2.7 path=dist/schemas/3.2.7/core/delivery-metrics.json pointer=/properties/ctr
  @T-ADMIN-MBPAGE-008
  Scenario: The page shows a EUR buy's spend in euros, and the clicks and CTR its ad server reported
    Given the buy "mb_eur" is active in EUR, and its ad server reports 2000 impressions, 50.00 spend and 40 clicks
    When the operator opens the page of the buy "mb_eur"
    Then the page shows exactly these delivery figures:
      | figure       | shown     |
      | Impressions: | 2,000     |
      | Spend:       | EUR 50.00 |
      | Clicks:      | 40        |
      | CTR:         | 2.00%     |

  # The page reads delivery up to tomorrow, an exclusive end (get_media_buy_delivery.mdx at v3.2.7:
  # end_date is "exclusive"), so today's figures are included. The window bounds the figures only: a
  # buy's status is its current one (the same page: `status` is the "Current status"), so a buy
  # starting tomorrow has not started and has no delivery to report.
  @T-ADMIN-MBPAGE-009
  Scenario: The page of an approved buy starting tomorrow says no delivery is reported yet
    Given the buy "mb_tomorrow" is approved, starts tomorrow, and its ad server reports 1200 impressions and 34.50 spend
    When the operator opens the page of the buy "mb_tomorrow"
    Then the page shows no delivery figures, and says no delivery is reported yet

  # Interim: the owner's 2026-12-16 ruling lets reads proceed on a suspended account
  # (docs/accounts/overview.mdx :117 at v3.2.7); this row flips when the run re-checks the
  # account per task (#2903, #2904). Today the owner does not resolve, so the page names that.
  @T-ADMIN-MBPAGE-004
  Scenario: The page renders a buy on a suspended account, naming the refusal where the metrics would be
    Given the buy "mb_live" is active, and its ad server reports 1200 impressions and 34.50 spend
    And the account of the buy "mb_live" is suspended
    When the operator opens the page of the buy "mb_live"
    Then the page shows no delivery figures, and names the refusal ACCOUNT_SUSPENDED
