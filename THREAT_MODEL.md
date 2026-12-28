# Threat Model

The Prebid Sales Agent is an AdCP sales agent. Buyer agents call it over MCP, A2A or REST to discover products, create and update media buys, sync creatives and read delivery. It books that work in a publisher's ad server through an adapter, and it sends webhooks back to buyers. One deployment can host many tenants (publishers), each with its own principals (buyers), accounts, adapter credentials and admin users. An operator runs the deployment; tenant admins manage their tenant in the Admin UI.

## Scope

- `src/app.py`, `src/routes/`, `src/a2a_server/`: the FastAPI app, which serves MCP at `/mcp`, A2A at `/a2a`, REST at `/api/v1`, the health routes and the `/.well-known/` trust-root documents.
- `src/core/`: identity resolution (`resolved_identity.py`), the tool implementations and their transport boundary (`tools/`), RFC 9421 signing and verification (`signing/`), outbound egress (`security/`), webhooks, idempotency, and the database models and repositories.
- `src/admin/`: the Flask Admin UI (`blueprints/`), sign-in (Google OAuth and OIDC), the CSRF check, and the API-key blueprints `tenant_management_api.py` and `sync_api.py`.
- `src/adapters/`: the ad server adapters (Google Ad Manager, Kevel, Triton, Broadstreet, mock) and their credential handling.
- `src/services/`, `src/landing/`: background jobs, webhook delivery, publisher ingest, AI services and tenant landing pages.
- `alembic/`, `Dockerfile`, `docker-compose*.yml`, `deploy/`, `pyproject.toml`, `uv.lock`, `.github/`: schema migrations, images, and build and release integrity.

Ad servers, buyer agents, creative and signals agents, and identity providers are separate systems. How this repository authenticates them and handles their data is in scope.

## Assets

- Tenant isolation: one tenant's products, media buys, creatives, principals, users and settings must not reach another tenant.
- Buyer isolation: one principal's or account's media buys, creatives, tasks and webhook configuration must not reach another.
- Secrets: adapter credentials (GAM service account JSON and refresh tokens, other adapter API keys), tenant OIDC client secrets, buyer bearer tokens, signing private keys, buyer webhook secrets, `ENCRYPTION_KEY`, `FLASK_SECRET_KEY` and the API keys of the tenant management and sync APIs.
- Integrity of media buys: budgets, flights, packages, approval and status transitions, and the orders written to the ad server.
- The server process, its database, and the internal network it can reach.
- Build and release artifacts.

## Trust Boundaries

**Operator configuration is trusted.** The environment (`ENCRYPTION_KEY`, `SUPER_ADMIN_EMAILS`, `SUPER_ADMIN_DOMAINS`, OAuth settings, `ADCP_SIGNING_*`, `ALLOWED_ORIGINS` and the like), the database and the images are under the operator's control. Super admins, who sign in through the deployment's own Google or `OAUTH_*` provider, are trusted across every tenant.

**Tenant admins are trusted within their tenant only.** They configure the adapter and its credentials, their tenant's SSO, users and roles, principals, products, and creative and signals agent URLs. Nothing they configure may reach another tenant, grant super admin, or reach the deployment's internal network. A session from a tenant's own SSO is bound to that tenant and is never a super admin. Tenant users have the role (`viewer`, `manager`, `admin`) on their `User` row.

**Buyers are untrusted.** A principal authenticates to one tenant with `Authorization: Bearer` or an RFC 9421 signature. Everything a request carries is hostile input:

- tool arguments on every transport, including `account` references, IDs of media buys, packages, creatives and tasks, and `idempotency_key`;
- URLs the seller later dials: webhook and push-notification URLs and their credentials, `property_list.agent_url`, creative asset URLs and format `agent_url`s;
- the `Host` and `x-adcp-tenant` headers that select a tenant, and the signature headers themselves.

**Anonymous callers reach only public surfaces.** `list_creative_formats` and `get_adcp_capabilities` run without a credential, and so does `get_products` on a tenant whose `brand_manifest_policy` is `public` (under the default, `require_auth`, and under `require_brand` it needs one). So do `/.well-known/` documents, health, landing pages, sign-in and signup. Admin routes that are public on purpose are named, with a reason, in the `PUBLIC` list of `tests/unit/test_architecture_admin_tenant_scoping.py`.

**Remote data is untrusted.** Responses from ad servers, creative and signals agents, buyer webhook endpoints, counterparties' `brand.json` and JWKS documents, publishers' `adagents.json`, and OIDC discovery documents may be hostile. HTTPS protects the channel, not the content.

## Security Properties

