# Single-tenant deployment

Single-tenant mode is the default and recommended for most publishers deploying their own Prebid Sales Agent.

## Contents

- [Overview](#overview)
- [Prerequisites](#prerequisites)
- [Docker images](#docker-images)
- [Environment variables](#environment-variables)
- [Docker Compose deployment](#docker-compose-deployment)
- [Services and ports](#services-and-ports)
- [Docker management](#docker-management)
- [Database migrations](#database-migrations)
- [First-time setup](#first-time-setup)
- [Custom domain configuration](#custom-domain-configuration)
- [Health monitoring](#health-monitoring)
- [Security checklist](#security-checklist)
- [Backup and recovery](#backup-and-recovery)
- [Next steps](#next-steps)

## Overview

**Single-tenant mode:**

- One publisher per deployment
- Simple path-based routing (`/admin`, `/mcp`, `/a2a`)
- No subdomain complexity
- Works with any custom domain

The [architecture guide](../development/architecture.md#deployment-topology) shows the deployment topology (nginx in front of the unified application and PostgreSQL) and the full component map. The [request lifecycle](../development/request-lifecycle.md) explains how a request travels from nginx to business logic, which matters when you configure your own proxy in front of the deployment.

## Prerequisites

- Docker and Docker Compose (or your cloud platform's container service)
- PostgreSQL database (required)
- OAuth credentials from your identity provider (Google, Microsoft, Okta, or another OIDC provider) for the deployment's own sign-in, set in environment variables

## Docker images

Pre-built images are published to two registries on every release:

| Registry | Image | Best for |
|----------|-------|----------|
| **Docker Hub** | `prebid/salesagent` | Universal access, simpler for most cloud providers |
| **GitHub Container Registry** | `ghcr.io/prebid/salesagent` | GitHub-integrated workflows |

### Pull an image

```bash
# Docker Hub (recommended for simplicity)
docker pull prebid/salesagent:latest

# GitHub Container Registry
docker pull ghcr.io/prebid/salesagent:latest
```

### Version tags

Each release publishes a full version tag plus rolling major and major.minor tags:

| Tag | Use case |
|-----|----------|
| `latest` | Quick evaluation |
| `2` | Auto-update within a major version |
| `2.0` | Auto-update within a minor version |
| `2.0.0` | Production (pin a specific version) |

### Cloud provider notes

- **GCP Cloud Run/GKE**: Docker Hub works with zero configuration
- **AWS ECS/EKS**: Both registries work natively
- **Azure/DigitalOcean/Fly.io**: Both registries work natively

### Rate limits

**Docker Hub**: 10 pulls/hour unauthenticated, 100 pulls/6 hours with a free account. For frequent pulls, authenticate with `docker login` or use ghcr.io.

**GitHub Container Registry**: Unlimited pulls for public images, no authentication needed.

## Environment variables

| Variable | Required | Description |
|----------|----------|-------------|
| `DATABASE_URL` | Yes | PostgreSQL connection string |
| `ENCRYPTION_KEY` | Yes | Fernet key that encrypts stored secrets, such as a tenant's SSO client secret; the image's entrypoint refuses to start without it |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | For sign-in | The deployment's own OAuth client. `OAUTH_DISCOVERY_URL`, `OAUTH_CLIENT_ID`, and `OAUTH_CLIENT_SECRET` configure any OIDC provider instead |
| `SUPER_ADMIN_EMAILS` | For sign-in | Comma-separated super admin addresses. `SUPER_ADMIN_DOMAINS` names whole email domains instead |
| `FLASK_SECRET_KEY` | Yes | Long random value that signs session cookies |
| `GEMINI_API_KEY` | No | For AI-powered creative review |

[Deployment OAuth](environment-variables.md#deployment-oauth) explains what the sign-in
variables are for. No variable creates a tenant; see
[About `CREATE_DEMO_TENANT`](../quickstart.md#about-create_demo_tenant).

For a complete list including GAM integration and all optional settings, see the **[environment variables reference](environment-variables.md)**.

> **Session cookies**: In single-tenant mode (default), session cookies use the actual request domain, which lets the sales agent work with any custom domain. In multi-tenant mode, cookies are scoped to a base domain to work across tenant subdomains. See [Multi-tenant setup](multi-tenant.md) for details.

## Docker Compose deployment

```bash
git clone https://github.com/prebid/salesagent.git
cd salesagent
cp .env.template .env
# Edit .env with your configuration
docker compose up -d
```

Wait for `adcp-server` to report `(healthy)` before the first request; see
[quickstart step 4](../quickstart.md#4-start-the-stack).

## Services and ports

All services are accessible through port 8000 via nginx:

| Service | URL |
|---------|-----|
| Admin UI | http://localhost:8000/admin |
| MCP Server | http://localhost:8000/mcp/ |
| A2A Server | http://localhost:8000/a2a |
| Health check | http://localhost:8000/health |

## Docker management

```bash
# View logs
docker compose logs -f

# Stop services
docker compose down

# Reset everything (including database)
docker compose down -v

# Enter container
docker compose exec adcp-server bash

# Backup database
docker compose exec postgres pg_dump -U adcp_user adcp > backup.sql
```

## Database migrations

Migrations run automatically on startup. For manual management:

```bash
# Check status
docker compose exec adcp-server python scripts/ops/migrate.py status

# Run migrations
docker compose exec adcp-server python scripts/ops/migrate.py

# Create new migration
docker compose exec adcp-server alembic revision -m "description"
```

### Checks before an upgrade

Some migrations add a constraint that the existing data must already meet, and the upgrade stops
on the first row that doesn't. Each query below only reads. Run it against the deployment's
database before you upgrade; when it returns no rows, the migration it names will apply.

**`502abb701275` creative assignment names a package its buy holds.** The migration adds a foreign
key from `creative_assignments (media_buy_id, package_id)` to `media_packages`. It fails on an
assignment that names a package its media buy doesn't hold. This query lists those assignments:

```sql
SELECT ca.tenant_id, ca.media_buy_id, ca.package_id, ca.creative_id, ca.assignment_id,
       jsonb_path_exists(mb.raw_request, '$.packages[*] ? (@.package_id == $p)',
                         jsonb_build_object('p', ca.package_id)) AS named_in_request
FROM creative_assignments ca
JOIN media_buys mb ON mb.media_buy_id = ca.media_buy_id
LEFT JOIN media_packages mp
  ON mp.media_buy_id = ca.media_buy_id AND mp.package_id = ca.package_id
WHERE mp.package_id IS NULL
ORDER BY ca.tenant_id, ca.media_buy_id, ca.package_id;
```

`named_in_request` is true when the buy's stored request names the package, so the buy carried it
without a `media_packages` row. Decide each listed row before you upgrade: delete the assignment,
or add the missing `media_packages` row for a package the buy does hold.

**`889f77e96cb7` every media buy is on an account.** The migration makes `media_buys.account_id`
NOT NULL, and it stops on a buy that has no account. This query lists those buys, with the
accounts their principal holds a grant for:

```sql
SELECT mb.tenant_id, mb.media_buy_id, mb.principal_id, mb.status,
       array_remove(array_agg(g.account_id ORDER BY g.account_id), NULL) AS granted_accounts
FROM media_buys mb
LEFT JOIN agent_account_access g
  ON g.tenant_id = mb.tenant_id AND g.principal_id = mb.principal_id
WHERE mb.account_id IS NULL
GROUP BY mb.tenant_id, mb.media_buy_id, mb.principal_id, mb.status
ORDER BY mb.tenant_id, mb.media_buy_id;
```

Verify each buy's original account against the stored booking request or billing records.
`granted_accounts` shows current access only. A single grant may belong to a different account
than the one used at booking. An empty list can mean access was revoked. Do not create an
account or restore access based on this list alone.

If the original account is unclear, pause the upgrade and confirm it with the seller.
Once you have verified the account belongs to the same tenant, set the buy's `account_id`.

```sql
UPDATE media_buys SET account_id = '<account_id>'
WHERE tenant_id = '<tenant_id>' AND media_buy_id = '<media_buy_id>' AND account_id IS NULL;
```

**`3cbc20ff3d72` ad-server settings live in one document.** The migration moves every per-adapter
column of `adapter_config` into the record's `config_json` and drops those columns in the same
revision. Three things follow:

- **Stop the previous release first.** A process still running the previous release reads the
  dropped columns, and fails on its next `adapter_config` read once the migration has run. Stop
  every container on the previous release, then start the new one, whose startup runs the
  migration. A rolling deploy that keeps an old worker up during the migration fails on that worker.
- **Every record names an ad server the migration can place.** It stops before any write when a
  record names an `adapter_type` other than `google_ad_manager`, `mock`, or one of the removed
  adapters (`kevel`, `triton`, `triton_digital`, `broadstreet`, `xandr`), whose columns it keeps
  in the document under their names. The revision before it, `fd7168df2175`, has already
  lowercased every stored id and rewritten `gam` to `google_ad_manager`, so what remains is an
  id no adapter runs, such as `creative_engine`, an empty string or a typo. This query, run
  before the upgrade, lists those records as `fd7168df2175` leaves them:

  ```sql
  SELECT tenant_id, adapter_type FROM adapter_config
  WHERE CASE lower(adapter_type) WHEN 'gam' THEN 'google_ad_manager' ELSE lower(adapter_type) END
        NOT IN ('google_ad_manager', 'mock', 'kevel', 'triton', 'triton_digital', 'broadstreet', 'xandr');
  ```

  Set each listed record's `adapter_type` to the ad server the tenant runs, then upgrade.
- **`ENCRYPTION_KEY` is set when a removed adapter's API key is stored.** The previous release
  stored `kevel_api_key` and `triton_api_key` in plain text, and the migration encrypts them on
  the way into the document, so the migration's environment needs the `ENCRYPTION_KEY` the
  deployment uses. It stops with an error when the key is missing and such a key is stored. A
  downgrade decrypts them with the same key. This query lists the records that hold one:

  ```sql
  SELECT tenant_id, adapter_type FROM adapter_config
  WHERE kevel_api_key IS NOT NULL OR triton_api_key IS NOT NULL;
  ```

## First-time setup

Starting the server applies migrations and nothing else: it creates no tenant, credential or
sample data. A fresh deployment serves nobody until you create its first tenant, once:

```bash
docker compose exec adcp-server python -m scripts.setup.setup_tenant "Acme"   --tenant-id acme --virtual-host sales.acme.com --adapter mock
```

The command prints a principal token for the tenant's first advertiser. It is shown once; store
it. Running it again for a tenant id, subdomain or virtual host that already exists refuses and
changes nothing. A super admin can also create tenants in the Admin UI.

New tenants start in **Setup Mode**, which lets you complete an OIDC login for them before their
SSO is switched on. Sign in with the deployment's own OAuth — set `GOOGLE_CLIENT_ID` /
`GOOGLE_CLIENT_SECRET` (or the generic `OAUTH_*` variables) and put your address in
`SUPER_ADMIN_EMAILS`. There is no password login and no web route that creates the first admin.

On the Docker Compose stack, register the two redirect URIs in
[quickstart step 2](../quickstart.md#2-create-a-google-oauth-client) with that OAuth client
before you sign in.

**To complete setup:**

1. Log in with Google as a `SUPER_ADMIN_EMAILS` address.
2. Configure the tenant's SSO in the Admin UI with the
   [SSO quick start](../user-guide/sso-setup.md#quick-start). In its first step, set
   **Custom Domain** to `localhost:8000`, the host where you open the Admin UI.

Add yourself with the **Admin** role (or through an allowed domain) before you test, and sign in
with SSO before **Disable Setup Mode**. That SSO session is a tenant admin session only: for
super-admin work (creating tenants, deployment settings), sign in with the deployment's own OAuth
again, because a tenant's SSO never grants super admin.

The [SSO setup guide](../user-guide/sso-setup.md) has provider-specific instructions.
[Security and authentication](../security.md) covers how sessions and secrets are handled.

### Local testing with demo data

For local development without a real ad server, the [quickstart](../quickstart.md) runs the
stack with the `demo` profile:

```bash
docker compose --profile demo up
docker compose logs demo-setup     # shows the demo tenant's token, once
```

The `demo` profile runs `scripts/setup/demo_tenant.py` once. On an empty database it creates a
"Demo Sales Agent" tenant (id `demo`, served at `localhost:8000`) with the Mock adapter, which
simulates an ad server, USD/EUR/GBP, one publisher and two sample products, and prints a freshly
minted principal token. Once the database holds any tenant it creates nothing. Call it with the
script in [quickstart step 7](../quickstart.md#7-connect-an-ai-agent), or send
`x-adcp-tenant: demo` with the token from any other host. Do not use the profile in production.

## Custom domain configuration

1. Deploy to your cloud platform (see [walkthroughs](walkthroughs/)).
2. Point your domain's DNS to your deployment.
3. In the Admin UI, go to **Settings > Account** and set the **Custom Domain** field.
4. Register `https://<custom domain>/admin/auth/google/callback` and `https://<custom domain>/auth/google/callback` with the deployment's OAuth client, and in production set `SALES_AGENT_DOMAIN` to the custom domain. [Deployment OAuth](environment-variables.md#deployment-oauth) says which callback each sign-in uses.
5. If the tenant uses SSO, add the **Required Redirect URI** that **Users & Access** then shows to your SSO provider.

## Health monitoring

```bash
# Health check
curl http://localhost:8000/health

# PostgreSQL check
docker compose exec postgres pg_isready
```

## Security checklist

- [ ] Use HTTPS in production
- [ ] Set strong database passwords
- [ ] Configure SSO and disable Setup Mode
- [ ] Restrict authorized email domains per-tenant
- [ ] Rotate API tokens regularly
- [ ] Never commit `.env` files
- [ ] Implement a backup strategy

[Security and authentication](../security.md) is the full security reference; [Outbound egress](../security/outbound-egress.md) covers how the sales agent's own outbound HTTP is controlled.

## Backup and recovery

```bash
# Backup PostgreSQL
docker compose exec postgres pg_dump -U adcp_user adcp > backup_$(date +%Y%m%d).sql

# Restore
docker compose exec -T postgres psql -U adcp_user adcp < backup.sql
```

## Next steps

- Configure your ad server adapter in the Admin UI
- Set up products that match your GAM line item templates
- Add advertisers (principals) who will use the MCP API
- See [walkthroughs](walkthroughs/) and the [AWS guide](aws.md) for cloud-specific deployment guides
- See [Single VM deployment](vm.md) to run it on one Linux VM with Docker Compose and Caddy
