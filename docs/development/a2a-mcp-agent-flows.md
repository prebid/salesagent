# A2A and MCP agent flows

MCP, A2A, and REST run one flow. Each parses its own wire and then hands the raw
payload plus the request headers to the same function — `serve`
([`src/core/tools/_boundary.py`](../../src/core/tools/_boundary.py)). Validation, identity resolution, account
resolution, idempotency, the buyer's `context` echo, and the response body all
happen there, once, identically for every protocol. Framing is what remains per
protocol: how the call arrives, which container the body travels in, and how
each transport marks a failure.

Read [Request lifecycle](request-lifecycle.md) for the shared path in full — it
traces the boundary step by step and has a section per transport. This page
covers three things the lifecycle page does not: the measurement showing that
MCP and A2A behave the same, the framing details that genuinely differ, and
which other agents this one talks to.

```mermaid
flowchart LR
    Buyer["Buyer agent"]
    MCP["MCP tool call\n/mcp"]
    A2A["A2A message/send\n/a2a"]
    REST["REST route\n/api/v1/*"]
    Serve["serve()\nsrc/core/tools/_boundary.py"]
    Impl["_impl(req, identity)"]
    Repo["Repositories / UoW"]
    DB["PostgreSQL"]
    Ext["Ad server adapter\nexternal creative agent\ninternal policy/review agents"]

    Buyer --> MCP
    Buyer --> A2A
    Buyer --> REST
    MCP --> Serve
    A2A --> Serve
    REST --> Serve
    Serve --> Impl
    Impl --> Repo
    Repo --> DB
    Impl --> Ext
```

## Evidence that MCP and A2A grade identically

The AdCP conformance storyboards run once per protocol against the same
deployment, and the two summaries an in-network run writes —
`storyboard/summary_mcp.json` and `storyboard/summary_a2a.json` — carry the same
verdict: equal `passed`, `failed`, `skipped` and `not_selected_count`.

The agreement is stronger than the counts. A key-by-key comparison of the two
files differs only in `agent_url`, `tested_at`, and `total_duration_ms`. Every
graded field matches, including `failures` entry for entry in the same order and
`skipped_by_reason` bucket for bucket. Check it on any in-network run
(`test-results/innet_*`, last 10 kept) with:

```bash
uv run python -c "
import json, sys
run = sys.argv[1]
a = json.load(open(f'{run}/storyboard/summary_a2a.json'))
m = json.load(open(f'{run}/storyboard/summary_mcp.json'))
print(sorted(k for k in a if a[k] != m.get(k)))" test-results/<run>
```

The remaining failures are seller gaps, not protocol gaps: the runner grades
each one on both protocols, and each fails on both. A difference between MCP and
A2A in that file means something reached an implementation by two different
routes, the state `serve` exists to make unreachable.

## What differs by protocol

| | MCP | A2A | REST |
| --- | --- | --- | --- |
| Entry | `RegistryTool.run` ([`src/core/main.py`](../../src/core/main.py)) | `AdCPRequestHandler.on_message_send` → `_dispatch_skill` ([`src/a2a_server/adcp_a2a_server.py`](../../src/a2a_server/adcp_a2a_server.py)) | `_rest_handler` generates the route handler ([`src/routes/api_v1.py`](../../src/routes/api_v1.py)) |
| How the tool is named | the MCP tool name | `skill` in a DataPart | the route's path and verb |
| Where the payload comes from | the tool's argument object | `input` (or `parameters`) in that DataPart, decoded from a protobuf `Struct` | the JSON body, with templated path values merged over it — the path wins |
| Where the headers come from | `get_http_headers` | `AdCPRequestHandler._headers_of` reads `context.state["headers"]` | `request.headers` |
| Advertised shape | `_register_tool` publishes the DTO's `model_json_schema()` | `_derived_skills` builds the agent card's skills | `_rest_body_schemas` supplies the DTO schema for `openapi_extra` and the shared `REST_COMPONENT_SCHEMAS` |
| Success container | `ToolResult.structured_content` | an artifact DataPart on a Task | the HTTP body |
| Failure marker | a raised `AdCPToolError`, which FastMCP marks `isError` | `_dispatch_skill` maps `AdcpFailure` to `TASK_STATE_FAILED`. A successful call completes even if its business status is pending. | the HTTP status, from `AdcpErrorResponse.http_status` |

