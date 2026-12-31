# BDD strict-marker debt

`tests/bdd/conftest.py` names item ids from this file in the `reason` text of
about a dozen xfail markers, so this file is the register those reasons point
at. Each item is either a production gap or a test defect that keeps a scenario
xfailed.

**Goal:** zero non-strict xfail markers. A scenario is `pass`, `fail`, or
`xfail-strict`.

This page was rewritten against the source after the boundary rework. The
mechanisms several items described — per-transport account resolution,
`enrich_identity_with_account`, the `*_raw` transport wrappers, and
`Transport.IMPL` — no longer exist. So this page restates the items that named
them in terms of what the code does, and it marks a closed gap as closed rather
than deleting the item, because conftest reasons still cite the ids.

## Where each item stands

| Item | Status | Basis |
|------|--------|-------|
| C1 / C2 (account not resolved per transport) | Restated — resolution closed, result scoping open | `_resolve_identity` in [`resolved_identity.py`](../src/core/resolved_identity.py) and `_get_target_media_buys` in [`media_buy_delivery.py`](../src/core/tools/media_buy_delivery.py) |
| C3 (cross-principal access) | Closed | reconciled against adcp 3.1.1; the gap was in the grading |
| C4 (pydantic `ValidationError` not translated) | Closed | `adcp_error_for` in [`exceptions.py`](../src/core/exceptions.py) checks `ValidationError` before `ValueError` |
| C5 (`include_package_daily_breakdown` no-op) | Open | `get_media_buy_delivery` sets `daily_breakdown=None` on the package result |
| C6 (date-range validation in the success envelope) | Closed | `get_media_buy_delivery` raises `AdCPValidationError` for `start_dt >= end_dt` |
| C7 (end-only `date_range` default) | Open, restated | `get_media_buy_delivery` builds `MediaBuyReportingPeriod` from a 30-day fallback when either date is absent |
| C10 (description-only spec constraints) | Half closed | `_get_media_buy_delivery_impl` calls `_validate_attribution_window`. The geo system requirement still lacks a validator. |
| C11 (`reporting_period` echo) | Closed | The `T-UC-004-daterange` graduation note in [`tests/bdd/conftest.py`](../tests/bdd/conftest.py) explains how a greedy step shadowed `when_request_date_range` |
| B1 (Gherkin `pending_activation`) | Closed in the feature, dead rows in conftest | `T-UC-004-boundary-status-filter` Examples in [`BR-UC-004-deliver-media-buy-metrics.feature`](../tests/bdd/features/BR-UC-004-deliver-media-buy-metrics.feature) |
| B2 (`date_range` sent as a fake kwarg) | Closed | `when_partition_date_range` and `when_boundary_date_range` call `_dispatch_date_range_partition` in [`uc004_delivery.py`](../tests/bdd/steps/domain/uc004_delivery.py) |
| B3 (symbolic resolution/ownership labels) | Closed | `_dispatch_resolution` and `_dispatch_ownership_partition` in `uc004_delivery.py` |
| B4 (`sampling_method` on the wrong feature) | Closed | the two outlines are deleted; `BR-UC-004-deliver-media-buy-metrics.feature` carries a RETIRED note in their place |
| B5 (`webhook_credentials` wrong dispatch) | Closed | `when_partition_credentials` and `when_boundary_credentials` call `_validate_reporting_webhook_credentials` in `uc004_delivery.py` |
| B6 (`disclosure_positions` filter) | Closed | `get_format_disclosure_positions` in [`creative_formats.py`](../src/core/tools/creative_formats.py) and `_DISCLOSURE_POSITION_PARTITIONS` in [`when_request.py`](../tests/bdd/steps/generic/when_request.py) |
| B7 (UC-006 faked `AdCPValidationError`) | Closed | `SyncCreativesRequest.account` is required; the impl takes `AccountIdentity` |
| H1 / H2 (`_assert_partition_outcome` under-asserts) | Closed | `_assert_partition_outcome` uses `assert_wire_error` in [`then_payload.py`](../tests/bdd/steps/generic/then_payload.py) |

## Open items

### C1 / C2 — the resolved account does not narrow the delivery read

