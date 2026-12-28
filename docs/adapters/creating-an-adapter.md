# Creating an ad server adapter

An adapter translates AdCP operations into one ad server's API. This guide
covers the base-class contract, registration, targeting translation, and the
rules every adapter must follow. For what an adapter is responsible for and
how the platform selects one per tenant, see
[Adapter pattern](../development/architecture.md#adapter-pattern) in the
architecture guide.

## An adapter is a module

Every adapter is a package under `src/adapters/` (`src/adapters/gam/`,
`src/adapters/mock/`), and the package is its interface. Its `__init__.py`
exposes the same three names in every package, typed by the `AdapterModule`
protocol in [`src/adapters/base.py`](../../src/adapters/base.py):

- `ID` — the adapter's identity, a module constant written once, before the
  package's imports: `ID: Final = "myplatform"`. `Final` gives it a literal
  type. It is the `adapter_type` a tenant's `adapter_config` record names the
  adapter by, the key of the registry, the key of a principal's ad server IDs
  and the tag of the audit logs. Code names it as `myplatform.ID`, never as a
  string.
- `Adapter` — the adapter class, a subclass of `AdServerAdapter`.
- `Settings` — the adapter's settings model, a subclass of
  `AdapterSettings`.

The class names are `Adapter` and `Settings` in every package; code refers to
them as `myplatform.Adapter` and `myplatform.Settings`. The `Adapter` class
declares its capabilities as class attributes:

- `capabilities` — an `AdapterCapabilities` instance describing what the
  adapter supports.
- `product_config_class` — the Pydantic schema for product settings,
  subclassing `BaseProductConfig`.
- `default_channels` — the advertising channels the adapter supports.
- `default_delivery_measurement` — the delivery measurement provider for
  products this adapter creates. AdCP requires `delivery_measurement` on
  every product.

The base constructor takes `(settings, identity)`: the module's typed
`Settings` and the `ResolvedIdentity` the adapter acts for, so every adapter
operation is tenant-scoped (`AdServerAdapter.__init__` in
`src/adapters/base.py`). `AdServerAdapter` is generic in the settings type. The
adapter reads the caller's registration (its `platform_mappings` entry under
the module's `ID`) when an operation needs it, never in the constructor, and
builds its own audit logger tagged with its `ID`. There is no `dry_run`
parameter: a preview is a unit of work that rolls back rather than an adapter
mode, as
[Rules that bind every adapter](#rules-that-bind-every-adapter) restates.
Validate required configuration in your `__init__` with
`self._require_config(...)`, which raises `AdCPConfigurationError` with the
missing field attached:

```python
# src/adapters/myplatform/__init__.py
from typing import Final

ID: Final = "myplatform"

from src.adapters.myplatform.adapter import Adapter  # noqa: E402
from src.adapters.myplatform.settings import Settings  # noqa: E402

# src/adapters/myplatform/adapter.py
from src.adapters.base import AdServerAdapter
from src.adapters.myplatform import ID
from src.adapters.myplatform.settings import Settings
from src.core.audit_logger import get_audit_logger

class Adapter(AdServerAdapter[Settings]):
    def __init__(self, settings: Settings, identity: ResolvedIdentity):
        super().__init__(settings, identity)
        self.audit_logger = get_audit_logger(ID, self.tenant_id)
        self.api_key = self._require_config(settings.api_key, field="api_key")
```

## Implement the abstract methods

`AdServerAdapter` declares six abstract methods. An adapter must implement all
of them:

- `create_media_buy(request, packages, start_time, end_time, package_pricing_info, *, creatives_by_package=None)`
  — creates orders or campaigns on the ad server from the selected packages.
  It takes an `AdapterCreateRequest` (the buy to place, never the buyer's
  request DTO) and returns an `AdapterCreateResult`. `creatives_by_package` is
  the value `validate_media_buy_request` was handed: each package's creatives as
  core read them (`CreativesByPackage`).
- `add_creative_assets(media_buy_id, assets, today)` — uploads creative
  assets to an existing media buy, returning `list[AssetStatus]`. Each asset
  carries the creative core read for it under `creative` (`CreativeToTraffic`,
  `src/core/traffic_carrier.py`); an adapter derives what it serves from that
  carrier.
- `associate_creatives(line_item_ids, platform_creative_ids)` — associates
  already-uploaded creatives with line items, used when the buyer supplies
  `creative_ids` in a create request.
- `check_media_buy_status(media_buy_id, today)` — reports the platform
  status of a media buy.
- `get_media_buy_delivery(media_buy_id, date_range, today)` — reports
  delivery data for a reporting period.
- `update_media_buy(media_buy_id, action, package_id, budget, today)` —
  applies an update action to a media buy and returns an
  `AdapterUpdateResult`.

`src/adapters/base.py` declares both carriers with `extra="forbid"`. An adapter
**raises** failures as `AdCPSalesAgentError` subclasses and never returns them.
[Building a tool § Adapters take and return a carrier, not a wire model](../development/building-tools.md#adapters-take-and-return-a-carrier-not-a-wire-model)
explains the reasoning behind the typed seam.

## Override the defaults that don't fit your platform

The base class ships conservative defaults. Override the ones that
under-report your platform:

- `get_supported_pricing_models()` — returns `{"cpm"}` by default; return
  every pricing model the platform supports.
- `get_targeting_capabilities()` — returns country-level geo only by
  default; see [Translate targeting](#translate-targeting).
- `validate_media_buy_request(...)` — pre-validates a request before any
  platform call (including dry runs). The default checks pricing-model
  compatibility; add platform-specific constraint checks here so violations
  appear early.
- `get_packages_snapshot(...)` — near-real-time delivery snapshots. The
  default raises `NotImplementedError`; override only when the platform can
  serve snapshots.
- `get_available_inventory()` — inventory discovery for AI-driven product
  configuration; returns empty inventory by default.
- `creative_formats(tenant_id)` — a classmethod returning the `Format`
  declarations this adapter serves itself, for adapters that also act as
  creative agents; empty by default. Every format it answers MUST carry
  `canonical.kind`. An adapter-served format's `agent_url` is a pseudo-URL with
  no host to fetch a declaration from, and its id is outside
  `registries/v1-canonical-mapping.json`, so the adapter's own declaration is
  the only route by which a creative naming the format can be given a
  `format_kind` — without one, `sync_creatives` refuses every such creative. A
  format whose canonical kind the adapter cannot name must not be served.

## Register the adapter

Add the module to the tuple `ADAPTERS` is built from in
[`src/adapters/__init__.py`](../../src/adapters/__init__.py). The registry
key is the module's `ID`, the adapter type stored in the tenant's
`adapter_config` record, in that one spelling. The
adapter factory ([`src/core/adapter_factory.py`](../../src/core/adapter_factory.py))
reads the record's settings with the module's `Settings` (`settings_of`) and
builds `module.Adapter(settings, identity)`.

An admin page or API that posts a setting under another name than its field's
reads that name from your `Settings`: `POSTED_NAMES` maps each posted name to
its field, `POSTED_AS_NAMED` lists the settings an operator page posts under
their own names (a page drops any setting in neither),
`POSTED_OAUTH_TOKEN` names an OAuth token posted blank to remove it,
`POSTED_NETWORK_ID` names the network id an answer carries, and
`RECONFIGURED_BY_CLEARING` lists the fields the settings page clears to set the
connection up again. The host builds its lists from the registry, so your
posted names live in your module alone; the ast-grep rule
`no-adapter-posted-name-in-host` refuses them anywhere else in `src/`.

## Translate targeting

Targeting dimensions have a two-tier access model: buyer-settable **overlay**
dimensions and internal **managed-only** dimensions.
`src/services/targeting_capabilities.py` defines them, and
[Targeting](../development/architecture.md#targeting) in the architecture guide
summarizes them.

An adapter participates in two ways:

1. **Declare support.** Return a `TargetingCapabilities` instance from
   `get_targeting_capabilities()` naming the dimensions the platform can
   express. The platform uses the declaration to validate requests before
   they reach the adapter.
2. **Translate accepted dimensions.** Inside `create_media_buy` and
   `update_media_buy`, convert the accepted overlay into the platform's own
   targeting structures. The GAM implementation in
   [`src/adapters/gam/managers/targeting.py`](../../src/adapters/gam/managers/targeting.py)
   is the most complete example, including custom-targeting key and value
   resolution.

## Optional: Validate product configuration

`validate_product_config(config)` validates adapter-specific product
configuration and returns `(is_valid, error_message)`. An adapter's admin
configuration page is a route in an admin blueprint, like the mock adapter's
in `src/admin/blueprints/adapters.py`.

## Rules that bind every adapter

- **Outbound HTTP goes through the egress gateway.** Adapters never import
  `httpx` or `requests`; vendor calls go through `VendorHttpClient`
  ([`src/adapters/vendor_http.py`](../../src/adapters/vendor_http.py)),
  which wraps the gateway and proves at construction time that the adapter
  can reach its vendor. See
  [Outbound egress](../security/outbound-egress.md).
- **A preview belongs to the unit of work, not to the adapter.** An adapter
  carries no `dry_run` flag and needs no second code path: a preview is a unit
  of work constructed with `dry_run=True`, which rolls its transaction back and
  defers or suppresses the outbound effects registered inside it
  (`src/core/database/repositories/effects.py`). Write one path, the live one.
- **No database access.** Adapters call external APIs and translate
  protocols; persistence belongs to repositories. The
  [layer table](../development/engineering-standards.md#put-logic-in-its-layer)
  in the engineering standards states what each layer may and may not do.
- **Audit through the provided logger.** The base constructor initializes
  `self.audit_logger` scoped to the adapter and tenant; log operations
  through it rather than constructing your own.
- **Document the security boundary.** Each adapter carries a security note
  alongside its code;
  [`src/adapters/SECURITY_OVERVIEW.md`](../../src/adapters/SECURITY_OVERVIEW.md)
  describes the shared model.

## Related documentation

- [Adapter pattern](../development/architecture.md#adapter-pattern) — responsibilities and the registry
- [Adapter overview](README.md) — the shipped adapters and how to choose one
- [Engineering standards](../development/engineering-standards.md) — the standards every change is held to