All three serialize the same response model with `to_wire`
(`src/core/tools/_wire.py`) is the one serializer, and it runs on success and
failure alike. A transport adds its marker and nothing else: no transport writes
a key into the body, and `_served` (`src/core/tools/_boundary.py`) stamps
`context` and `adcp_version` on the model instead.

### One renderer for every `401`

The credential decision happens inside `serve`, which holds the registry row
for the named tool, so `/mcp` has no auth gate in front of it and no transport
has a `401` of its own. A middleware in front of the mount cannot know which tool
the call names — the name sits inside the JSON-RPC body. `AuthChallengeResponder`
(`src/core/auth_middleware.py`) renders the challenge app-wide instead.
`app.add_middleware(AuthChallengeResponder)` in [`src/app.py`](../../src/app.py) registers it
as the outermost middleware. `adcp_error_code_in` reads the finished body
with one reader per container, so the same code answers every transport's refusal. The readers and the buffering rule are
in
[Request lifecycle § The ASGI middleware stack](request-lifecycle.md#the-asgi-middleware-stack).

### A2A message framing

An invocation is one DataPart carrying `{"skill": <name>, "input": {...}}`.
`on_message_send` calls `_parse_skill_invocation` in `src/a2a_server/adcp_a2a_server.py` to enforce two rules.

- **One skill per message.** The handler refuses a second skill DataPart whole
  as `InvalidRequestError` before anything runs, rather than treating it as a
  batch. The reason recorded there: the pinned 3.1.1 text describes an A2A
  invocation as one DataPart naming one skill and says nothing about batching,
  so a message naming two is malformed.
- **A text-only message names no skill, so the handler refuses it.** The
  handler records text parts on the Task's metadata, and they route nothing.
  Guessing a tool from text is a translation concern that belongs in front of
  this seam, with its own response and its own auth handling, so the handler
  does not do it.

An unknown or non-A2A skill raises `MethodNotFoundError`. `_dispatch_skill`
admits only registry rows with `a2a=True`. `_derived_skills` uses that same
filter, so the card cannot advertise a skill that dispatch refuses.

### A2A integers

`Part.data` is a protobuf `Struct`, which has no integer variant: every number
placed in it becomes a double, and comes back out of any `MessageToDict` as a
float (`86400` → `86400.0`). `A2A_WIRE_INTEGER_FIELDS` names the fields the
pinned schema types `integer`, and `restore_a2a_integer_types` coerces those
back on the JSON produced from the `Struct`
(`src/a2a_server/adcp_a2a_server.py`). In `src/app.py`, the composition root
applies `_restore_a2a_wire_integers` to the A2A route endpoints.

This is the one place adding a field needs A2A-specific work: an integer-typed
field you add to an A2A response reaches the buyer as a float until you add its
name to that set. Coercion fires only for a listed name holding a
whole-numbered float, so it never touches an unlisted or genuinely fractional
value.

### The agent card

`_derived_skills()` generates the card's skills from `TOOLS`
(`src/a2a_server/adcp_a2a_server.py`): `id` and `name` are the tool name,
`ToolSpec.advertised_description` supplies the same description MCP uses
from the pinned SDK or, for a deprecated tool, the request schema.
`tags` come from `DTO.TAGS` when present. All 14 registry rows carry
`a2a=True`, so the card advertises 14 skills whose names are exactly the tool
names. There is no hand-written skill list, and no skill on the card that
dispatch refuses.

`render_agent_card` adds the AdCP extension with `adcp_version` and
`protocols_supported` (by default `["media_buy"]`), plus one supported
interface with `protocol_binding="JSONRPC"`. The comment on `AgentInterface`
explains why the binding matters. An A2A 1.x client
(`@a2a-js/sdk`) selects its interface by the value and reports the agent
unreachable when the card omits it. The measurement used runner 14.0.0-rc.35,
which graded zero checks for that reason.

In `src/app.py`, `_install_agent_card_routes` serves the card at
`/.well-known/agent-card.json`. `_create_dynamic_agent_card` uses
`public_identity_for` to resolve the tenant from the request headers and
`describe_seller` to supply its **stored** URL. Deriving the URL directly
from `Host` would let callers rewrite it. The signed-request check
compares the URL a counterparty invoked against the published URL, and two
derivations mean two chances to disagree about a scheme, a port, or a trailing
slash.

## The tools a buyer can call

Each entry in `TOOLS` in [`src/core/tools/registry.py`](../../src/core/tools/registry.py)
binds one of the following 14 tools to MCP, A2A, and REST.

- **Discovery** — `get_adcp_capabilities`, `get_products`,
  `list_creative_formats`, `list_accounts`, `sync_accounts`
- **Media buy lifecycle** — `create_media_buy`, `update_media_buy`,
  `get_media_buys`, `get_media_buy_delivery`
- **Creative library** — `sync_creatives`, `list_creatives`
- **Task management** — `list_tasks`, `get_task_status`, `complete_task`

Nothing is MCP-only or A2A-only. `ToolSpec.requires_credential` derives
the default policy from the implementation's identity annotation.
`get_adcp_capabilities`, `get_products`, and `list_creative_formats` are public
by that test. The other eleven require a credential. Naming an `account`
requires one even on a public tool, and a tenant with a non-public
`brand_manifest_policy` requires one for a tool that accepts `brand`.

The registry is the authority on this list. Print the live one with:

```bash
uv run python -c "
from src.core.tools.registry import TOOLS
for name, spec in TOOLS.items():
    print(name, spec.rest.verb, spec.rest.path, 'a2a' if spec.a2a else '', spec.requires_credential())"
```

## Which agents this one talks to

```mermaid
flowchart LR
    Buyer["Buyer agent"] -->|MCP, A2A or REST| Sales["Prebid Sales Agent"]
    Sales -->|MCP client| Creative["Creative agent"]
    Sales -->|in-process service call| Gov["Policy and review agents\nsrc/services/ai/agents/"]
    Sales -->|adapter| AdServer["Ad server (GAM, mock, ...)"]
    Sales --> DB["PostgreSQL"]
```

The buyer talks to one public agent. The outbound calls make this a multi-agent
system, and only one of them is a protocol call:

- **The creative agent, over MCP.** In [`src/core/creative_agent_registry.py`](../../src/core/creative_agent_registry.py),
  `CreativeAgentRegistry._fetch_formats_operator` calls `list_creative_formats`
  on configured agents. It shares `call_operator_mcp_tool` with
  `preview_creative` and `build_creative`. The separate
  `_fetch_formats_raw_mcp` path sends the format query through `asend`.
  See [Outbound egress](../security/outbound-egress.md).
- **The policy and review agents** under `src/services/ai/agents/` are
  in-process service components, not tools. No registry row reaches them
  directly and no buyer can call them.

### Governance

There is no buyer-facing governance tool. `_get_adcp_capabilities_impl` in
`src/core/tools/capabilities.py` reads `seller.supported_protocols` from
`describe_seller`, just like the card. `DEFAULT_SUPPORTED_PROTOCOLS` in
`src/core/schemas/capability_declarations.py` supplies `["media_buy"]`
by default. The storyboard run above records the same absence on the buyer side. Its
governance storyboards skip with `missing_tool: sync_governance` and
`missing_tool: sync_plans`, identically on both protocols.

Governance-adjacent data and internal review exist instead.
`sync_accounts` persists `governance_agents`. In `src/core/tools/accounts.py`,
`_resolve_entry_changes` uses `_resolve_governance_agents` to preserve the
stored value when a buyer omits the field. Creative approval runs through
the internal review path below.

### Creative approval inside `sync_creatives`

```mermaid
flowchart TD
    In["sync_creatives request"] --> Fmt["Resolve the format\nCreativeAgentRegistry"]
    Fmt --> Backed{"Agent-backed format?"}

    Backed -- No --> Mode{"Tenant approval_mode"}
    Backed -- Yes --> Kind{"Generative format?"}

    Kind -- Yes --> Build["build_creative\non the creative agent"]
    Kind -- No --> Preview["preview_creative\nvalidation and preview"]

    Build --> Mode
    Preview --> Mode

    Mode -- auto-approve --> Approved["status = approved"]
    Mode -- ai-powered --> Pending["status = pending_review\n+ AI review deferred to after commit"]
    Mode -- require-human --> Pending2["status = pending_review\nworkflow step for a human"]

    Approved --> Save["Persist creative + assignments"]
    Pending --> Save
    Pending2 --> Save
```

In [`src/core/tools/creatives/_processing.py`](../../src/core/tools/creatives/_processing.py),
`_create_new_creative` and `_update_existing_creative` use the creative agent
for agent-backed formats. Generative builds call `build_creative` and skip
`preview_creative` because the build already supplies the output. An update
without a new prompt keeps the previous build.

Both paths use `_apply_approval_mode` to apply the tenant's approval policy.
In `ai-powered` mode it sets `pending_review` and calls `_defer_ai_review`
to submit the review after commit, so a rolled-back sync submits nothing.
