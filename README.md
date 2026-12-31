# Prebid Sales Agent

An open-source implementation of the [Ad Context Protocol (AdCP)](https://adcontextprotocol.org)
sales-agent role, maintained under Prebid.org. It lets AI agents discover and buy advertising
inventory through standardized MCP and A2A interfaces.

> **Status: alpha.** Prebid Sales Agent is one of several implementations
> of the AdCP sales-agent role. It supports Google Ad Manager and multi-tenant
> isolation. Validate your integration before relying on it in production.

## What is this?

The Prebid Sales Agent is a server that:
- **Exposes advertising inventory** to AI agents via MCP (Model Context Protocol) and A2A (Agent-to-Agent)
- **Integrates with ad servers** like Google Ad Manager
- **Provides an admin interface** for managing inventory and campaigns
- **Handles the full campaign lifecycle** from discovery to reporting

## AdCP Compatibility

The seller and the storyboard tests can use different AdCP releases.

- **Seller API.** [`pyproject.toml`](pyproject.toml) pins the `adcp` Python SDK.
  The SDK supplies the seller’s request and response types and determines which
  AdCP spec version the seller advertises. [CI checks the vendored schemas and
  signing vectors](tests/unit/test_adcp_spec_version.py) against that version.
- **Storyboard grading.** [`.storyboard-version`](.storyboard-version) selects
  the compliance suite and grading schemas. Updating it changes the tests the
  seller faces without changing the API it advertises.
  [CI checks the storyboard fixtures and citations](tests/unit/test_storyboard_compliance_pin.py)
  against this release.

See [AdCP spec versions](docs/adcp-spec-version.md) for commands to check both
versions and instructions for upgrading each one.

## Choose Your Path

| I want to... | Start here |
|--------------|------------|
| **Deploy my own sales agent** (publisher) | [Quickstart Guide](docs/quickstart.md) |
| **Evaluate locally** | [Quickstart Guide](docs/quickstart.md) |
| **Develop the sales agent** | [Getting Started](docs/development/GETTING_STARTED.md) |
| **Run a multi-tenant platform** | [Deployment Guide](docs/deployment/multi-tenant.md) |

---

## Quick Start

The [Quickstart Guide](docs/quickstart.md) runs the sales agent locally with Docker Compose,
from cloning the repository through signing in to the Admin UI and making a first
`get_products` call from an AI agent. Sign-in is Google OAuth (or another OIDC provider)
only, so the guide sets up an OAuth client before the first start.

---

## Publisher Deployment

Publishers deploy their own sales agent. Choose based on your needs:

| Platform | Time | Difficulty | Guide |
|----------|------|------------|-------|
| **Docker** (local/on-prem) | 2 min | Easy | [quickstart.md](docs/quickstart.md) |
| **Fly.io** (cloud) | 10-15 min | Medium | [fly.md](docs/deployment/walkthroughs/fly.md) |
| **Google Cloud Run** | 15-20 min | Medium | [gcp.md](docs/deployment/walkthroughs/gcp.md) |
| **AWS** (ECS Fargate, RDS) | 30 min | Medium | [aws.md](docs/deployment/aws.md) |
| **Single VM** (Docker Compose + Caddy) | 30-45 min | Medium | [vm.md](docs/deployment/vm.md) |

**Docker is the fastest** - it bundles PostgreSQL and just works. Cloud platforms require separate database setup.

The app itself is platform-agnostic — beyond the walkthroughs above you can host it anywhere:
- Docker (recommended) — any Docker-compatible platform
- Kubernetes — full k8s manifests supported
- Cloud providers — AWS, GCP, Azure, DigitalOcean
- Platform services — Fly.io, Heroku, Railway, Render

See `docs/deployment/` for platform-specific guides.

Pin the Sales Agent release you deploy. Review the [changelog](CHANGELOG.md)
and retest your integration before upgrading. SDK updates can change request
and response shapes.

### After Deployment

Configure via the Admin UI:
1. Configure your ad server (Settings → Ad Server)
2. Set up products that match your GAM line items
3. Add advertisers who will use the MCP API
4. Set your custom domain (Settings → Account)

---

## Development Setup

```bash
git clone https://github.com/prebid/salesagent.git
cd salesagent
make setup    # One command: installs deps, starts Docker, verifies health
```

See the [Getting Started guide](docs/development/GETTING_STARTED.md) for prerequisites, manual setup steps, testing workflows, and common operations.

---

## Google Ad Manager Setup

For GAM integration, choose your authentication method:

**Service Account (Recommended for Production):**
- No OAuth credentials needed
- Configure service account JSON in Admin UI
- See [GAM Adapter Guide](docs/adapters/gam/README.md) for setup

**OAuth (Development/Testing):**
1. Create OAuth credentials at [Google Cloud Console](https://console.cloud.google.com/apis/credentials)
2. Add to .env:
   ```bash
   GAM_OAUTH_CLIENT_ID=your-client-id.apps.googleusercontent.com
   GAM_OAUTH_CLIENT_SECRET=your-client-secret
   ```
3. Configure in Admin UI: Settings → Ad Server → Google Ad Manager

---

## Using with Claude Desktop

Add to your Claude config (`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "adcp": {
      "command": "uvx",
      "args": [
        "mcp-remote", "http://localhost:8000/mcp/",
        "--header", "Authorization: Bearer YOUR_TOKEN"
      ]
    }
  }
}
```

Replace `YOUR_TOKEN` with a token of an advertiser of the tenant you are calling: for the demo
tenant, the one `docker compose logs demo-setup` printed ([quickstart step 6](docs/quickstart.md#6-create-a-tenant)). To reach another tenant, see
[quickstart step 7](docs/quickstart.md#7-connect-an-ai-agent).

---

## Troubleshooting

**Container won't start?**
```bash
docker compose logs adcp-server | head -50
```

**GAM OAuth error?**
- Verify `GAM_OAUTH_CLIENT_ID` and `GAM_OAUTH_CLIENT_SECRET` in `.env`
- Recreate the containers so they read `.env` again: `docker compose up -d --force-recreate`

**More help:** [Troubleshooting Guide](docs/development/troubleshooting.md)

## Documentation

### Deployment Guides
- **[Quickstart](docs/quickstart.md)** - Docker deployment (2 min)
- **[Fly.io](docs/deployment/walkthroughs/fly.md)** - Cloud deployment (10-15 min)
- **[Google Cloud Run](docs/deployment/walkthroughs/gcp.md)** - GCP deployment (15-20 min)
- **[AWS](docs/deployment/aws.md)** - ECS Fargate, RDS and ALB with Terraform (30 min)
- **[Single VM](docs/deployment/vm.md)** - Docker Compose and Caddy on one Linux VM, multi-tenant
- **[Single-Tenant](docs/deployment/single-tenant.md)** - Single publisher deployment
- **[Multi-Tenant](docs/deployment/multi-tenant.md)** - Platform deployment

### Reference
- **[Development Guide](docs/development/README.md)** - Local development and contributing
- **[Architecture](docs/development/architecture.md)** - System design and database schema
- **[Troubleshooting Guide](docs/development/troubleshooting.md)** - Monitoring and debugging

## AdCP Tools

The [tool registry](src/core/tools/registry.py) defines the MCP tools below
and the skills the server advertises over A2A.

| Area | Tools |
|------|-------|
| **Discovery** | `get_products`, `list_creative_formats`, `get_adcp_capabilities` |
| **Media buys** | `create_media_buy`, `update_media_buy`, `get_media_buys`, `get_media_buy_delivery` |
| **Creatives** | `sync_creatives`, `list_creatives` |
| **Tasks / workflow** | `list_tasks`, `get_task_status`, `complete_task` |
| **Accounts** | `list_accounts`, `sync_accounts` |

## Ad Server Adapters

Adapters live in [`src/adapters/`](src/adapters/), are registered in
`src/adapters/__init__.py`, and are selected per tenant. The adapter interface is
defined in `src/adapters/base.py`. Maturity varies — GAM is the most complete;
the others are at earlier stages.

| Adapter | Key(s) | Notes |
|---------|--------|-------|
| **Google Ad Manager** | `gam`, `google_ad_manager` | The most developed adapter (`src/adapters/gam/`). Supports CPM, VCPM, CPC, and FLAT_RATE pricing with automatic line-item-type selection. See [docs/adapters/](docs/adapters/). |
| **Broadstreet** | `broadstreet` | Broadstreet integration (`src/adapters/broadstreet/`), with Admin UI configuration. |
| **Kevel** | `kevel` | Kevel integration (`src/adapters/kevel.py`). |
| **Triton Digital** | `triton`, `triton_digital` | Triton Digital integration (`src/adapters/triton_digital.py`). |
| **Mock** | `mock` | Simulated ad server for testing and local development (`src/adapters/mock_ad_server.py`). Supports all AdCP pricing models; zero real spend. |

## Capabilities

**For AI agents**
- Natural-language product discovery
- Media-buy creation, updates, and delivery reporting
- Creative sync and listing with approval workflows

**For publishers**
- Multi-tenant isolation (data scoped per publisher)
- Adapter pattern for multiple ad servers
- Real-time activity dashboard (Server-Sent Events)
- Human-in-the-loop workflow/approval system
- Audit logging of operations
- Admin web UI with Google OAuth

**For developers**
- MCP interface (FastMCP, HTTP/SSE transport)
- A2A interface (JSON-RPC 2.0)
- REST API for tenant management
- Docker-based local and production deployment
- Unit, integration, e2e, admin, BDD, and UI test suites

## Protocol Support

### MCP (Model Context Protocol)
The primary interface for AI agents. Built with FastMCP over HTTP/SSE transport.

### A2A (Agent-to-Agent Protocol)
JSON-RPC 2.0 server for agent-to-agent communication:
- **Endpoint**: `/a2a`
- **Discovery**: `/.well-known/agent.json` (also `/.well-known/agent-card.json`, `/agent.json`)
- **Authentication**: Bearer tokens via Authorization header
- **Library**: Built with `a2a-sdk[http-server]`

## Testing Backend

The mock ad server (`src/adapters/mock_ad_server.py`) serves a tenant configured with
the `mock` adapter and spends nothing. It answers every AdCP tool with simulated
inventory and delivery, and it honours two testing affordances that live in the data
rather than in request headers:

- **Keyword scenarios**: a media buy or creative whose name carries `[REJECT:reason]`,
  `[APPROVE]`, or `[ASK:field]` is rejected, approved, or sent to human review
  (`src/adapters/test_scenario_parser.py`).
- **Seeded delivery**: `src/services/delivery_simulator.py` writes per-buy delivery
  rows that `get_media_buy_delivery` returns verbatim, so an end-to-end test can pin
  exact numbers.

Requests carry no testing headers. A request is served the same way whether a test or
a buyer sent it; the only difference between them is the tenant's adapter.

## Using the MCP Client

Make a first call with the script in
[quickstart step 7](docs/quickstart.md#7-connect-an-ai-agent). The other tools take the request shapes in the
[AdCP specification](https://github.com/adcontextprotocol/adcp).

## Project Structure

```
salesagent/
├── src/                       # Source code
│   ├── core/                  # Core MCP server components
│   │   ├── main.py            # MCP server + tool registration
│   │   ├── schemas/           # Pydantic models (AdCP-compliant; package)
│   │   ├── tools/             # Tool _impl functions + wrappers (package)
│   │   ├── database/          # SQLAlchemy models, session, repositories
│   │   ├── config_loader.py   # Configuration management
│   │   └── audit_logger.py    # Security and audit logging
│   ├── services/              # Business logic services
│   ├── adapters/              # Ad server integrations
│   │   ├── base.py            # Base adapter interface
│   │   ├── gam/               # Google Ad Manager adapter
│   │   ├── broadstreet/       # Broadstreet adapter
│   │   └── mock_ad_server.py  # Mock adapter
│   ├── a2a_server/            # A2A (agent-to-agent) server
│   └── admin/                 # Admin UI (Flask)
├── scripts/                   # Setup, dev, ops, and deploy scripts
├── tests/                     # unit / integration / e2e / admin / bdd
├── docs/                      # Documentation
├── examples/                  # Example code
├── alembic/                   # Database migrations
├── templates/                 # Jinja2 templates
└── config/                    # Configuration files (incl. nginx/)
```

## Requirements

- Python 3.12+
- Docker and Docker Compose (for easy deployment)
- PostgreSQL (Docker Compose handles this automatically)
- Google OAuth credentials (for Admin UI)
- Gemini API key (for AI-powered product discovery)

## Contributing

We welcome contributions! Please see our [Development Guide](docs/development/README.md) for:
- Setting up your development environment
- Running tests
- Code style guidelines
- Creating pull requests

### Important: Database Access Patterns

When contributing, follow the standardized database patterns. All data access goes
through SQLAlchemy 2.0 ORM via repository classes — see the
[Patterns reference](docs/development/patterns-reference.md) and `CLAUDE.md` for details.

```python
# Use a context-managed session
from src.core.database.database_session import get_db_session
with get_db_session() as session:
    # Your database operations
    session.commit()
```

## Admin Features

### Multi-Tenant User Access
Users can belong to multiple tenants with the same email address (like GitHub, Slack, etc.):
- Sign up for multiple publisher accounts with one Google login
- Different roles per tenant (admin in one, viewer in another)
- Users are tenant-scoped via a composite unique constraint `(tenant_id, email)`

### Tenant Deactivation (Soft Delete)
Deactivate test or unused tenants without losing data:
- All data preserved (media buys, creatives, principals)
- Hidden from login and tenant selection; API access blocked
- Reactivatable by a super admin

### Self-Signup
New users can self-provision tenants:
- Google OAuth authentication
- GAM-only for self-signup (other adapters via support)
- Auto-creates tenant, user, and default principal
- Available at `/signup` on the main domain

## Support

- **Issues**: [GitHub Issues](https://github.com/prebid/salesagent/issues)
- **Discussions**: [GitHub Discussions](https://github.com/prebid/salesagent/discussions)
- **Documentation**: [docs/](docs/)

## License

Apache 2.0 License - see [LICENSE](LICENSE) file for details.

## Related Projects

- [AdCP Specification](https://github.com/adcontextprotocol/adcp) - Protocol specification
- [Model Context Protocol](https://github.com/modelcontextprotocol) - MCP tools and SDKs
- [FastMCP](https://github.com/jlowin/fastmcp) - MCP server framework
