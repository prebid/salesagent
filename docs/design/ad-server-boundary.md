# The ad-server boundary

Core sells products; adapters place them on ad servers. This page describes the boundary
between the two: what core hands an adapter, how core gets one, what core stores about a
booking, and what each side may know about the other. RFC #2529 is the design; this page is how
this codebase builds it, and the order the work lands in. Read it before you change how a buy,
an update, a creative push or delivery reaches an ad server, or add an admin page that acts on
one.

**Status.** The agreed design. RFC #2529 and the issues that carry it (#2523, #2483, #2890,
#2891, #2892) follow it.

## Contents

- [What a buyer sees](#what-a-buyer-sees)
- [The domain model](#the-domain-model)
- [Getting an adapter](#getting-an-adapter)
- [Work that has no product](#work-that-has-no-product)
- [What a booking stores](#what-a-booking-stores)
- [Products under a live buy](#products-under-a-live-buy)
- [Typed product configuration](#typed-product-configuration)
- [The advertiser](#the-advertiser)
- [Work outside a request](#work-outside-a-request)
- [One source for the ad server](#one-source-for-the-ad-server)
- [Adapters and their settings](#adapters-and-their-settings)
- [Later: connections](#later-connections)
- [Boundaries](#boundaries)
- [Invariants and their enforcement](#invariants-and-their-enforcement)
- [Testing](#testing)
- [The order of the work](#the-order-of-the-work)
- [Owner decisions](#owner-decisions)

## What a buyer sees

Nothing changes. A buyer discovers products, buys them, updates the buy, assigns creatives and
reads delivery. Which ad server serves a product, and how the seller reaches it, is internal to
the seller. Every step on this page keeps the buyer's requests and responses as they are.

## The domain model

- **A product** is what a buyer buys. It sits on one ad server, and its configuration says how
  that ad server delivers it: inventory, targeting, line-item type.
- **A media buy** joins a buyer and an advertiser to products, through packages. A buy has no
  ad server of its own; each package reaches one through its product.
- **An adapter** speaks to one ad server account. Core reaches an adapter only through a
  product, and only through the contract RFC #2529 §3 defines: `plan` and `execute` for
  booking, `plan_update` and `execute_update` for changes, `plan_creatives` and
  `execute_creatives` for creatives, `report` and `snapshot` for delivery.
- **A placement** is what one adapter booked for one buy: the ad server's order and, per package,
  its line items. A buy holds one placement for each adapter its packages reach.
- **Delivery** is read per placement: the adapter reports rows keyed by the ad server's own ids,
  and core joins them to packages.

## Getting an adapter

One call builds every adapter that acts for a buyer:

```python
adapter = get_adapter(identity, product)
```

The interface is per product. Until connections land, the implementation resolves the
product's tenant to the tenant's one configured ad server; connections later change the body of
this function and nothing that calls it.

Each adapter carries a **connection key**, an opaque value naming the ad server account it talks
to. Today the key is the tenant; with connections it becomes the `connection_id`. Core groups a
buy's packages by the key of their products' adapters, so packages on one account share one
adapter and one placement. Because the key is in the contract now, a second connection per
tenant later adds keys, not a contract change.

Work on a buy goes through one entry, `BuyAdapters`, opened on the request's unit of work. For
a buy being created, it answers from the products the request names. For stored buys, it loads
each buy's products, calls `get_adapter` for each with the identity of the caller who created
the buy (see [Work outside a request](#work-outside-a-request)), and groups the buys by
connection key. A buy sits on one ad-server account, the tenant's, until #2483 books one buy
across keys (plan on each, then execute); a buy across keys is booked, never refused.

A request that names a sandbox account gets the simulating adapter, decided inside `get_adapter`
before anything live is read. An adapter the seller can't build, such as Broadstreet or a live Triton
configuration, is refused with `CONFIGURATION_ERROR` wherever an adapter is
built; its class-level facts (formats, default channels, capabilities) still answer. Until
#2895, a snapshot read over several buys refuses the whole read when one of them sits on such an
ad server. An unknown ad server is refused everywhere. Nothing falls back to the mock adapter.

Core calls only the contract. It never checks `hasattr(adapter, ...)`, never reaches an
adapter's managers (`creatives_manager`, `orders_manager`), and never compares an ad-server name.

## Work that has no product

Some work reaches an ad server without a product, so "adapter per product" doesn't answer it:

- **Seller-wide answers:** `get_adcp_capabilities`, `list_creative_formats`, the creative library
  before a creative is assigned, tenant status and the setup checklist.
- **Operator work:** inventory and orders sync, Test Connection, the operator's reporting pages, and the
  scheduled sync jobs behind them.

These reach the ad server through the same factory by connection key, not by product: a
seller-wide answer asks every adapter class the seller uses, and operator work names the account
it acts on. Today the key is the tenant. The services that build a GAM client themselves from
the configuration columns (inventory, orders, background sync and reporting) move behind this
access, so one factory builds every client.

## What a booking stores

`execute` returns a `Placement`, and core stores it. Until the placement tables exist (#2891),
the repository stores the placement as one typed value in the existing `package_config`
columns, and it is the only code that writes or reads it. No schema changes.

Buys booked before the refactor hold their ids in today's `package_config` keys. The repository
reads those keys into a `Placement`, so live and pending buys keep updating, approving and
reporting after the refactor. The compatibility reader has its own test over rows in the old
format, and it goes away when #2891 moves the placements into tables.

## Products under a live buy

**A product is never deleted.** An operator archives it (`products.archived_at`, which exists
today) at any time. The catalog stops offering it, and every buy that booked it keeps running
and reporting through it. `ProductRepository` has `archive` and no delete. Without this, a
completed buy whose product was deleted could no longer reach its adapter.

Until #2483 lands that rule, the admin console deletes the product's row, and a stored buy whose
products were all deleted reaches no adapter: an update refuses it, a delivery read reports it
with zero metrics and the advisory, a snapshot read answers `SNAPSHOT_UNSUPPORTED` for its
packages, and a creative hold skips it and holds the creative on the creative's other buys. A
creative push to it is refused and the operations page shows it without delivery metrics, as
[Work outside a request](#work-outside-a-request) describes. The delivery read follows `get_media_buy_delivery.mdx:19` at v3.2.7:

> If delivery data for a buy is genuinely unavailable (e.g., the ad server has not yet reported
> a flight), the seller returns the buy in `media_buy_deliveries` with zero or partial metrics;
> the seller does not omit it and does not return `MEDIA_BUY_NOT_FOUND` for an account-owned
> buy.

The quote keeps the spec's words; its link on `MEDIA_BUY_NOT_FOUND` points into the spec's own
site and is left out here.

Until #2483, such a buy keeps the `valid_actions` its status derives, which list update actions
that update refuses for it. That is a known departure from `get_media_buys.mdx:17` at v3.2.7:

> Any media buy returned by `get_media_buys` MUST be reachable by every task in its
> `valid_actions`. Sales agents MUST NOT mark a buy read-only, hide it, or refuse updates on the
> basis that it was not originally created via AdCP. When an action is unavailable for business
> reasons (contractual obligations, platform constraints, policy), the seller MUST omit only that
> action from `valid_actions` — never the whole set, and never merely because the buy was
> created outside AdCP. A seller that returns non-AdCP buys with a systematically empty
> `valid_actions` is non-conformant; that pattern is indistinguishable from hiding the buy.

#2483 closes it: an archived product keeps reaching its adapter, so the update the buy's
`valid_actions` list is reachable again.

**An edit to a product reaches buys that already booked it.** An operator can change a product's
inventory mapping while a buy waits for approval or runs, and approval, updates and creative
pushes then read the new mapping. That is true on main. RFC #2529 §3 "Product publication and
booking" fixes it with product versions, which need tables, and they come later. Until then,
one function supplies a package's product configuration to the carriers, so versions replace
that function and nothing else.

## Typed product configuration

The contract hands `plan` a typed `ProductConfigT` for each package. `products.implementation_config`
is untyped JSON today. Typing it validates and converts every product row: a data migration,
and the one database change the contract needs. It lands per adapter, as each adapter moves
behind the contract, so a migration converts one adapter's products at a time. Until an adapter
moves, its products keep their untyped configuration.

## The advertiser

The carrier names the advertiser the buy is placed for, resolved by core: `BuyToPlace.advertiser_id`.
Today core reads it from the principal's platform mapping
(`platform_mappings["google_ad_manager"]["advertiser_id"]`). Several advertisers per principal
(#2555), or an advertiser per connection, change that resolution and not the contract.

## Work outside a request

`get_adapter` takes the identity the adapter acts for. A request handler has the caller's.
Work on a booked buy that runs outside a request acts as the caller who created the buy: the buy
stores that caller (tenant and principal) together with the reporting webhook the buyer
registered on `create_media_buy`. The daily delivery report, the admin's approval and the
operations page all build the identity from the buy, `identity_of(buy)`. The delivery scheduler
already works this way: it reads delivery for each buy and sends it to the webhook of the buy's
principal.

The creative push and the operations page's delivery metrics act as the buy's owner on the buy's
own account, so they refuse a buy whose owner does not resolve, and a buy whose products were
deleted ([Products under a live buy](#products-under-a-live-buy)). An owner does not resolve when
the buy's account is in a status that blocks operations (suspended, closed, payment required:
the statuses a request on that account is refused for) or the buy's principal is gone. On main
they acted as the buy's principal with no account and built the tenant's adapter, so they pushed
to, and read from, the ad server of a buy whose account was suspended or whose products were
deleted; a principal that was gone was refused there too. Now `sync_creatives` reports the
refused push to the buyer: the package goes to `assignment_errors`, and a creative the request
only referenced fails with the refusal's code when it has one. The ad server is asked nothing.
The operations page shows the buy without its delivery metrics and logs the refusal.

Two parts of this are interim:

- The account statuses come from the request-time check, which refuses every operation on such an
  account. The spec is narrower (`docs/accounts/overview.mdx`, v3.2.7): `suspended` "allows
  read-only access to existing data" and `payment_required` "allows managing existing buys". When
  that check refuses by operation (#2905), the push and the operations page follow it.
- A refused push still writes the assignment row before the push and keeps it, as main does for
  every push failure, so `list_creatives` reads it back. The refusal moves ahead of the write when
  the run re-checks the buy's account per task (#2903, #2904).

Operator work (inventory and orders sync, Test Connection, the operator's reporting pages) acts
for no buyer. It reaches the ad server by connection key, as
[Work that has no product](#work-that-has-no-product) describes, and never through
`get_adapter`.

The plan is to take adapter calls off the request path entirely: a buyer request records the
work, a queue worker calls the adapter, and the result reaches the buyer through the webhook.
A worker has no request, so it acts as the caller saved with the work, as the delivery report
does now. Nothing on this page changes for that.

## One source for the ad server

On main, the ad server a tenant uses is stored twice, and the copies disagree: `get_products`
defaults read `tenants.ad_server`, while capabilities and the adapter read the `adapter_config`
row. The factory reads one source, the `adapter_config` row, for every answer. Nothing else
reads `tenants.ad_server`, and the connection work drops it.

## Adapters and their settings

The factory (#2523) gives every adapter the shape the connections need later, with no schema
change:

- **`AdServer`** is a `StrEnum` naming each ad server: `AdServer.GAM`, `AdServer.KEVEL`,
  `AdServer.TRITON`, `AdServer.MOCK` and `AdServer.BROADSTREET`. It keys the registry. Code names
  an ad server only as a member, never as a string, and there are no aliases: a data migration
  rewrites the stored legacy spellings (`gam`, `triton_digital`) to the members' values.
- **Each adapter owns its settings schema:** a frozen pydantic settings class, discriminated by
  `ad_server`. The union of settings classes is the registry.
- **Dependency injection:** every adapter builds itself through `from_settings(settings,
  identity)`, which is also where it decides that its settings are ready to serve. GAM refuses
  settings with no network or no credentials with `CONFIGURATION_ERROR`.
- Until the connections land, one reader per adapter builds its settings from today's
  `adapter_config` columns. The factory calls it; nothing else does.

## Later: connections

Connections come after step 3 and change only what sits behind `get_adapter` and the
connection key:

- **A connection** is one configured account on one ad server. A seller can hold several on the
  same ad server, and each product names one (`products.connection_id`, a foreign key on
  `(tenant_id, connection_id)`). The connection key becomes the `connection_id`.
- **Settings are stored as one document per connection.** A column type validates the stored
  document on load and serializes the model on save, so no adapter writes conversion code and
  core never reads a key. `ad_server` is a column generated from the settings. The per-adapter
  readers over the old columns are deleted.
- **Secrets** have one type, `Secret`. It holds ciphertext and decrypts only when the adapter
  calls `reveal()`.
- **Operator routes** name the connection, `/connections/<connection_id>/`. An id the tenant lacks
  is 404, and a view for one ad server asks for its settings class (409 for another ad server).
  Admin forms are rendered from the settings class, and writes take a settings model.
- **The migration** folds the per-adapter columns into the settings document, keeps existing
  ciphertext and encrypts the plain-text keys, and drops `tenants.ad_server`.

## Boundaries

| Module | May | May not |
|---|---|---|
| Core (tools, services) | Call `get_adapter` and the contract; group packages by connection key | Reach an adapter's internals, compare an ad-server name, construct an adapter, read a vendor id outside the placement |
| The factory (`get_adapter` and the access by connection key) | Construct every adapter and client | Be bypassed: a ruff ban keeps adapter constructors here |
| Repositories | Store and read placements and product configuration | Decide which adapter serves a request |
| Admin views | Act on the account their route names | Branch on the ad server: per-ad-server pages belong to that ad server's own views |
| `src/adapters/` | Implement the contract, declare its configuration types, decide readiness | Read a row: the database layer is banned under the adapters |

## Invariants and their enforcement

Each invariant is enforced by a type, a single owner or a ban, in the step that makes it true.

| Invariant | Enforcement | Step |
|---|---|---|
| One factory builds every adapter and client, with no mock fallback | Single owner; ban on constructors elsewhere | #2523 |
| Core reaches an adapter only through a product or a connection key | Type: `get_adapter(identity, product)` and the keyed access are the only entry points | #2523 |
| No ad-server comparison or adapter `isinstance` outside the adapters | Guard with an empty allowlist | #2523 |
| The ad server has one source | Single owner: the factory reads the `adapter_config` row | #2523 |
| Core calls only the contract | Guard: no `hasattr` on an adapter and no manager reference outside the adapters | Step 3 |
| A booking's ad-server ids live only in its placement | Single owner: the repository writes and reads the placement | Step 3 |
| A booked package always reaches its adapter | Single owner: `ProductRepository` archives and has no delete | Step 3 |
| A product's configuration has one typed owner | Type: the adapter's `ProductConfigT` | Step 4, per adapter |
| Code names an ad server only as an `AdServer` member | Type: `AdServer` keys the registry; the guard bans name comparisons | #2523 |
| A stored ad server is one the seller knows | Type: a column generated from the settings, with a `CHECK` | Connections |
| An adapter's settings have one declaration | Type: its settings class, built through `from_settings` | #2523 |
| Settings are serialized one way | Single owner: the column type | Connections |

## Testing

- Every acceptance line of an issue maps to a scenario example on every transport, and the PR
  body lists the mapping, so a missing example shows up in review.
- A buy booked in the old `package_config` format keeps approving, updating and reporting after
  the refactor.
- A buy whose product was archived keeps updating and reporting delivery, and `get_products` no
  longer lists the product.
- An unknown ad server is refused with `CONFIGURATION_ERROR` by `get_products`,
  `create_media_buy`, `update_media_buy` and `get_media_buy_delivery`. An adapter the seller
  can't build is refused by the three buy tools, and `get_products` keeps listing its products.
- The GAM adapter is graded against a GAM test network, as RFC #2529 §5 "Testing against the ad
  server" requires. CI needs network credentials for that (#2583); until then a contributor runs
  those scenarios with their own.
- An isolation test names a real record of another tenant. An id no tenant has proves only that
  a lookup misses.

## The order of the work

The steps carry the numbers RFC #2529 §6 gives them; its steps 1 and 2 are done. Each lands as a
series of pull requests, one at a time, each green on its BDD scenarios before the next starts.
They can't run in parallel: nearly all of them change `media_buy_create.py`. The GAM routes are
graded by the GAM scenarios that run against the test network, so nothing has to land first.

**Starting point.** Draft PR #2893 reached the connections early: it added the
`ad_server_connections` table and `products.connection_id`, and rebuilt the admin's ad-server
routes on them. The factory starts again from main without that schema. It carries over what
#2893 got right: one constructor, no mock fallback, the removal of every `tenants.ad_server` read
(73 uses in 21 files on main), and the `CONFIGURATION_ERROR` scenarios. #2893's branch stays as
the reference to port from.

- **The factory (#2523),** before step 3. No schema change; one data migration rewrites legacy
  ad-server spellings.
  1. `get_adapter(identity, product)` and the access by connection key, both resolving per tenant
     from the `adapter_config` record, the one source for the ad server. No mock fallback. Every
     adapter acquisition on main goes through it, and nothing reads `tenants.ad_server`.
  2. `AdServer` and the registry keyed by it; each adapter builds itself through
     `from_settings`, from settings its reader builds out of today's columns.
  3. The services that build a GAM client themselves (inventory, orders, background sync,
     reporting) move behind the access by connection key.
  4. The admin's branches on the ad server move into that ad server's own views, and the guard
     against ad-server comparisons lands with an empty allowlist.
- **Step 3: buys and delivery through the contract (#2483).** No schema change; the buyer sees no
  change in any of these.
  1. The `Placement` type, stored by the repository in `package_config` with the compatibility
     reader. Products are archived, never deleted.
  2. Create and approval share one service over `plan` and `execute`.
  3. Update goes through `plan_update` and `execute_update`, which compensates.
  4. Creatives go through `plan_creatives` and `execute_creatives`.
  5. Delivery goes through `report` and `snapshot`, and the guard against `hasattr` and manager
     references lands.
- **Step 4: GAM moves behind the contract,** with its typed product configuration and the
  migration that converts its products. This series does GAM only. Every other adapter (mock,
  Kevel, Triton, Broadstreet) keeps what it does today, behind the bridge, and gets no work in it:
  no new code and no new tests beyond what the factory needs. Their moves come later.
- **Connections (#2890, #2891, #2892),** after step 3 and independent of step 4, as
  [Later: connections](#later-connections) describes.
- **Product versions** (RFC #2529 §3), after GAM's move, on its typed product configuration.

## Owner decisions

The owner decided these on 2026-12-13, for the factory (#2523). Every change in the series
follows them.

1. "convert ALL buy-level call sites now: core loads the buy's products, calls
   get_adapter(identity, product) for each, and groups by connection key"
2. "the only entry point for work with no product is seller_accounts(tenant_id) ->
   list[AdServerAccount], each account carrying its connection key, its adapter class and
   adapter(identity); no other helpers (konst rejected seller_adapter_classes,
   operator_connection, seller_uses_gam, adapters_of_buys, catalog_adapter)"
3. "no schema change"
4. "buyers see no change"

Amendments to the design approved on 2026-12-13, each approved by the owner:

- `BuyAdapters` is the one entry for work on a buy (rework, 2026-12-14), in
  [Getting an adapter](#getting-an-adapter).
- A stored buy whose products were deleted reaches no adapter until #2483 (ruling,
  2026-12-14), in [Products under a live buy](#products-under-a-live-buy).
- A snapshot read refuses the whole read for an ad server the seller can't build until #2895,
  in [Getting an adapter](#getting-an-adapter).
- A delivery read reports a stored buy that reaches no adapter with zero metrics and the
  advisory, and a snapshot read answers `SNAPSHOT_UNSUPPORTED` for its packages (2026-12-15), in
  [Products under a live buy](#products-under-a-live-buy).
- Until #2483, a stored buy that reaches no adapter keeps its status-derived `valid_actions`, a
  known departure from `get_media_buys.mdx:17` (2026-12-15), in
  [Products under a live buy](#products-under-a-live-buy).
- The creative push and the operations page's delivery metrics refuse a buy whose owner does not
  resolve on the buy's account, or whose products were deleted, where main pushed and read
  (2026-12-16), in [Work outside a request](#work-outside-a-request).

A change to this page is an owner-approved amendment, in its own commit, listed in the pull
request's description. When code and this page disagree, the code is wrong.
