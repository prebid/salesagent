"""BDD binding for the generated UC-001 discovery feature, one scenario at a time.

This module binds scenarios individually. A scenario present only in the feature is not
collected; coverage requires both a binding and verified execution of its steps.

The bindings cover BR-RULE-001 brand access policies, anonymous discovery, BR-RULE-002
advertising-policy checks (including admin Policy page saves), BR-RULE-003
allowed_principal_ids visibility, BR-RULE-004 pricing suppression for anonymous callers,
BR-RULE-005 AI ranking on the seller's own configuration, the no-saved-policy refusal and
channels filter partitions. Steps: ``tests/bdd/steps/domain/uc001_discovery.py``. At the
pinned AdCP 3.2.7, brand access policy, advertising-policy checks, allowed_principal_ids and
ranking are implementation-only and ungraded by upstream storyboards. Anonymous discovery is specified by get_products.mdx's
"Authentication Behavior" section; ``filters.channels`` is graded by the upstream
``media_buy_seller/product_filter_behavior`` storyboard.
"""

from __future__ import annotations

from pytest_bdd import scenario

FEATURE = "features/BR-UC-001-discover-available-inventory.feature"


@scenario(FEATURE, "brand_manifest_policy partition validation - <partition>")
def test_brand_policy_partitions() -> None:
    """The public, credential and brand policies are graded through every transport."""


@scenario(FEATURE, "BR-RULE-001 INV-1 holds - require_auth policy with authenticated caller")
def test_brand_policy_require_auth_authenticated() -> None:
    """A valid credential satisfies the seller's require_auth policy."""


@scenario(FEATURE, "BR-RULE-001 INV-1 violated - require_auth policy with unauthenticated caller")
def test_brand_policy_require_auth_anonymous_refused() -> None:
    """A missing credential is refused by the real authentication boundary."""


@scenario(FEATURE, "BR-RULE-001 INV-2 holds - require_brand policy with brand provided")
def test_brand_policy_require_brand_with_brand() -> None:
    """A supplied brand satisfies the seller's require_brand policy."""


@scenario(FEATURE, "BR-RULE-001 INV-2 violated - require_brand policy without brand")
def test_brand_policy_require_brand_without_brand_refused() -> None:
    """A request omitting brand is refused by the seller's access policy."""


@scenario(FEATURE, "BR-RULE-001 INV-3 holds - public policy allows any caller")
def test_brand_policy_public_anonymous() -> None:
    """Public discovery accepts a request presenting no credential."""


@scenario(FEATURE, "Anonymous discovery - pricing suppressed")
def test_anonymous_discovery_pricing_suppressed() -> None:
    """An anonymous caller sees public products without pricing or restricted products."""


# BR-RULE-003: a product with allowed_principal_ids is silently left out of products[] for a
# caller outside the list, and for an anonymous caller (get_products.mdx "Authentication
# Behavior": anonymous discovery shows public inventory only). No schema field at 3.2.7.


@scenario(FEATURE, "BR-RULE-003 INV-2 violated - principal NOT in allowed list")
def test_principal_outside_allow_list_sees_no_restricted_product() -> None:
    """A product restricted to another principal is left out, with no error."""


@scenario(FEATURE, "BR-RULE-003 INV-3 holds - no allowed_principal_ids restriction")
def test_unrestricted_product_visible() -> None:
    """A product with no allowed_principal_ids is returned."""


@scenario(FEATURE, "BR-RULE-003 INV-4 violated - anonymous request with restricted product")
def test_anonymous_sees_no_restricted_product() -> None:
    """An anonymous caller does not see a restricted product."""


@scenario(FEATURE, "allowed_principal_ids partition validation - <partition>")
def test_principal_restriction_partitions() -> None:
    """Null, empty, in-list, not-in-list and anonymous restrictions, graded on products[]."""


