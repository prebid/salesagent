# @source repo=adcp ref=v3.2.7 path=docs/creative/task-reference/sync_creatives.mdx
Feature: UC-006 creative assignments on a buy booked through Broadstreet

  @T-UC-006-local-gam-other-ad-server-takes-no-creatives
  Scenario: An ad server that takes no creatives from the seller leaves the assignment as reported
    Given the creative agent serves the reference creative formats
    And the tenant has approval_mode "auto-approve"
    And the buyer holds a package "pkg-banner-a" booked through Broadstreet
    And the buyer syncs a 300x250 image creative "cr-banner" showing "https://example.com/banner.png" assigned to package "pkg-banner-a"
    When the Buyer Agent syncs the creative with assignments
    Then creative "cr-banner" is assigned to package "pkg-banner-a"
