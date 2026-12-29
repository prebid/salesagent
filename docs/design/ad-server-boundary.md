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
- [An adapter is a module](#an-adapter-is-a-module)
- [Adapters and their settings](#adapters-and-their-settings)
- [Generic, one concern at a time](#generic-one-concern-at-a-time)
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
- **An adapter** speaks to one ad server connection. Core reaches an adapter only through a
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

Each adapter carries a **connection key**, an opaque value naming the ad server connection it talks
to. Today the key is the tenant; with connections it becomes the `connection_id`. Core groups a
buy's packages by the key of their products' adapters, so packages on one connection share one
adapter and one placement. Because the key is in the contract now, a second connection per
tenant later adds keys, not a contract change.

Work on a buy goes through one entry, `BuyAdapters`, opened on the request's unit of work. For
a buy being created, it answers from the products the request names. For stored buys, it loads
each buy's products, calls `get_adapter` for each with the identity its caller passes, and groups
the buys by the adapter they got. A request that names an account reaches only that account's buys,
and a sandbox account makes the whole request sandbox (`sandbox.mdx` :11, v3.2.7). A
`get_media_buys` or `get_media_buy_delivery` read that names no account returns the buys of every
account the caller can use (`get_media_buys.mdx` :28, `get_media_buy_delivery.mdx` :41), sandbox and
live together. The spec leaves that combination open; by owner decision (2026-12-24) the read
returns all of them, and each buy's own account decides: its sandbox buys reach the simulator and
the rest their adapters.
A request passes its own identity; work with no request passes the
identity of the buy's owner, resolved where that work starts (see
[Work outside a request](#work-outside-a-request)). A buy sits on one ad-server connection, the tenant's, until #2483 books one buy
across keys (plan on each, then execute); a buy across keys is booked, never refused.

A request that names a sandbox account gets the simulating adapter, decided inside the factory
before anything live is read. The seller's adapters are GAM and the mock. Kevel, Triton,
Broadstreet and Xandr are temporarily removed while the adapter layer is refactored; none had a
confirmed deployment, and each returns as its own pull request when the refactoring is finished. A record that names
any other value is refused with `CONFIGURATION_ERROR` wherever an adapter is built. Nothing falls
back to the mock adapter.

Core calls only the contract. It never checks `hasattr(adapter, ...)`, never reaches an
adapter's managers (`creatives_manager`, `orders_manager`), and never compares an ad-server name.

## Work that has no product

Some work reaches an ad server without a product, so "adapter per product" doesn't answer it:

- **Seller-wide answers:** `get_adcp_capabilities`, `list_creative_formats`, the creative library
  before a creative is assigned, tenant status and the setup checklist.
- **Operator work:** inventory and orders sync, Test Connection, the operator's reporting pages, and the
  scheduled sync jobs behind them.

`seller_connections(tenant_id)` returns all of the tenant's ad-server connections, or raises
`TenantNotConfiguredError`. A seller-wide answer is a union over them, and
operator work runs on each configured one (`configured_connections(tenant_id)`). There is no third
answer, and no caller catches the error to substitute an answer of its own: with no adapter there
is nothing to take defaults, formats, capabilities or readiness from. A seller with no ad-server
record, a record naming an id the registry doesn't hold, or stored settings that don't validate is
answered with `CONFIGURATION_ERROR` on every tool and refused on every operator page.
Operator work builds the ad server's client from the adapter's typed settings
([Adapters and their settings](#adapters-and-their-settings)), never from the record's columns.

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
packages, and a creative push to it is refused, as is the hold of a changed creative under review
through it. The operations page shows the buy with the delivery read's answer, zero metrics and
the advisory, as the daily delivery report does.
The delivery read follows `get_media_buy_delivery.mdx:19` at v3.2.7:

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

A principal needs a registration with every adapter whose products it buys. For GAM the
registration is the advertiser (company) id. For the mock it is an optional advertiser id and the
human-in-the-loop settings.

The adapter reads its registration itself, from the identity it was built with, when an operation
needs it: GAM reads the advertiser id when it creates an order. Reads that need no registration
keep working for a principal that has none, and a principal without one is refused when it buys.
The factory does not look the registration up, and the constructor does not read it.

Today the registration is the principal's `platform_mappings` entry under the adapter's `ID`
(`platform_mappings["google_ad_manager"]["advertiser_id"]`), and GAM refuses a missing advertiser
when it creates the order. The principal-mapping step makes it a typed `Registration` declared by
the adapter's module, read only by the adapter. Several advertisers per principal (#2555), or an
advertiser per connection, change that resolution and not the contract.

## Work outside a request

`get_adapter` takes the identity the adapter acts for. The identity is resolved once, where the
work starts, and passed from there; nothing below that point resolves another.

**A request** has its own identity, and reaches only the buys on the account it names.
`docs/building/by-layer/L1/security.mdx` (v3.2.7) :280: "Every piece of state — media buys,
creatives, idempotency cache entries, session IDs, governance tokens — is scoped to the account
that owns it", and "Isolation requires both checks", the principal's and the account's. A buy on
another account is answered as one that doesn't exist: `sync_creatives` answers
`PACKAGE_NOT_FOUND` before anything is written, `update_media_buy` answers `MEDIA_BUY_NOT_FOUND`,
and `get_media_buy_delivery` reports it as not found when the request names an account. The push
that follows a sync runs as the sync's caller.

**Work on a stored buy with no request** (the admin's approval, the push after the seller approves
a creative, the operations page's delivery metrics, the daily delivery report) acts as the buy's
owner on the buy's account. The work names the buy by its id. `identity_of(tenant_id,
media_buy_id)` reads the buy's owner in a unit of work of its own and resolves the owner once,
after that unit has closed. The operations page reads delivery through the daily report's read,
`delivery_for_media_buy`, so the page and the report show the same figures for every buy. The owner
doesn't resolve when the buy's principal is gone, or when its account is in a status that blocks
operations (suspended, closed, payment required). The push and the operations page then refuse the
buy, and the ad server is asked nothing. The order-approval poller runs as the buyer the order was
booked for.

**The hold of a changed creative under review** acts for the sync's caller on the account the
request names: the creative's buys on that account, through their products' adapters. A request on
a sandbox account reaches the simulator, so it makes no live call (`sandbox.mdx` :232).

Two parts of this are interim:

- The account statuses come from the request-time check, which refuses every operation on such an
  account. The spec is narrower (`docs/accounts/overview.mdx`, v3.2.7): `suspended` "allows
  read-only access to existing data" and `payment_required` "allows managing existing buys". When
  that check refuses by operation (#2905), the push and the operations page follow it.
- A push that fails, for example because the buy's product was deleted, still writes the
  assignment row first and keeps it, as main does, so `list_creatives` reads it back. The refusal
  moves ahead of the write when the run re-checks the buy per task (#2903, #2904).

**Work with no buyer** that builds an adapter (the sync API's inventory sync, Test Connection, the
advertiser list, the format metrics job) acts for the seller: each connection's `seller_adapter()`
builds it with the seller's identity, `seller_identity(tenant_id)`. It reaches the ad server through
the seller's connections, as
[Work that has no product](#work-that-has-no-product) describes, and never through `get_adapter`.
Work that has a buyer never uses the seller's identity.

The plan is to take adapter calls off the request path entirely: a buyer request records the
work, a queue worker calls the adapter, and the result reaches the buyer through the webhook.
A worker has no request, so it acts as the caller saved with the work, as the delivery report
does now. Nothing on this page changes for that.

## One source for the ad server

On main, the ad server a tenant uses is stored twice, and the copies disagree: `get_products`
defaults read `tenants.ad_server`, while capabilities and the adapter read the `adapter_config`
row. The factory reads one source, the `adapter_config` row, for every answer. Nothing else
reads `tenants.ad_server`, and the connection work drops it.

## An adapter is a module

Each adapter is a package under `src/adapters/`, and the package is its interface. Every package
exposes the same names:

```
src/adapters/
  base.py          AdServerAdapter[SettingsT], AdapterSettings, the AdapterModule protocol
  __init__.py      the registry: {m.ID: m for m in (gam, mock)}
  gam/
    __init__.py    ID, Adapter, Settings
    adapter.py     class Adapter(AdServerAdapter[Settings])
    settings.py    class Settings(AdapterSettings)
    ...            the adapter's internals
  mock/
    __init__.py    ID, Adapter, Settings
    ...
```

- **`ID`** is the adapter's identity, a module constant written once:
  `ID: Final = "google_ad_manager"`. `Final` gives it a literal type. It is the value an
  `adapter_config` record stores, the registry key and the `platform_mappings` key. Code names an
  adapter as `gam.ID`, never as a string. No other module lists the ids or a union of them.
- **`Adapter`** and **`Settings`** carry the same names in every package. Code refers to them as
  `gam.Adapter` and `gam.Settings`.
- **`AdapterModule`** is a `typing.Protocol` naming what a module exposes. The registry is typed
  by it, so mypy checks every adapter module against the interface. A new adapter is a new
  package that satisfies the protocol.
- The interface grows by concern
  ([Generic, one concern at a time](#generic-one-concern-at-a-time)): `Registration`, the
  product configuration, the admin views, the setup tasks and the jobs join it as their steps
  land.

## Adapters and their settings

- **Each adapter declares its settings** as its module's `Settings`, a pydantic model. The base,
  `AdapterSettings`, holds what every adapter has: manual approval and the operations it
  covers. GAM's settings hold its network, its credentials (one field with two variants, OAuth
  or service account, so a record cannot hold both), its currencies, its naming templates, its
  AXE keys and its custom-targeting cache. The mock's settings hold its test behavior, a typed
  model, and the currencies it accepts.
- **The record stores a string and a document.** An `adapter_config` record holds the tenant,
  the adapter's `ID` as a plain string and the settings document. The data layer does not know
  which adapter a record names and does not validate it: no check constraint, no validator, no
  parse step. The factory's registry lookup is the one place that decides whether a stored id
  names an adapter; anything else is refused with `CONFIGURATION_ERROR`.
- **One read of the settings.** The factory reads a record's settings with the module's
  `Settings` and refuses a record that names another adapter. GAM-only code (sign-in, inventory
  sync, reporting) reads GAM's settings through the same function. Nothing reads the document
  any other way, and no adapter reads a row.
- **Secrets** have one type, `Secret`. It holds ciphertext and decrypts only when the adapter
  calls `reveal()`. A key that cannot decrypt fails for that tenant alone. Checking that a
  secret is present needs no decryption.
- **The constructor takes the settings and the identity:** `Adapter(settings, identity)`, for
  every adapter. An adapter serves one identity for one call, and the factory never reuses an
  instance across identities. Everything else an adapter needs is in one of the two.
- **No dicts cross the boundary.** The constructor takes the typed settings, and a GAM client is
  built from `gam.Settings`. No adapter receives a configuration dict.
- **Readiness is the adapter's answer.** Whether a tenant's ad server is connected, and which
  currencies it accepts, are questions the adapter answers from its settings. Core asks; it
  does not read a column or branch on the adapter.
- **The schema.** One migration folds every per-adapter column of `adapter_config` into the
  settings document and drops the columns. It copies ciphertext as it is. It keeps the values of
  the removed adapters in the document, so they are there when those adapters return, and
  encrypts their plain-text API keys on the way. From a mock record it keeps `test_behavior`
  alone: the mock's settings don't declare `dry_run`, and a value the model doesn't declare would
  make the record unreadable. Its downgrade restores the columns.

## Generic, one concern at a time

The goal is that any adapter can be connected: core never asks "is it GAM?", it asks the tenant's
adapter. Code outside `src/adapters/` that knows the adapter falls into these concerns, and each
becomes generic in one step:

1. **Acquisition**: the factory is the only way to get an adapter (#2523).
2. **Configuration**: the module's `Settings` ([Adapters and their settings](#adapters-and-their-settings)) (#2523).
3. **The setup checklist**: the adapter declares its setup tasks.
4. **Principal registration**: the module's `Registration` ([The advertiser](#the-advertiser)).
5. **Products and inventory**: the module's product configuration
   ([Typed product configuration](#typed-product-configuration)) and inventory sync.
6. **Delivery and reporting.**
7. **Background jobs**: the adapter registers its jobs.
8. **The admin views**: each adapter provides its own, mounted under a generic path.

Each step does the same five things:

1. It defines the contract on `AdServerAdapter` or the module interface.
2. It moves GAM's existing code behind the contract.
3. It implements the contract for the mock.
4. It switches every core caller and deletes the branches on the adapter.
5. It proves the step with the same scenarios run against both adapters.

A concern that has not had its step yet keeps working as it does. Every read of a value that a
step moves switches in that step, whatever concern it belongs to; only the logic around the read
waits for its own step.

No code outside an adapter module asks which adapter a record names. Until each concern's step
lands, the sites that still compare the id are allowlisted by the ast-grep rule
`no-ad-server-id-branch`, each with a `FIXME` naming its concern issue (#2930 to #2934); the
allowlist can only shrink. Two sibling rules refuse the same question asked another way.
`no-adapter-type-check` refuses a test of an adapter module's class and a probe of an adapter
for a member, and allowlists nothing. `no-adapter-submodule-import` refuses an import of an
adapter module's submodules; it allowlists only GAM's feature code outside the GAM module, each
import with a `FIXME` naming the issue that moves it (#2941, and #2529 for the GAM inventory
repository), and that allowlist can only shrink too. `no-adapter-posted-name-in-host` refuses the names an adapter's settings are posted under anywhere outside its module: each module's `Settings` declare them (`POSTED_NAMES`, `POSTED_AS_NAMED`, `POSTED_OAUTH_TOKEN`, `POSTED_NETWORK_ID`), the admin pages and APIs derive their lists from the registry, and a tenant's own `Settings` refuse a name of another ad server. Host code that does an ad server's own work with that ad server's configuration (inventory and orders sync, order
approval, the format metrics job, the admin pages and operator scripts that build a client) is
that ad server's code in the wrong place. The work moves into the adapter module, behind an
operation on the adapter. The host gets the tenant's adapter from the factory and calls the
operation. A job that runs across tenants goes through every tenant with an ad server and asks
each adapter; an adapter that does not do that work says so, and the job passes it by. An
adapter asked directly for work it does not do refuses with a typed error. In #2523 this
covers every site that reads an adapter's configuration, both inventory sync entry points and
both orders sync entry points, which ask the adapter for its operation (`adapter.inventory_sync`
and its `orders`), so a tenant whose ad server syncs no inventory is refused alike. The inventory
page's background sync still runs GAM's own code, and GAM's orders sync still stores GAM's own
order types: they move with the generic inventory and order models in the products-and-inventory
step. Until then they stay GAM code that reads `gam.Settings`. The other branches follow their
concerns.

"Configured" is the settings' answer, `Settings.is_configured()`: every value an operation needs
is present. For GAM that is a network code and a credential. The mock counts as configured only
in a testing deployment. Every gate that asks whether the seller's ad server is ready asks this
one question. Nothing stores whether a credential authenticates or what it may do; Test
Connection answers that when asked.

## Later: connections

Connections come after step 3 and change only what sits behind the factory and the connection
key:

- **A connection** is one configured sign-in to one ad server, such as one GAM network. A seller
  can hold several on the same ad server, and each product names one (`products.connection_id`, a
  foreign key on `(tenant_id, connection_id)`). The connection key becomes the `connection_id`.
- **Settings stay one document per connection.** The factory (#2523) already stores each
  adapter's settings as one document read by the module's `Settings`; connections hold one such
  document per connection, and the stored adapter id stays a plain string with no check.
- **Operator routes** name the connection, `/connections/<connection_id>/`. An id the tenant lacks
  is 404, and a view for one ad server asks for its settings (409 for another ad server).
  Admin forms are rendered from the settings class, and writes take a settings model.
- **The migration** moves the `adapter_config` record into a connection and drops
  `tenants.ad_server`.

## Boundaries

| Module | May | May not |
|---|---|---|
| Core (tools, services) | Call the factory and the contract; group packages by connection key; ask the adapter for readiness | Ask which adapter a record names, reach an adapter's internals, construct an adapter, read a settings document, read a vendor id outside the placement |
| The factory (`get_adapter`, `BuyAdapters`, `seller_connections`) | Look up a stored id in the registry; read settings through a module's `Settings`; construct every adapter | Be bypassed: ast-grep rules (`adapters-constructed-by-their-owners`) keep adapter constructors in `_instantiate` here, and GAM's client and sign-in managers in `src/adapters/gam`, across `src/` and `scripts/` |
| An adapter module (`src/adapters/<name>/`) | Expose `ID`, `Adapter` and `Settings` (and each later member of the interface); implement the contract; decide readiness from its settings | Read a row, from step 3 on: until then the GAM managers and the mock read and write their own rows, and step 3 moves that storage behind repositories and bans the database layer under the adapters. |
| Repositories and models | Store and read placements, product configuration and the settings document as a string and a document | Know which adapter a record names, or check a stored id |
| Admin views | Act on the connection their route names | Branch on the ad server: per-ad-server pages belong to that ad server's own views |

## Invariants and their enforcement

Each invariant is enforced by a type, a single owner or a ban, in the step that makes it true.

| Invariant | Enforcement | Step |
|---|---|---|
| One factory builds every adapter, with no mock fallback | Single owner; ban on constructors elsewhere | #2523 |
| An ad server's client is built only from its module's typed settings | Type: the client takes the module's `Settings`: stored settings read through the factory, or posted values validated by the same model (Test Connection) | #2523 |
| Core reaches an adapter only through a product or a connection key | Type: the factory's entry points are the only ones | #2523 |
| An adapter's id is written once, and code names it only as `<module>.ID` | Single owner: the module constant; no list or union of ids elsewhere | #2523 |
| Only the factory decides whether a stored id names an adapter | Single owner: the registry lookup; the data layer stores a string | #2523 |
| An adapter module exposes the interface | Type: the `AdapterModule` protocol types the registry | #2523 |
| An adapter's settings have one declaration and one reader | Type: the module's `Settings`; single owner: the factory's read | #2523 |
| No dict crosses the adapter boundary | Type: `Adapter(settings, identity)` | #2523 |
| The ad server has one source | Single owner: the factory reads the `adapter_config` record | #2523 |
| An ad server's work lives in its module: the host gets the adapter from the factory and calls an operation | Single owner: the adapter module; no helper outside it answers "is this record that ad server?" | #2523, for every site that reads an adapter's configuration and both inventory and orders sync entry points; the inventory page's background sync and the order storage in the products-and-inventory step |
| Whether an ad server is configured has one answer | Single owner: the module's `Settings.is_configured()` | #2523 |
| Core does not branch on the adapter | Removed concern by concern, each step deleting its branches | Each concern's step |
| Core calls only the contract | Guard: no `hasattr` on an adapter and no manager reference outside the adapters | Step 3 |
| A booking's ad-server ids live only in its placement | Single owner: the repository writes and reads the placement | Step 3 |
| A buy's packages are read through `MediaBuy.packages` | Guard: no raw package select, with an empty allowlist | #2523 |
| A booked package always reaches its adapter | Single owner: `ProductRepository` archives and has no delete | Step 3 |
| A product's configuration has one typed owner | Type: the module's product configuration | Step 4, per adapter |

## Testing

- Every acceptance line of an issue maps to a scenario example on every transport, and the PR
  body lists the mapping, so a missing example shows up in review.
- A buy booked in the old `package_config` format keeps approving, updating and reporting after
  the refactor.
- A buy whose product was archived keeps updating and reporting delivery, and `get_products` no
  longer lists the product.
- A seller with no ad server, or an unknown one, is refused with `CONFIGURATION_ERROR` by every
  tool, `get_products`, `get_adcp_capabilities` and the creative tools included.
- Each concern's step runs the same scenarios against the mock and the GAM adapter. Passing on
  both is the proof that the step is generic, and a new adapter runs them as its conformance
  suite.
- A settings round trip per adapter: saved through the admin, read back through the module's
  `Settings`, and an adapter built from it. The migration has its own round-trip test.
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

- **The factory (#2523),** before step 3. The configuration schema changes once, as
  [Adapters and their settings](#adapters-and-their-settings) describes.
  1. `get_adapter(identity, product)`, `BuyAdapters` and `seller_connections`, all resolving per
     tenant from the `adapter_config` record, the one source for the ad server. No mock
     fallback. Every adapter acquisition on main goes through them, and nothing reads
     `tenants.ad_server`.
  2. Every adapter but GAM and the mock is removed.
  3. Each adapter is a module exposing `ID`, `Adapter` and `Settings`; the registry is built
     from the modules.
  4. Typed settings in one document, read only through the module's `Settings`; the
     constructor takes the settings and the identity; the per-adapter columns are dropped. The
     data layer knows no adapter. Host code that did GAM's work with GAM's configuration calls
     an operation on the adapter it gets from the factory, and that work lives in the GAM
     module; the inventory and order storage follow in the products-and-inventory step. Whether the
     ad server is configured is the settings' one answer.
  5. A buy's packages are read through `MediaBuy.packages`.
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
  migration that converts its products. The mock follows it in the same step.
- **The remaining concerns** ([Generic, one concern at a time](#generic-one-concern-at-a-time)):
  the setup checklist, principal registration, delivery and reporting, background jobs and the
  admin views, one step each, in that order.
- **Connections (#2890, #2891, #2892),** after step 3 and independent of step 4, as
  [Later: connections](#later-connections) describes.
- **Product versions** (RFC #2529 §3), after GAM's move, on its typed product configuration.

## Owner decisions

The owner decided these on 2026-12-13, for the factory (#2523). Every change in the series
follows them.

1. "convert ALL buy-level call sites now: core loads the buy's products, calls
   get_adapter(identity, product) for each, and groups by connection key"
2. "the only entry point for work with no product is seller_accounts(tenant_id) ->
   list[AdServerConnection], each connection carrying its connection key, its adapter class and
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
- The push after a creative's approval and the operations page's delivery metrics refuse a buy
  whose owner does not resolve on the buy's account, or whose products were deleted, where main
  pushed and read (2026-12-16), in [Work outside a request](#work-outside-a-request).

Amendments approved by the owner on 2026-12-17 and 2026-12-18:

- Every adapter but GAM and the mock is removed; each returns as its own pull request. This
  supersedes the refusal of an adapter the seller can't build, and the snapshot amendment above.
- Asking for the seller's ad server returns it or raises; there is no third answer.
- An adapter is a module exposing `ID`, `Adapter` and `Settings`; the id is the module constant
  `ID`, written once. This supersedes the `AdServer` enum and `from_settings`.
- The data layer knows no adapter and validates no stored id; the factory's registry lookup alone
  decides. This supersedes the generated column with a check.
- Each adapter's settings are its module's typed `Settings`, stored as one document, and the
  per-adapter columns are dropped in #2523. This amends decision 3 ("no schema change") for the
  configuration table.
- The constructor takes the settings and the identity; the adapter reads its principal
  registration lazily, when an operation needs it.
- The goal is a generic adapter layer, reached one concern at a time, each step proven on both
  adapters.
- A buy's packages are read through the `MediaBuy.packages` relationship.
- No code outside an adapter module asks which adapter a record names. Work that host code does
  with an ad server's configuration moves into that adapter's module, behind an operation the
  host calls on the adapter it gets from the factory. Inventory and orders sync move in the
  products-and-inventory step, with the generic inventory and order models (2026-12-19).
- "Configured" is one answer, the module's `Settings.is_configured()`, for every gate; the mock
  is configured only in a testing deployment (2026-12-19).
- No ad server means raise, everywhere: no caller catches the factory's refusal to substitute
  defaults, an empty answer or "not configured" (2026-12-20).

Amendments approved by the owner on 2026-12-21:

- An identity is resolved once, where the work starts, and passed; nothing below resolves
  another. Work with no buyer uses `seller_identity(tenant_id)`, in
  [Work outside a request](#work-outside-a-request).
- A request reaches only the buys on the account it names: `sync_creatives`, `update_media_buy`
  and `get_media_buy_delivery` answer a buy on another account as not found, in
  [Work outside a request](#work-outside-a-request).
- The hold of a changed creative under review acts for the sync's caller on the account the
  request names: the creative's buys on that account, through their products' adapters. A request
  on a sandbox account reaches the simulator, so it makes no live call (`sandbox.mdx` :232).

A change to this page is an owner-approved amendment, in its own commit, listed in the pull
request's description. When code and this page disagree, the code is wrong.