@scenario(FEATURE, "allowed_principal_ids boundary validation - <boundary_point>")
def test_principal_restriction_boundaries() -> None:
    """The allowed_principal_ids boundaries, graded on products[]."""


@scenario(FEATURE, "BR-RULE-004 INV-1 holds - anonymous request, pricing suppressed")
def test_anonymous_pricing_suppressed() -> None:
    """An anonymous caller gets each option's metadata without its price."""


@scenario(FEATURE, "BR-RULE-004 INV-2 holds - authenticated request, full pricing retained")
def test_authenticated_pricing_retained() -> None:
    """An authenticated caller gets the seeded price."""


@scenario(FEATURE, "anonymous_pricing partition validation - <partition>")
def test_anonymous_pricing_partitions() -> None:
    """Authenticated and anonymous callers, graded on pricing_options."""


@scenario(FEATURE, "anonymous_pricing boundary validation - <boundary_point>")
def test_anonymous_pricing_boundaries() -> None:
    """Authenticated and anonymous callers at the boundary, graded on pricing_options."""


@scenario(FEATURE, "BR-RULE-002 INV-1 violated - policy enabled and brief BLOCKED")
def test_policy_blocks_the_brief() -> None:
    """The policy check runs on the seller's own AI configuration, wherever it is stored."""


@scenario(FEATURE, "BR-RULE-002 INV-3 holds - policy disabled, check skipped")
def test_policy_check_skipped() -> None:
    """Checks off: the brief is not checked, whatever the model would answer."""


@scenario(FEATURE, "BR-RULE-002 INV-3 violated - policy enabled with no usable seller AI, CONFIGURATION_ERROR")
def test_policy_check_without_seller_ai_refused() -> None:
    """Checks on with no AI configuration of the seller's own that can run them: setup is incomplete."""


@scenario(FEATURE, "BR-RULE-002 INV-4 holds - policy service unavailable, SERVICE_UNAVAILABLE")
def test_policy_model_unavailable_refused() -> None:
    """The seller's policy model fails, and the request is refused rather than served unchecked."""


@scenario(FEATURE, "Extension - the tenant has saved no advertising policy, <buying_mode> mode")
def test_no_saved_policy_serves_no_products() -> None:
    """No saved policy: CONFIGURATION_ERROR naming the advertising_policy task, in every buying mode."""


@scenario(FEATURE, "BR-RULE-002 INV-5 holds - policy evaluation returns ALLOWED")
def test_policy_allows_the_brief() -> None:
    """The seller's policy model allows the brief, and the request proceeds."""


@scenario(FEATURE, "BR-RULE-002 - the saved prohibitions reach the policy model")
def test_policy_prompt_names_the_saved_prohibitions() -> None:
    """Every list the seller saved reaches the policy model's prompt."""


@scenario(FEATURE, "BR-RULE-002 - get_products enforces the policy saved on the Policy page")
def test_policy_page_save_is_enforced() -> None:
    """The operator's save on the admin Policy page reaches the check get_products runs (#2697)."""


@scenario(FEATURE, "BR-RULE-002 - get_products skips the check when the Policy page saved it off")
def test_policy_page_save_turns_the_check_off() -> None:
    """Checks saved off on the Policy page skip the check, though the model would block the brief (#2697)."""


# ── Catalog-driven discovery (#2710 item 8) ────────────────────────
# Graded as the conformant "seller does not match catalogs" path: get_products.mdx at the
# pinned 3.2.7 makes catalog_applied "Absent or false if ... the seller does not support
# catalog matching". Ungraded by any storyboard.


@scenario(FEATURE, "Catalog-driven discovery - typed catalog matching")
def test_catalog_accepted_without_matching() -> None:
    """A catalog with a brand is accepted; products[] is not narrowed and no match is claimed."""


@scenario(FEATURE, "BR-RULE-005 INV-1 violated - product below 0.1 threshold excluded")
def test_ranking_excludes_below_threshold() -> None:
    """Ranking runs on the seller's own AI configuration and drops a low score."""


