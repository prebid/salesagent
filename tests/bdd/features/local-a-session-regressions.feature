# SDK-derived pin3.2.7: docs/media-buy/task-reference/get_media_buy_delivery.mdx
# requires returning an owned buy with zero/partial metrics when data is unavailable.
# Mock seed precedence is seller test-adapter behavior, ungraded by upstream storyboard.
# docs/media-buy/task-reference/update_media_buy.mdx permits submitted for review.
# These replace reworked behavior tests that patched our database/repositories.
Feature: Caller-owned adapter inputs preserve media-buy behavior

  @T-UC-004-local-a-session-future-zero-delivery @a-session-readback @extension
  Scenario: A future Mock booking returns zero delivery before its flight
    Given a valid create_media_buy request with:
      | field      | value                    |
      | start_time | 2099-01-01T00:00:00+00:00 |
      | end_time   | 2099-01-08T00:00:00+00:00 |
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    When the Buyer Agent requests delivery for the media buy it just created
    Then the created buy's delivery totals are 0 impressions and 0 spend

  @T-UC-004-local-a-session-simulation-precedence @a-session-readback @extension
  Scenario: Caller-read simulated delivery takes precedence over the future Mock booking
    Given a valid create_media_buy request with:
      | field      | value                    |
      | start_time | 2099-01-01T00:00:00+00:00 |
      | end_time   | 2099-01-08T00:00:00+00:00 |
    When the Buyer Agent sends the create_media_buy request
    Then the response should succeed
    Given the created buy's configured delivery is 5000 impressions and 50 spend
    When the Buyer Agent requests delivery for the media buy it just created
    Then the created buy's delivery totals are 5000 impressions and 50 spend

  @T-UC-003-local-a-session-update-review @a-session-update @extension
  Scenario: A real update requiring seller review returns a submitted task
    Given the existing buy is active and the Mock seller requires review for updates
    When the buyer requests a 6000 budget for the existing package
    Then the response status should be "submitted"
    And the response should contain a task_id
    And the submitted update does not claim applied buy or package results