The original pair said the A2A skill dropped the `account` parameter and only
REST resolved it. Neither half survives: every transport hands the raw payload
to `serve`, and `_resolve_identity` calls `_load_account` before building the
identity (`src/core/resolved_identity.py`). `find_account` in
[`account_lookup.py`](../src/core/database/repositories/account_lookup.py) checks access. An
inaccessible account is a typed refusal on all transports.
`GetMediaBuyDeliveryRequest` declares `account` as an optional field, which makes
the identity an `AccountIdentity` whenever a request names one.

What is still true is narrower: `get_media_buy_delivery` never reads
`identity.account`. In `src/core/tools/media_buy_delivery.py`,
`_get_target_media_buys` selects by tenant and principal via
`repo.get_by_principal(principal_id, media_buy_ids=...)` or the same lookup
without an ID filter. Naming an account changes
which account must be accessible and nothing about which buys come back. Before
flipping the scenarios that assert an account-scoped read, ground the obligation
in the pinned spec: it is not settled here whether delivery results must be
narrowed by account.

- **Where conftest cites it:** the `T-UC-004-boundary-account` row
  in `_UC004_GENUINE_XFAIL_ROWS` in `tests/bdd/conftest.py`, whose only remaining substring is
  `impl-account_id present + not found` — an `impl` nodeid that can no longer
  exist.
- **Severity:** P2.

### C5 — `include_package_daily_breakdown` is a no-op

`GetMediaBuyDeliveryRequest` declares the flag, but `get_media_buy_delivery` sets
`daily_breakdown=None` (`src/core/tools/media_buy_delivery.py`). The valid
rows pass without the response differing, so the coverage is vacuous until the
Then step grades the shape differential too.

- **Unblocks:** populate `daily_breakdown` per package when the flag is set,
  strengthen the Then step, then flip to strict.
- **Severity:** P2.

### C7 — an end-only `date_range` reports the last 30 days

`get_media_buy_delivery` in `src/core/tools/media_buy_delivery.py` uses the
buyer's dates only when BOTH are present. Otherwise `MediaBuyReportingPeriod`
runs from `now - 30d` to `now`. An `end_date` supplied alone is ignored
entirely, not merely paired with a default start. The spec asks for the start to
default to the media buy's creation date.

- **Unblocks:** honour a one-sided window, defaulting the missing start to
  `MediaBuy.created_at`.
- **Where conftest cites it:** `_UC004_GENUINE_XFAIL_ROWS` in `tests/bdd/conftest.py`
  (`T-UC-004-daterange-end-only`).
- **Severity:** P3.

### C10 — the geo `system` requirement has no validator

The attribution half of this item is closed: `_validate_attribution_window`
refuses a campaign-unit window with `interval != 1`
(`src/core/tools/media_buy_delivery.py`), and `_get_media_buy_delivery_impl` calls it
before delegating, so every transport gets the same refusal.

The geo half is open. The pin states the `metro` / `postal_area` requirement for
`system` in a field description only, and no local extending class adds a model
validator for it, so production accepts `geo_level=metro` with no `system`.

- **Unblocks:** a `model_validator(mode="after")` on the extending geo model, or
  an upstream AdCP change adding the constraint to the schema.
- **Where conftest cites it:** `_UC004_GENUINE_XFAIL_ROWS` in `tests/bdd/conftest.py`
  (`T-UC-004-boundary-reporting-dims`, row `geo with geo_level=metro but no
  system`).
- **Severity:** P3.

## Closed items, kept for the ids conftest still names

- **B4** — the two `sampling_method` outlines are deleted, not corrected. The
  field appears nowhere in the pinned 3.1 schemas:
  `get-media-buy-delivery-request.json` declares twelve properties and none is
  it, and no pinned enum carries `random` / `stratified` / `recent` /
  `systematic`. So the outlines' own "valid" rows asked this seller to accept an
  invented field, and their "invalid" row asked for a refusal the specification
  never requests. They passed anyway, which is what hid the defect: the DTO
  declares no `sampling_method`, so the accepted-shape strip refuses it as an
  undeclared field with `INVALID_REQUEST` — the identical rejection the "valid"
  rows received, so the Then could not tell "this enum value is refused" from
  "this field does not exist". `BR-UC-004-deliver-media-buy-metrics.feature`
  carries a RETIRED note where they were. The one real sampling concept in the
  pin is `failures_only`, a boolean on a different tool, already graded at
  `BR-UC-024-content-compliance.feature`.