@scenario(FEATURE, "BR-RULE-005 INV-2 holds - product at or above 0.1 threshold included")
def test_ranking_orders_by_score() -> None:
    """Ranking orders products by score, which differs from catalog order."""


@scenario(FEATURE, "BR-RULE-005 INV-4 holds - ranking cannot run, products returned unranked")
def test_ranking_falls_back_to_catalog_order() -> None:
    """A failing model or an unusable seller configuration returns catalog order."""


@scenario(FEATURE, "channels partition validation - <partition>")
def test_channels_filter_partitions() -> None:
    """A product matches on the channels it stores; one storing none, on the tenant ad server's defaults."""


# NFR-003 (#2710): the audit rows a get_products call writes, read from audit_logs on every
# transport. Implementation-only, so no storyboard grades it.
@scenario(FEATURE, "NFR-003 - Audit logging for product discovery")
def test_get_products_is_audited() -> None:
    """The get_products row (who, when, request summary, product count) and the policy_check row."""


# BR-RULE-084: catalog requires brand. Spec grounding: media-buy/get-products-request.json
# ``dependencies: {"catalog": ["brand"]}`` and get_products.mdx ("Requires `brand`") at the
# pinned 3.2.7; no storyboard grades it.


@scenario(FEATURE, "BR-RULE-084 INV-1 holds - catalog with brand present")
def test_catalog_with_brand_accepted() -> None:
    """A catalog sent with its brand is accepted."""


@scenario(FEATURE, "BR-RULE-084 INV-2 violated - catalog without brand")
def test_catalog_without_brand_refused() -> None:
    """A catalog without a brand is refused with INVALID_REQUEST naming brand."""


@scenario(FEATURE, "BR-RULE-084 INV-3 holds - no catalog, no dependency constraint")
def test_no_catalog_no_constraint() -> None:
    """Without a catalog, brand is not required."""


@scenario(FEATURE, "catalog brand dependency partition validation - <partition>")
def test_catalog_brand_partitions() -> None:
    """Each catalog/brand combination is accepted, except a catalog without a brand."""


@scenario(FEATURE, "catalog brand dependency boundary validation - <boundary_point>")
def test_catalog_brand_boundaries() -> None:
    """The catalog/brand boundaries, minimal and full brand references included."""


# ── NFR-001: no internal detail in an error (#2710) ─────────────────
# Graded through the wire-safety steps (tests/bdd/steps/domain/security_wire_safety.py):
# transport-errors.mdx Security Considerations at the pinned 3.2.7; no storyboard grades it.
# The one carrier of this obligation: it replaced the hand-authored BR-SECURITY-001 feature.


@scenario(FEATURE, "NFR-001 - Security hardening on product discovery")
def test_untyped_fault_leaks_nothing() -> None:
    """An untyped fault inside get_products reaches the buyer as INTERNAL_ERROR, its text nowhere."""


# BR-RULE-079: buying_mode. Spec grounding: media-buy/get-products-request.json
# /properties/buying_mode at the pinned 3.2.7; no storyboard grades the enum.


@scenario(FEATURE, "Extension *d - buying mode constraint violation - <violation>")
def test_buying_mode_companion_violations() -> None:
    """Each broken companion rule is refused with INVALID_REQUEST naming the companion."""


@scenario(FEATURE, "Dependency and buying mode companion violations are reported together")
def test_buying_mode_and_dependency_violations() -> None:
    """The wire issues include both missing dependencies and forbidden companions."""


@scenario(FEATURE, "A missing mode companion and a missing dependency are reported together")
def test_missing_mode_companion_and_dependency() -> None:
    """The wire issues include the mode's missing companion and the catalog's missing brand."""