- **Tenants stay separate.** A request's tenant comes from its `Host` (matched to `tenants.virtual_host`) or, for an unsigned request only, `x-adcp-tenant`. Token and signing-key lookups and repositories are scoped by that tenant, so a credential minted for one tenant acts on no other.
- **Buyers stay separate.** A protected tool runs only with a resolved principal (`ResolvedIdentity`); an `account` is resolved through the principal's access-checked lookup (`find_account`), and tools that require one take `AccountIdentity`. Media buys, creatives and tasks are read and changed only for their own principal. A presented credential that does not resolve is refused on every tool, public ones included.
- **Signing is enforced where it is declared.** An operation in a tenant's `required_for` posture refuses an unsigned request that carries no valid bearer; a valid bearer alone is accepted. A request that registers webhook credentials is held to signing even with a valid bearer whenever the tenant verifies signatures. A signature is verified against the keys of the counterparty onboarded for its `keyid`, nonces are not replayable, and a signature never re-identifies a request whose bearer already resolved. A signed request cannot be redirected to another tenant through `x-adcp-tenant`.
- **Idempotency is scoped and honest.** Replays are cached per tenant, principal, account and key; the same key with a different payload is `IDEMPOTENCY_CONFLICT`, never another caller's response.
- **Admin access is checked on every route.** `require_tenant_access` enforces membership and role, `require_auth(admin_only=True)` requires a super admin, and the API-key blueprints require `X-Tenant-Management-API-Key` or `X-API-Key`. A unit guard grades every rule of the admin `url_map`. State-changing requests must pass the origin check in `src/admin/csrf.py`, and the session cookie is `SameSite=Lax`, `HttpOnly` and, in production, `Secure`.
- **No request reaches the internal network.** Every outbound HTTP call goes through `src/core/security/outbound_http.py` (`send`, `asend`), which resolves once, pins the address, refuses private, loopback, metadata and carrier-grade NAT ranges, and follows no redirect. `ruff-egress.toml` bans raw HTTP clients elsewhere; the module docstring lists the few sanctioned direct dialers.
- **Secrets are protected at rest and in output.** Bearer tokens are stored as SHA-256 hashes. GAM service account JSON and refresh tokens, tenant OIDC client secrets and tenant Gemini API keys are encrypted with Fernet under `ENCRYPTION_KEY`. Signing private keys are encrypted under a separate key encryption key, never written to a file, with no plaintext fallback. Buyer webhook secrets are write-only and scrubbed from echoes, and the admin audit log omits sensitive fields.
- **Test affordances stay off production.** The `/debug/*` and `/_internal/*` routes, loopback webhook targets and the other `ADCP_TESTING` allowances exist only when a deployment sets `ADCP_TESTING`. The AdCP compliance test controller (`comply_test_controller`) is never exposed on a production deployment, on any surface: release images do not contain its package, builds that do contain it wire it only under an explicit setting that startup refuses on production, and it serves only callers targeting a sandbox account they hold.

## Severity Guidance

- **Critical:** remote code execution; authentication bypass on a protected tool, admin route or API-key blueprint; reading or writing another tenant's data; becoming a super admin without a grant; `comply_test_controller` reachable on a production deployment; disclosure of adapter credentials, signing private keys, `ENCRYPTION_KEY` or stored bearer tokens.
- **High:** a principal reading or acting on another principal's or account's media buys, creatives, tasks or webhooks; a tenant user exceeding their role; SSRF to internal or metadata hosts through a webhook, fetched URL or tenant-configured agent; a forged signature accepted, or an unsigned request accepted where the rules above require a signature; a signed request replayed or redirected to another tenant.
- **Medium:** admin CSRF or stored XSS that needs a signed-in admin to act; an idempotency or state-machine bypass that duplicates or corrupts a media buy or its ad server order; leaking a buyer's webhook secret to another reader in the same tenant.
- **Low:** information in errors, logs or health output that helps an attacker but exposes no secret or other tenant's data; an open redirect within the deployment's own domains.

## Out of Scope

- Volumetric denial of service, and rate or size limits the operator leaves unset.
- Deployments that deliberately turn protections off: `ADCP_TESTING`, `ADCP_OUTBOUND_ALLOW_PRIVATE`, `FLASK_DEBUG`, a production tenant using the mock adapter, a build with `comply_test_controller` included and enabled outside a sandbox, or a signing posture with `verifier_enabled` off. Accepting undeclared request fields in production (`ADCP_PYDANTIC_EXTRA_MODE=ignore`) is intended.
- Actions a trusted party is allowed to take: a super admin acting on any tenant, or a tenant admin acting within their own tenant, including through their own SSO provider.
- Bugs in ad servers, buyer and creative agents, identity providers and third-party dependencies, unless this repository causes or fails to contain them.
- Creative content: the sales agent stores and forwards creatives; rendering them is the ad server's and the publisher's concern.