- **C3** — production answers a non-owned media buy like a nonexistent one: no
  delivery data plus a `MEDIA_BUY_NOT_FOUND` advisory per id. That is the
  fail-closed answer L1 security asks for, and the entry's demand for a hard 403
  discloses that someone else's buy exists. The scenarios were the defect: they
  asserted a verdict word the step had to interpret, and their When injected a
  fabricated identity as a request kwarg, so no transport tested ownership. Both
  outlines name the outcome in their Examples, and the When presents a second
  principal's token.
- **C4** — `adcp_error_for` maps a pydantic `ValidationError` to
  `AdCPInvalidRequestError`, with the field and the `issues[]` entries derived
  from the error, and it checks that mapping before the `ValueError` branch the
  error subclasses (`src/core/exceptions.py`). Rows that failed only
  for the missing translation graduated. The note above
  `T-UC-004-partition-reporting-dims` in `tests/bdd/conftest.py` lists those
  rows and explains that `geo_metro_missing_system` stayed because it did not xpass.
- **C6** — an inverted or equal window raises `AdCPValidationError`
  in `get_media_buy_delivery` (`src/core/tools/media_buy_delivery.py`) instead of returning the error
  inside a success envelope.
- **B1** — the UC-004 feature no longer uses `pending_activation`. The
  status-filter boundary Examples name `pending_creatives` as the first enum
  value and list all seven statuses in the `all 7 statuses in array` row of `T-UC-004-boundary-status-filter`.
- **B2** — `_dispatch_date_range_partition` translates the symbolic label into
  real `start_date` / `end_date` kwargs
  (`tests/bdd/steps/domain/uc004_delivery.py`).
- **B3** — `when_partition_resolution` and `when_boundary_resolution` use
  `_dispatch_resolution` to translate the symbolic label. `when_partition_principal`
  and `when_boundary_ownership` use `_dispatch_ownership_partition` to change
  the caller (`tests/bdd/steps/domain/uc004_delivery.py`).
- **B5** — the credentials rows validate the reporting-webhook authentication at
  the `create_media_buy` boundary. `_validate_reporting_webhook_credentials`
  in `tests/bdd/steps/domain/uc004_delivery.py` constructs the request through
  `CreateMediaBuyRequestFactory.build`. It checks the credential or scheme
  field locally, without dispatching `get_media_buy_delivery`.
- **B6** — production filters on `disclosure_positions` with AND semantics, and
  `get_format_disclosure_positions` inside `_list_creative_formats_impl`
  reads `disclosure_capabilities` with a fallback to `supported_disclosure_positions`
  (`src/core/tools/creative_formats.py`). `_partition_disclosure` takes the
  `all_positions` case from `_DISCLOSURE_POSITION_PARTITIONS`, which lists
  the eight real enum values (`tests/bdd/steps/generic/when_request.py`).
- **B7** — `SyncCreativesRequest.account` is required, so `_sync_creatives_impl`
  declares `AccountIdentity` and the boundary resolves the account before it
  runs; validation refuses a request that names none. The
  `_UC006_VALIDATION_XFAIL` set no longer exists in conftest.
- **H1 / H2** — `_assert_partition_outcome` has no bare `invalid` branch left.
  The Examples cell names the wire code and the assertion goes through the
  harness's `assert_wire_error` against the envelope the buyer received
  (`tests/bdd/steps/generic/then_payload.py`).

## Stale reason text in conftest

The following cases are in `pytest_collection_modifyitems` in `tests/bdd/conftest.py`.

- The `T-UC-004-boundary-account` row and the `T-UC-004-boundary-status-filter`
  row both key on `impl-` / `pending_activation` substrings that no nodeid can
  match (see `_UC004_GENUINE_XFAIL_ROWS`).
- One reason still cites C4 as the cause (the `T-UC-004-partition-reporting-dims`
  `geo_metro_missing_system` row) although the translation landed; that row stays
  for a different, unnamed reason. It was three until the adcp 9.0.0 pin: the two
  `include_package_daily_breakdown` rows citing C4 were never translation cases —
  they were lax **coercion** of a non-boolean string, and they graduated when the
  SDK typed the field strict, so their entries are gone from `tests/bdd/conftest.py`.
- `is_impl` in the `_acc_notfound_fail` check and the `impl-` ledger
  substrings are dead with the transport.

## Lifecycle of an entry

1. File the item here with a stable id.
2. Name that id in the conftest marker's reason.
3. Close the gap in production or in the test.
4. Flip the marker to `strict=True`, or remove it when no rows stay xfailed.
5. Move the item to "Closed items" here with the file and the symbol or scenario that closed it.
6. Delete the item once no conftest reason names its id.