@scenario(FEATURE, "A missing refine and a forbidden brief are reported together")
def test_missing_refine_and_forbidden_brief() -> None:
    """The wire issues include refine mode's missing companion and its forbidden brief."""


@scenario(FEATURE, "buying_mode partition validation - <partition>")
def test_buying_mode_partitions() -> None:
    """brief and wholesale are served, refine is refused as unsupported, and the rest by schema."""


@scenario(FEATURE, "buying_mode boundary validation - <boundary_point>")
def test_buying_mode_boundaries() -> None:
    """The enum, companion and minItems boundaries of buying_mode."""


@scenario(FEATURE, "BR-RULE-079 INV-6 holds - pre-v3 client without buying_mode defaults to brief")
def test_missing_buying_mode_served_as_brief() -> None:
    """A request without buying_mode is served as a brief, not refused."""


# ── Core discovery and filters (#2822 PR 1) ─────────────────────────
# brief_relevance and enforced_policies: core/product.json at the pinned 3.2.7;
# required_policies, preferred_delivery_types: media-buy/get-products-request.json;
# filter_diagnostics: media-buy/get-products-response.json ("Sellers MAY populate");
# filters.delivery_type / countries: core/product-filters.json. No storyboard grades these.


@scenario(FEATURE, "Main flow - brief mode discovery")
def test_main_flow_brief_discovery() -> None:
    """A ranked brief answer: every product complete, ordered by score, each with its brief_relevance."""


@scenario(FEATURE, "Wholesale mode - raw inventory access without curation")
def test_wholesale_not_curated() -> None:
    """Wholesale returns the catalog in catalog order, with no brief_relevance and no proposals."""


@scenario(FEATURE, "Empty results - no matching products")
def test_no_matching_products_is_an_empty_success() -> None:
    """Every product scored below the threshold: a completed response with an empty products[]."""


@scenario(FEATURE, "preferred_delivery_types is accepted without hard-excluding other delivery types")
def test_preferred_delivery_types_excludes_nothing() -> None:
    """A preferred delivery type keeps products of every other type."""


@scenario(FEATURE, "required_policies filters products to those complying with every requested registry policy")
def test_required_policies_filter() -> None:
    """Only products enforcing every requested registry policy are returned."""


@scenario(FEATURE, "filter_diagnostics distinguishes filter-excluded from no-inventory on an empty result")
def test_filtered_out_without_diagnostics() -> None:
    """Filters excluding every candidate give an empty completed result with no filter_diagnostics block."""


@scenario(FEATURE, "Filtered discovery - structured AdCP filters applied")
def test_delivery_type_and_countries_filters() -> None:
    """filters.delivery_type and filters.countries each exclude the products they do not match."""


@scenario(FEATURE, "Paginated discovery - first page with more results available")
def test_paginated_first_page() -> None:
    """A full page advertises a continuation when another product matches."""


@scenario(FEATURE, "Paginated discovery - subsequent page via cursor")
def test_paginated_next_page() -> None:
    """The seller's own cursor retrieves the next product without repeating the first page."""


@scenario(FEATURE, "Paginated discovery - last page with no more results")
def test_paginated_last_page() -> None:
    """A terminal page omits the continuation cursor."""


@scenario(FEATURE, "Paginated discovery rejects a <fault> cursor")
def test_paginated_cursor_rejection() -> None:
    """The wire refusal identifies the invalid continuation on every transport."""


@scenario(FEATURE, "Paginated discovery preserves the first ranking when the model <change>")
def test_paginated_ranking() -> None:
    """A continuation keeps the original ranking and its explanations."""


@scenario(FEATURE, "Paginated discovery rechecks access before returning a ranked product")
def test_paginated_visibility_change() -> None:
    """A previously ranked product can no longer be returned after access is revoked."""


@scenario(FEATURE, "Paginated discovery rejects a ranked cursor for another brief")
def test_paginated_ranked_query_mismatch() -> None:
    """A ranked continuation is bound to its original brief."""
