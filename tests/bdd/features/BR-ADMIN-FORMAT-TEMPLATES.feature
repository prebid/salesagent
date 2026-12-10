Feature: Creative format template choices in product authoring
  As an authenticated seller operator
  I can see the same template choices for either spelling of a registered adapter.

  @T-ADMIN-FORMAT-TEMPLATES
  Scenario Outline: Template choices follow the adapter registration
    Given an admin user is authenticated for tenant "bdd_admin_tenant"
    When the operator requests creative format templates for "<adapter>"
    Then the available creative format templates are exactly "<templates>"

    Examples:
      | adapter           | templates                                         |
      | gam               | display_static,video_hosted,video_vast,native       |
      | google_ad_manager | display_static,video_hosted,video_vast,native       |
      | mock              | display_static,video_hosted,video_vast,native,audio |
