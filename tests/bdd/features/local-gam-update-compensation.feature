# Hand-authored GH2682 regression. Existing SDK-derived pin: AdCP 3.2.7.
# update_media_buy.mdx, Compatibility transaction boundary, lines 23–30:
# one request is one atomic mutation and a rejected update changes no package/MediaBuy.
# The upstream total_budget_redistribution storyboard grades successful redistribution;
# external compensation after a later SOAP refusal is ungraded there.
# GAM v202602 LineItemError.UPDATE_ARCHIVED_LINE_ITEM_NOT_ALLOWED forbids updating an
# archived line item. Before the request, archive only the second package's real line
# item and snapshot that state. The first budget is admissible and reaches GAM first.
# https://developers.google.com/ad-manager/api/reference/v202602/LineItemService.LineItemError
# @source repo=adcp ref=v3.2.7 path=docs/media-buy/task-reference/update_media_buy.mdx section="Compatibility transaction boundary"
Feature: A refused GAM update restores an earlier package budget mutation

  @T-UC-003-local-gam-budget-compensation @post-f1 @post-f2 @post-f3
  Scenario: a later package budget refusal restores the earlier accepted budget
    Given a GAM buy with two package budgets whose second requested budget GAM refuses
    When the Buyer Agent sends the update_media_buy request
    Then the operation should fail with error code "AD_SERVER_UPDATE_FAILED"
    And the refused update leaves both seller and GAM package budgets and revision unchanged