Step 4 forces step 5: once you set `strict=True`, drift on that scenario fails
the suite instead of passing quietly.

## UC-026 connected to the suite, and what it now admits

UC-026 (package media buy) had never graded anything. Its 75 scenarios, its
2784-line step module and its own xfail tag set were all written and maintained,
while every node xfailed at fixture setup with `No harness wired for UC-026`.
Nothing flagged it, because the use case is absent from `dormant_scenarios.txt`
too, so it read as ordinary xfail volume.

The harness was never the missing piece. `MediaBuyDualEnv` in
[`tests/harness/media_buy_dual.py`](../tests/harness/media_buy_dual.py) extends
`MediaBuyCreateEnv` with update dispatch for UC-026. The composite environment
was built for UC-026 and UC-003 and left unreferenced. UC-026 was disconnected in two independent
places, either of which alone was fatal:

1. no row in `_UC_BUCKET_ROUTES`, so no environment was ever built;
2. `tests.bdd.steps.domain.uc026_package_media_buy` absent from
   `pytest_plugins`, so no sentence had a binding.

Wiring both turns several hundred nodes that reported nothing into a few hundred
that pass and a smaller set that states precisely what is missing. Nothing
fails.

### Read this before trusting an xfail here

A tag in `_UC026_XFAIL_TAGS` xfails every parametrized row it carries, so
whole-tag xfail is a coverage decision rather than bookkeeping. Listing an
outline that fails two rows out of twelve converts the other ten from passing to
xpassed, which removes grading instead of adding it. That mistake was made and
measured here: routing the keyword, replacement and format-id outlines by tag
cut the passing count by more than half. Those are keyed by ROW in
`_UC026_PARTITION_SELECTIVE` instead. Only the tags that fail wholesale on a2a,
mcp and rest alike belong in the set.

Every reason is the assertion the scenario reports. The misclassification
tripwire in `conftest.py` refuses a dormancy or a Given-side error dressed as a
production gap, and each entry below cleared it.

### An xpass is not automatically a graduation

Measured in `innet_091026_1343`, 127 of the repo's 134 xpasses were in this one
module, and they split two ways:

* **36 graduated** — eight routing entries covering nine rows, each xpassing on
  all four transports with a Then that reads the wire. Seven tags came out of
  `_UC026_XFAIL_TAGS` (`main-explicit-formats`, the three `ext-g` immutable-field
  refusals, `inv-195-1`, `inv-089-2`, `inv-197-4`), and `ext-b` was narrowed from
  the whole tag to its one failing row — `budget`, which 3.2.1 no longer requires.
