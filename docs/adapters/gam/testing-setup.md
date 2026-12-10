# GAM testing setup

The manual scripts create real GAM objects. Use only a designated test network,
advertiser, trafficker and ad unit, with credentials for that network.

The automated BDD suites also exercise real GAM: in-process transports use the
production adapter over a SOAP client stand-in; `bdd_e2e` uses the network declared
by `ToolingSettings.gam_suite_network()` and reads its objects back. Run these
suites through Cassini. The manual scripts supplement those checks with explicit
resource selection and operator inspection.

## Manual booking and lifecycle smoke

```bash
python tests/manual/test_gam_automation_real.py \
  --network-code YOUR_TEST_NETWORK_CODE \
  --advertiser-id YOUR_TEST_ADVERTISER_ID \
  --trafficker-id YOUR_TEST_TRAFFICKER_ID \
  --ad-unit-id YOUR_TEST_AD_UNIT_ID
```

Supply the OAuth refresh token through `GAM_TEST_REFRESH_TOKEN`, or the existing
`--refresh-token` argument. No dry-run mode is implemented.

The script books a small non-guaranteed package, checks pause/resume results using
the returned line-item IDs, and books a guaranteed package to check its
`requires_activation_approval` fact. Products and their configuration are supplied
as in-memory `LegacyProductInputs`; no seller database rows are seeded or deleted.
The shared implementation lives in `tests/manual/_gam_smoke_helpers.py`; both
existing script paths remain launchers. Its booking helper builds the current request with the existing factories
and `AdapterCreateRequest.from_buyer_request`, using aware UTC flight dates.

`requires_activation_approval` and `requires_order_approval_polling` are adapter
result facts. The core controller owns the workflow rows and background effects.
This direct-adapter script does not create or verify those effects, and it does
not interpret either fact as a buyer-facing status. A successful booking alone
also does not prove that GAM approved the order.

Cleanup calls the adapter's separate `archive_order()` operation for each order
whose ID was returned, checks its result, and makes a cleanup failure fail the
script. Keep the printed IDs if cleanup fails. A vendor failure after creating an
object but before returning its ID requires inspecting GAM and the error output;
this script does not implement external compensation.

## Manual custom-targeting inspection

```bash
python tests/manual/test_gam_supported_only.py
```

This entrypoint reads `.gam-test-config.json` in the repository root. The file is
ignored by git and contains credentials; never commit it. The resources must
already exist and be explicitly designated for tests. The script does not discover
or create targeting keys.

```json
{
  "environment": "TEST",
  "test_network": {"network_code": "YOUR_TEST_NETWORK_CODE"},
  "test_ad_units": {"root_ad_unit_id": "YOUR_TEST_AD_UNIT_ID"},
  "test_advertisers": {"primary_test_advertiser": "YOUR_TEST_ADVERTISER_ID"},
  "test_users": {"trafficker_id": "YOUR_TEST_TRAFFICKER_ID"},
  "credentials": {"refresh_token": "YOUR_TEST_REFRESH_TOKEN"},
  "custom_targeting_keys": {
    "aee_segment": {"key_id": "11001", "example_values": ["sports", "news"]},
    "axei": {"key_id": "22002", "example_values": ["premium"]}
  }
}
```

Replace every example with the designated network's values. Each key needs its
numeric GAM `key_id` and at least one existing value **name**. A numeric-looking
value is still a name. Labels such as `aee_segment` help the operator read the
configuration; they are not GAM key IDs. Missing IDs or values fail the run rather
than dropping part of the requested targeting. `environment` is descriptive,
not an enforced network-safety check.

The script books custom keys alone and custom keys combined with US/California
geo targeting. It uses the same booking helper as the lifecycle script and prints
the order links and requested values for inspection. Creation success means that
GAM accepted the booking; inspect each line item's targeting in GAM to confirm
key/value fidelity and the combined predicate. Orders are archived during checked
cleanup; direct links remain useful for inspecting archived orders.

## Replaced legacy cases

- The removed `non_guaranteed_automation` automatic/confirmation/manual matrix has
  no production reader. No script restores that setting.
- `submit_for_approval` and `archive_order` are not supported `update_media_buy`
  actions. Archival is a separate cleanup operation; direct activation of a
  guaranteed order is not a substitute for core approval handling.
- Non-guaranteed order approval is graded by the maintained
  `local-gam-seller.feature` scenario **A non-guaranteed buy's GAM order is approved
  when the buy is created**. Its live `e2e_rest` case passed on clean base `e2143107`
  in Cassini run `f41cae3351de4457ab1bcb08c6115a91`.
- Geo-only inspection is replaced by `local-gam-geo-targeting.feature`: its18 live
  cases passed in that same run, covering regions, countries, DMA combinations
  and exclusions. Combining a state list with DMA targeting is explicitly refused;
  the old manual script's combined state/DMA success expectation was invalid.
- Device, OS and keyword refusal intent moves to the three automatic-booking
  examples in `local-gam-seller.feature`. They assert the actual wire error's code,
  capability and rejected value, and that GAM received no order or line item.
  They do not grade the separate manual-acceptance/planning path.

`tests/integration/test_gam_product_custom_targeting.py` checks custom-targeting
translation using PostgreSQL and a SOAP stand-in. The manual entrypoint compatibility
checks in `tests/integration/test_gam_manual_smoke.py` also replace only the external
GAM client. Neither is evidence of live custom-key fidelity or live lifecycle
operation success. Run the scripts manually only when that external validation is
intended; repairing them does not require invoking them against a live network.