* **87 were vacuous** — the `[rest-...-success` rows in
  `_UC026_PARTITION_SELECTIVE`. Their stated reason ("REST update dispatch not
  wired") is closed, so they xpass; but every one ends in `the outcome should be
  <outcome>`, whose success branch grades no effect. The effect assertion was
  written and run: `partition-keyword-add`'s `new_keyword` and
  `existing_keyword_update_bid` rows went xpass → FAIL, 6 of 6 in-process nodes,
  on "update response carries no package". A strengthened Then that fails for a
  production reason is why the routing stays.
* **4 were grading the wrong tool** — `ext-i`. Adding its own ungraded POST-F2
  (`the error field should contain "package_id"`) turned the xpass into FAIL with
  `got 'packages[0].product_id'`: the scenario has no Given that creates a media
  buy, so `update_kwargs` carries no `media_buy_id`, `_is_update_request`
  (`tests/harness/media_buy_dual.py`) discriminates on exactly that key, and
  the flat body is dispatched to **create_media_buy**. Create and update share one
  error-envelope schema, which is why `INVALID_REQUEST` / suggestion /
  `correctable` all held on the wrong tool.

The discriminator is the Then, not the green mark. Two of the three outcomes above
were invisible until an assertion was added, and the `field` pointer is the one
part of an error envelope that says which request was actually validated.

### Production is not ready — graded, not assumed

| Gap | Tag or rows |
|---|---|
| `format_ids` is not defaulted to the product's formats when the package omits them. 3.2.1 `core/package.json` marks the field deprecated-until-4.0 and still says "Sellers SHOULD echo this field whenever the request included it", so the obligation holds under the pin. The ECHO half is fixed — `main-explicit-formats` graduated | `main-required-fields` |
| a `format_id` the product does not carry is accepted instead of refused | `boundary-format-ids`, `partition-format-ids` (unsupported rows only) |
| `price_breakdown` is absent from the create response, so the default `list_price == option rate` claim has nothing to read | `inv-196-3` |
| keyword and negative-keyword conflict validation, and empty-value validation, are missing on EVERY transport — the earlier "missing on the REST update path (a2a and mcp pass the same rows)" reading was wrong: a2a and mcp pass those rows through the same effect-free Then, not through a validation they implement | the eight `kw` and `neg-kw` row entries |
| `update_media_buy` returns `affected_packages=[]`, so no update scenario can grade its effect. `src/core/tools/media_buy_update.py` appends an `AffectedPackage` at five sites only (841 budget, 926 creative_ids, 1008 creatives, 1158 creative_assignments, 1191 targeting_overlay); `paused` (761) applies through the adapter and appends nothing, and the four keyword-op field names appear NOWHERE under `src/` — accepted by the inherited DTO and silently discarded. Same on all three in-process transports, so one seller gap, not a divergence. 3.2.1 `update-media-buy-response.json` requires "full Package objects showing complete post-update state ... sellers MUST NOT return package_id-only stubs", and permits `[]` only for "campaign-level updates that do not modify packages". The five populated sites also return stubs: `AffectedPackage` sets `package_id` + `paused` and marks its other two fields `exclude=True` | `alt-update`, `alt-pause`, `alt-resume`, the `alt-keyword*` and `alt-negative-keyword*` tags, `alt-cancel`, and every `[rest-...-success` row entry |
| `@T-UC-026-ext-i` dispatches **create_media_buy**, not update: no Given creates a media buy, so there is no `media_buy_id` for `_is_update_request` to discriminate on. A harness gap, same family as `ext-j` — production is answering a different question than the scenario asks | `ext-i` |
| `targeting_overlay` is not replaced wholesale on update. NOTE for regrounding: 3.2.1 `media-buy/package-update.json` retypes `targeting_overlay` as a per-dimension PATCH ("A non-null dimension replaces its current value; null clears it"), so the wholesale-replacement obligation these two scenarios assert may itself be over-specified against the current pin | `boundary-replacement`, `partition-replacement` (overlay rows only) |
| a package with no `budget` is refused through the request-level accepted-shape `oneOf`, whose pydantic error has `loc ()` — so the envelope names no field and the buyer is not told what is missing. 3.2.1 `media-buy/package-request.json` requires only `product_id` and `pricing_option_id`, and names `UNSUPPORTED_FEATURE` for the seller-optimized case | `ext-b` (`budget` row only) |

### The harness is not ready — one scenario, stated as such

`@T-UC-026-ext-j` opens "the Buyer owns a media buy with a package that has
already settled". Nothing reaches that state: settlement is billing-side, no
buyer-facing request performs it, and no seeding path writes one. Its Given
creates the package and stops, so production receives an ordinary active package
and cancels it rather than refusing with `NOT_CANCELLABLE`.

Production is not failing there. It is answering a different question than the
scenario means to ask, and the xfail says so rather than blaming the seller.
Graduating it needs a way to persist a settled package, after which the scenario
grades the refusal for real.

The sibling precondition — an already-canceled package — is realized rather than
asserted: the Given creates the package and then cancels it through the real
update path, which is a buyer-facing operation. That scenario grades for real.

### Two defects this exposed, both fixed

- **A label mistaken for a key.** The feature names its product `prod-1` while
  the shared seed creates `prod_1`, and five steps asserted the two matched.
  Requests are built from the seeded row's own id, so the feature's spelling
  never reached the wire and the two were never required to agree. The package
  builder now resolves the label the way `pricing_option_id` already did, and
  only for the label the scenario declared, so a scenario deliberately naming an
  absent product still gets its refusal.
- **Two scenarios that could not run on any transport.** "Create package via
  MCP" and "Create package via REST" graded identical behaviour, differed only
  in an arbitrary budget, and the second contradicted its own title by naming an
  A2A task. Their `@mcp` and `@rest` tags put them in `_TRANSPORT_SPECIFIC_TAGS`,
  which skips parametrization on the premise that the When steps dispatch
  explicitly — UC-026's do not. They are one transport-independent scenario now,
  running on all three.
