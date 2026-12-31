# Webhook testing architecture

This document tells you how to write a test that grades outbound delivery —
webhooks, protocol notifications, approval callbacks, and MCP calls to another
agent. Read it before writing a test that otherwise patches an HTTP client.

The one rule behind everything here: **a test never patches the outbound
transport.** Delivery runs through
`src/core/security/outbound_http.py` (`send` / `asend`), and the test stands up
a real HTTP server on loopback for it to talk to. The assertions — how many
requests arrived, with which headers, carrying which bytes — then mean the same
thing whichever client library the seam uses, and they keep meaning it after the
seam changes. The `LocalOriginMixin` docstring in
`tests/harness/_mixins.py` explains why the old tests were fragile. One env
patched `requests.post` and another patched `httpx.Client`. Moving delivery to
the shared transport meant both tests would have needed rewriting during
the very migration they were meant to check.

## Where the pieces live

| File | What it gives you |
|---|---|
| [`tests/helpers/local_http_origin.py`](../../tests/helpers/local_http_origin.py) | The programmable HTTP origin: `run_local_origin()`, `LocalOrigin`, the response-mode factories |
| [`tests/helpers/local_mcp_origin.py`](../../tests/helpers/local_mcp_origin.py) | `run_mcp_origin()` — a real `fastmcp` server over TLS, with a per-tool invocation counter |
| [`tests/helpers/tls_material.py`](../../tests/helpers/tls_material.py) | `load_gen_test_tls()` loads the generator and `server_ssl_context()` builds a server context from the shared leaf |
| [`scripts/dev/gen_test_tls.py`](../../scripts/dev/gen_test_tls.py) | Generates and refreshes the one certificate authority (CA) and leaf every in-process TLS front reuses |
| [`tests/integration/conftest.py`](../../tests/integration/conftest.py) | The three fixtures: `local_origin`, `local_origin_tls`, `mcp_origin_tls` |
| [`tests/harness/_mixins.py`](../../tests/harness/_mixins.py) | `LocalOriginMixin` — the origin as an env capability, plus the webhook-test surface |
| [`tests/harness/_mixins.py`](../../tests/harness/_mixins.py) | `WebhookOutcomeRowsMixin` — reading back the delivery-log rows a sender wrote |
| [`tests/harness/_mixins.py`](../../tests/harness/_mixins.py) | `CircuitBreakerMixin` — driving `WebhookDeliveryService` and its breaker |
| [`tests/harness/egress.py`](../../tests/harness/egress.py) | `EgressHatchMixin` (hatch posture) and `FastOutboundBackoffMixin` (shorter backoff base) |
| [`tests/helpers/egress_backoff.py`](../../tests/helpers/egress_backoff.py) | `set_flags` sets the in-process egress policy |
| [`tests/helpers/egress_hatches.py`](../../tests/helpers/egress_hatches.py) | `ALLOW_PRIVATE_ENV` names `ADCP_OUTBOUND_ALLOW_PRIVATE` for settings loaded from the environment |
| [`tests/helpers/hmac_assertions.py`](../../tests/helpers/hmac_assertions.py) | Signature grading over the raw received bytes |
| [`tests/helpers/backoff_assertions.py`](../../tests/helpers/backoff_assertions.py) | Retry-spacing grading against one `(1.0, 2.0, 4.0)` constant |
| [`tests/e2e/_webhook_capture.py`](../../tests/e2e/_webhook_capture.py), [`tests/e2e/webhook_capture_service.py`](../../tests/e2e/webhook_capture_service.py) | The e2e receiver: a long-lived compose service with per-scenario capture keys |

## The programmable loopback origin

`run_local_origin()` (`tests/helpers/local_http_origin.py`) is a context
manager that binds a socket on loopback, serves `ProgrammableOriginHandler` on a
daemon thread, and yields a `LocalOrigin` — one object carrying both the control
surface (what the origin answers) and the request log (what it received).

```python
from tests.helpers.local_http_origin import run_local_origin

with run_local_origin() as origin:
    origin.respond_with(200)
    ...                                  # drive production against origin.base_url
    assert origin.hits == 1
    assert origin.last_request.json() == {"event": "delivery.update"}
```

### The port is always ephemeral

In `tests/helpers/local_http_origin.py`, `serve_in_thread` binds with
`port=0` by default. `run_local_origin` reads the kernel-assigned port from
`server.server_address[1]` into `origin.port`. Probing for a free port, closing
it, and rebinding it gives another xdist worker time to claim it. The integration
and BDD suites both use xdist. Reserve fixed ports for long-lived services with
well-known addresses, such as the e2e capture service.

Two details keep the origin from causing unrelated failures.

- **Match the client's address family.** `_server_class_for` uses the first
  answer from `getaddrinfo(host, None)`, just as the egress IP pin does.
  If a resolver returns `::1` first, an `AF_INET`-only server would listen
  on `127.0.0.1` while the pinned client dials `[::1]` and gets a connection
  refusal.
- **Set the backlog before binding.** `serve_in_thread` accepts
  `request_queue_size=128` and sets it on the server class before construction.
  `socketserver` reads the value at bind time. The later `setattr` calls
  for `server_attrs` come too late to change the backlog. The default
  backlog of 5 can cause `ConnectionResetError`
  during a burst of concurrent writes on a busy many-core machine while the
  same test passes on a quiet one.

### The five response modes

You program the origin through the `LocalOrigin` methods below. The handler
looks up `answer.mode` in `ProgrammableOriginHandler._SENDERS`. An unknown mode
raises `KeyError` at the origin, so a typo cannot silently select `fixed`.

| Mode | Program it with | What it produces, and what it is for |
|---|---|---|
| `fixed` | `respond_with(status, body=..., content_type=..., headers=...)` | One complete, length-declared response. `headers` is how a fixed origin says what a status cannot — `{"Retry-After": "5"}` on a 429 is the origin instructing the caller |
| `redirect` | `redirect_to(location, status=302)` | A `Location` to an arbitrary URL, a blocked one included. In `src/core/security/outbound_http.py`, `send` and `asend` rely on httpx's default and `guarded_async_client` sets `follow_redirects=False` explicitly. Check `hits == 1` to prove the client stopped at the redirect |
| `chunked` | `respond_chunked(total_bytes, chunk_size=...)` | `Transfer-Encoding: chunked` of `total_bytes`. With no declared length, the client must count bytes as it reads. In `src/core/security/outbound_http.py`, `_accumulate` stops the read when `_over_cap` detects more than `_MAX_RESPONSE_BYTES` (10 MiB) |
| `malformed` | `sends_malformed_body()` as a sequence entry | Valid headers, then a chunk-size line that is not a number. Clients classify this differently from a connection failure, so a retry policy that only handles connection failures drops it |
| `error` | `set_http_error()` on an env, or `close_without_responding()` | The origin records the hit, then closes the connection before a status line. The client raises a genuine transport error of its own making |

`respond_with` and `responds(...)` use `_checked_headers` to reject extra
headers in `_ORIGIN_OWNED_HEADERS`. The origin writes `content-type`,
`content-length`, `connection`, `transfer-encoding` and `location` itself.
Emitting one twice can cause a framing error that the client reports as a
protocol failure. Set the corresponding `OriginResponse` field when programming
the origin.

### Program a sequence, and why the last entry repeats

`LocalOrigin.respond_in_sequence(responses)` programs the replies.
`take_from_sequence` returns the next entry and repeats the last one forever.
An entry can be a `(status, body)` pair or an `OriginResponse` built by
`responds(...)`, `hangs_up()`, `sends_chunked_body(...)` or
`sends_malformed_body()`. This lets a test exercise recovery from a transport
fault as well as an HTTP error.

The repeating last entry is what lets you program the recovery point without
knowing how many attempts the caller makes:

```python
from tests.helpers.local_http_origin import hangs_up, responds

origin.respond_in_sequence([hangs_up(), responds(200)])
# whatever the retry policy does, attempt 1 gets a real transport fault and
# every later attempt gets a 200 — and `origin.hits` says how many there were.
```

### Read back what arrived

`ProgrammableOriginHandler._serve` calls `LocalOrigin.record` **before**
it delays the response or dispatches to a sender such as `_send_nothing`.
A timeout or a connection closed without a reply still counts as a hit.
Exact counts show whether the client followed a redirect, retried a 404, or
made another attempt. Inspect `LocalOrigin` and its `OriginRequest` entries
through these accessors.

| Accessor | Answers |
|---|---|
| `origin.hits` | How many requests arrived |
| `origin.paths` | The path of each, in order |
| `origin.requests` | Every `OriginRequest`, oldest first |
| `origin.last_request` | The most recent one, or a failed assertion naming the silence |
| `origin.payloads()` | Every body decoded as JSON |
| `request.json()` | The body that crossed the socket, decoded — not the object a caller passed |
| `request.headers` | The raw `http.client.HTTPMessage`, so lookups are case-insensitive as on the wire |
| `request.body` | The raw bytes, which is what you must recompute a signature over |

If a test patches a caller's `time.sleep`, the patch affects the whole process
because `import time` returns a shared module object. `local_http_origin.py`
binds `_sleep` at import so the patch cannot cancel the server's delay and
prevent a timeout.

## The TLS sibling and which CA to trust

The egress seam requires https unconditionally, so every front that production
dials in a test serves real TLS. All of them reuse **one** generated CA and leaf,
produced by `scripts/dev/gen_test_tls.py` into `.test-tls/` and reached only
through `tests/helpers/tls_material.py`. `load_gen_test_tls()` imports the
script by file path because it lives outside any package. `server_ssl_context()`
builds a `PROTOCOL_TLS_SERVER` context from `SERVER_CERT` and `SERVER_KEY`.
Reuse this material for every new test endpoint.

The generator's `SAN_DNS_NAMES` includes `adcp.test`, `*.adcp.test`,
`*.adcp-e2e.dev`, `localhost`, `agent.localhost`, `*.localhost` and the test
publishers' names. `SAN_IP_ADDRESSES` includes `127.0.0.1`, `127.0.0.2` and
`::1`. The second IPv4 loopback address lets a test prove that each host has
its own IP pin. Changing only the port would leave both origins on the same
pinned address.

### Choose the bundle by what the client is checking

- **Use `COMBINED_CERT` for `SSL_CERT_FILE`.** The variable replaces the
  process's default CA file. A private-CA-only file can break unrelated public
  HTTPS calls from the same process. In `scripts/dev/gen_test_tls.py`,
  `_refresh_trust_bundles` combines the system roots with the private CA and
  writes the same bytes to `COMBINED_CERT` and `CA_BUNDLE`.
- **Use `CA_CERT` for `--cacert` and `E2E_CA_BUNDLE`.** A caller checking one
  of the stack's own endpoints should trust only the stack's CA.

### The material refreshes itself

`ensure_test_tls()` refreshes the trust bundles on every call. By default it
reuses the CA and leaf unless `_is_current()` finds missing files, an
unreadable certificate or SAN extension, expiry within `RENEW_WITHIN` (7 days),
or a DNS name set that differs from `SAN_DNS_NAMES`.

Before regenerating, `ensure_test_tls` takes `_regeneration_lock` and checks
again in case another worker finished first. The file lock (`fcntl.flock` on
Unix, `msvcrt.locking` on Windows) keeps separate xdist processes from
interleaving CA and leaf writes. `_write` uses a temporary file and
`os.replace` via `_replace` so readers never see a partial file.

## The MCP-over-TLS origin

An HTTP origin grades address, redirect, and pinning behavior, because the
client makes those decisions before it exchanges a single MCP frame. Grading
what happens **after** a successful handshake takes more: a tool-level failure
only exists once the client has initialized a session and issued `tools/call`,
which means the origin has to speak MCP for real.
`run_mcp_origin()` (`tests/helpers/local_mcp_origin.py`)
serves a real `fastmcp` server through uvicorn over TLS on an ephemeral loopback
port, using the same generated leaf.

Two properties are worth knowing:

- **`run_mcp_origin` sets `origin.base_url` to end in `/mcp`**, so the MCP seam
  synthesizes no fallback candidate — one URL means one attempt budget, and an
  attempt count means what the test says it means.
- **`_recording` appends the tool name before calling the handler.** Even if
  the handler fails, `origin.invocations` and `origin.invocations_of(tool)`
  include the call. The count tells you whether a retry only reconnected or
  actually ran the tool body again. The return value alone cannot tell those
  apart.

## The three integration fixtures

| Fixture | Scheme | Notes |
|---|---|---|
| `local_origin` | http | Depends on no database — an egress test needs a remote, not a DB. Use it for refusal cases, where the point is that nothing ever dials the URL |
| `local_origin_tls` | https | Sets `SSL_CERT_FILE` to `COMBINED_CERT` by monkeypatch (function-scoped) and serves the generated leaf with verification on |
| `mcp_origin_tls` | https | Same trust, but yields a **factory**, not a started origin: only the test knows whether its tool succeeds, fails, or fails once |

All three are in `tests/integration/conftest.py`.

Loopback is a private-range address, which the seam refuses by default. Use
`set_flags(monkeypatch, private=True)` from `tests/helpers/egress_backoff.py`
to allow it. This is the same helper imported by
`tests/integration/test_outbound_http.py`. It calls `inject_limits` from
`tests/helpers/settings_injection.py` to set `adcp_outbound_allow_private` on
the settings object the client reads, even when the requested value is `False`.
This keeps a shell setting from silently deciding the test's outcome.

For settings loaded from the environment, `egress_hatch_env(private=...)` in
`tests/helpers/egress_hatches.py` supplies `ADCP_OUTBOUND_ALLOW_PRIVATE`.
There is no `insecure` parameter. Production ignores
`ADCP_OUTBOUND_ALLOW_INSECURE` and always requires HTTPS, so use a TLS origin
for any test that must reach the server.

### A worked MCP retry test

```python
async def test_transient_tool_failure_is_retried(self, mcp_origin_tls, monkeypatch, recorded_retry_sleeps):
    set_flags(monkeypatch, private=True)

    outcomes = iter([ValueError("transient tool failure"), {"served_on_attempt": 2}])

    def flaky() -> dict:
        outcome = next(outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    origin = mcp_origin_tls(flaky=flaky)

    result = await call_mcp_tool(agent_url=origin.base_url, tool="flaky", arguments={}, timeout=10, max_attempts=3)

    assert result.structured_content == {"served_on_attempt": 2}
    assert origin.invocations == ["flaky", "flaky"]   # the body re-ran, not just the dial
    assert len(recorded_retry_sleeps) == 1
```

The full test is
`TestToolFailureIsRetriedByReexecutingTheBody.test_transient_tool_failure_is_retried_and_the_tool_runs_twice`
in `tests/integration/test_mcp_client_util.py`. Its `recorded_retry_sleeps`
fixture records waits from both `src.core.utils.mcp_client` and
`src.core.security.outbound_http` in one list. A retry sleep that moves between
those modules stays observable.

## Drive a delivery from an env

`LocalOriginMixin` (`tests/harness/_mixins.py`) makes the origin a
capability of a harness env. Compose it and your env gets a running TLS origin, a
`webhook_url` that really answers, the programming setters, and the read-back
accessors.

### What it acquires, in order

`LocalOriginMixin._enter_pre` runs **before** the base binds the database and
configures mocks, because `CircuitBreakerEnv._configure_mocks` programs the
origin. In process it acquires resources in this order.

1. `trust_test_ca` in `tests/helpers/tls_material.py` points `SSL_CERT_FILE` at
   `COMBINED_CERT` for the env's lifetime. Other outbound work in the same
   scenario still trusts public roots.
2. `start_tls_origin` calls `_ready_server_context`, which runs
   `ensure_test_tls()` before starting the TLS origin.
3. The mixin opens the private-range hatch on the current settings object and
   in the environment. Read the settings first so a newly built object cannot
   take the temporary value as its original value. The environment patch keeps
   the hatch open if a step rebuilds the settings.

Each acquisition registers its cleanup immediately with `BaseTestEnv._guard`
in `tests/harness/_base.py`. A failed `__enter__` releases exactly what
started, newest first.

### The webhook-test surface

| Member | Does |
|---|---|
| `env.webhook_url` | The endpoint every webhook test targets — `https://127.0.0.1:<port>/webhook` in process |
| `env.set_http_status(code, text="")` | Answer every attempt with `code` |
| `env.set_http_sequence([...])` | Answer attempts in order, last entry repeating; entries are `(status, text)` pairs or full `OriginResponse` values |
| `env.set_http_error()` | Accept every attempt and drop the connection without answering |
| `env.reject_next(count, status=418)` | Fail the next `count` deliveries, then succeed |
| `env.delivery_attempts` | In process, all hits on the origin. Over e2e, attempts for one delivery since the trigger |
| `env.delivered_requests` | Every request, oldest first |
| `env.last_delivery` | The most recent request |
| `env.origin` | The `LocalOrigin` itself in process. Under e2e it raises `AttributeError` and names the accessors above |

`reject_next` defaults to a terminal, non-retryable 418 on purpose. A retryable
5xx (`_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}`,
`src/core/security/egress/attempts.py`) multiplies the request count by the
attempt schedule and adds real backoff per failure, so "the endpoint received
exactly 5 attempts" stops being countable.

### Which env for which production entry point

Pick the env by the function you mean to drive. None of them patches the
outbound transport.

| Env | Drives | Patches |
|---|---|---|
| `WebhookEnv` (`tests/harness/delivery_webhook.py`) | `deliver_webhook_with_retry` (`src/core/webhook_delivery.py`), through `env.call_deliver(...)` | The seam's `time.sleep` only |
| `CircuitBreakerEnv` (`tests/harness/delivery_circuit_breaker.py`) | `WebhookDeliveryService.send_delivery_webhook` (`env.call_send`) and `_send_webhook_enhanced` (`env.call_send_enhanced`) | The seam's `time.sleep` and the attempts module's `random.uniform` |
| `ProtocolWebhookEnv` (`tests/harness/protocol_webhook.py`) | `ProtocolWebhookService.send_notification`, through `await env.send(...)` | Shortened backoff base via `FastOutboundBackoffMixin` |
| `OrderApprovalWebhookEnv` (`tests/harness/order_approval_webhook.py`) | `_send_approval_webhook`, through `env.call_send_approval_webhook(...)` | Shortened backoff base via `FastOutboundBackoffMixin` |
| `MediaBuyPushRegistrationEnv` (`tests/harness/webhook_registration.py`) | The whole path from a buyer's `create_media_buy` / `update_media_buy` registration to the workflow step's delivery, driven by `env.complete_step(step)` | Inherited from the media-buy envs |

`ProtocolWebhookEnv.service` keeps **one** service instance per env because
"one service, two destinations" is only a statement a test can make if the
deliveries share an instance.

### Two composition rules

- **`FastOutboundBackoffMixin`** (`tests/harness/egress.py`) shortens the
  seam's backoff **base** to 0.01s for the env's lifetime, overriding neither the
  shape nor the jitter. Only an env whose tests do not observe the seam's sleep
  may compose it. `ProtocolWebhookEnv` and `OrderApprovalWebhookEnv` do; the two
  delivery envs must not, because they mock the seam's `time.sleep` and grade
  magnitudes against the `(1.0, 2.0, 4.0)` constant, so a shortened base
  silently invalidates those assertions rather than failing them.
- **`EgressHatchMixin.set_egress_hatches(private=...)`**
  (`tests/harness/egress.py`) is how an env that grades a refusal states
  its posture. It patches `get_settings().limits.adcp_outbound_allow_private` on
  the settings object, not the environment: the settings loader reads the
  environment once at startup, so an env-level `os.environ` patch is invisible
  mid-run.

### The shape of a delivery test

Enter the env, create the rows the delivery needs, program the origin, call
production, then assert on the returned verdict, the attempt count, and facts
read off the request that arrived.

```python
@pytest.mark.requires_db
async def test_exhausted_delivery_records_every_attempt(self, integration_db):
    with ProtocolWebhookEnv() as env:
        buy = env.make_media_buy()                    # the delivery log's FK target
        env.set_http_status(500, "boom")

        delivered = await env.send(media_buy_id=buy.media_buy_id)

        assert delivered is False
        assert env.delivery_attempts == MAX_ATTEMPTS
        rows = env.delivery_logs(buy.media_buy_id)
        assert rows[0].attempt_count == env.delivery_attempts
```

See `TestDeliveryLogParity.test_exhausted_row_counts_every_attempt_that_was_made`
in `tests/integration/test_protocol_webhook_egress.py` for the full test.

`WebhookOutcomeRowsMixin.make_media_buy` in `tests/harness/_mixins.py`
creates the row the foreign key needs.
`webhook_delivery_log.media_buy_id` references `media_buys`, and the writers
swallow the integrity error and log it — so a delivery-log assertion against a
media buy that does not exist grades zero rows and no exception.

## Assert a delivery

### Signatures, over the bytes that arrived

Recompute the HMAC over `request.body` — the raw bytes off the socket — never
over a fresh serialization of the payload dict. A recompute from the dict uses
whatever formula the test happens to pick, and can agree with a sender that
signed one serialization and transmitted another; that was a real defect, and a
local origin that does not check signatures cannot see it. In
`src/core/security/webhook_egress.py`, `prepare_signed_request` returns the
headers and the exact body bytes. Both `deliver_webhook` and `adeliver_webhook`
pass those bytes as `content=` without serializing the payload again.

`tests/helpers/hmac_assertions.py` holds the check once:

- `assert_signature_verifies_over_wire_body(request, secret)` —
  verifies `sha256=<hex>` over `f"{timestamp}.".encode() + request.body`.
  It names a missing header explicitly so an unsigned delivery reports a
  security failure instead of an `AttributeError` on `None`.
- `assert_delivered_unsigned(env)` — the negative twin. It asserts
  `delivery_attempts == 1` as well, because "no signature header" is vacuously
  true of a request that never happened.
- `SIGNATURE_HEADER` / `TIMESTAMP_HEADER` are the two header names
  AdCP 3.1.1 pins. Use the constants: a second string literal keeps passing
  after a header rename, which is the one way an absence assertion stops
  grading.

A non-ASCII payload is the honest input for this property: compact-but-
`ensure_ascii=False` serialization matches the signature for ASCII input and
diverges here, so only a non-ASCII body grades "transmit exactly the signed
bytes" rather than coincidental agreement
(`tests/integration/test_protocol_webhook_egress.py`, `TestSignedBodyIntegrity`).

### Retry spacing, by magnitude

`tests/helpers/backoff_assertions.py` grades the 1s/2s/4s schedule from one
constant, `BR_RULE_029_BASE_DELAYS`. Check the duration of each delay.
A ratio check also accepts 0.1/0.2/0.4, which doubles on each attempt but
retries ten times too fast.

`assert_backoff_schedule(durations, jitter=...)` takes the jitter
treatment from the caller:

- `jitter=<float>` when the env pins `random.uniform` — each delay must equal its
  base plus exactly that offset;
- `jitter=None` when the draw is live — each delay must fall in
  `[base, base + 1)` **and** at least one must differ from its base, which is
  what proves randomization applies.

`assert_backoff_schedule` grades a short run (two sleeps for three attempts)
against the matching prefix, never padding it.

### What the sender wrote down

`WebhookOutcomeRowsMixin.recorded_outcomes(media_buy_id, task_type=..., status=None)`
in `tests/harness/_mixins.py` reads `webhook_delivery_log` through
`DeliveryRepository.get_logs_by_webhook_id`. Use this helper in place of a raw
`select()` to keep both safeguards below.

- **`task_type` is required.** `media_buy_delivery.py` also writes
  `task_type="delivery_poll"` success rows on the same `media_buy_id`, so an
  unfiltered read lets "the sender recorded a success" pass on a row no sender
  wrote.
- **The read calls `session.expire_all()` first**, because senders commit through
  their own `get_db_session()` and the env-bound session otherwise answers
  from its identity map. `ProtocolWebhookEnv.delivery_logs` in
  `tests/harness/protocol_webhook.py` also expires the session before reading.

### Payload fields live under `result`

For a delivery report, read the report through
`CircuitBreakerMixin.delivered_result(request)` in `tests/harness/_mixins.py`.
AdCP 3.1.1 puts the report under `result`. Sending the report by itself as
the top-level POST body is invalid.

## Exercise the circuit breaker

In `src/services/webhook_delivery_service.py`,
`WebhookDeliveryService._deliver_to_config` keys each breaker by tenant and
endpoint (`f"{ctx.tenant_id}:{config.url}"`). `_configured_breaker()` reads
the thresholds from settings. `CircuitBreaker` defaults to 5 failures,
2 successes and a 60-second timeout. Its methods drive the three states in
`CircuitState`.

- `can_attempt()` moves an OPEN breaker to HALF_OPEN after the timeout.
  Calling it can therefore change the state a test is trying to inspect.
- `record_failure` opens a CLOSED breaker at the failure threshold and
  reopens a HALF_OPEN breaker immediately.
- `record_success` closes a HALF_OPEN breaker after `success_threshold`
  successes.

In `tests/harness/_mixins.py`, `CircuitBreakerMixin._breaker_for(endpoint_key)`
is the one place the harness accesses the private breaker dictionary. All
seeding helpers go through it. Use the public snapshot for assertions.

| Helper | Does | Why that form |
|---|---|---|
| `env.endpoint_key(tenant_id=None)` | Builds production's key for this origin | The port is only known at runtime, so a test cannot spell the key as a literal |
| `env.seed_breaker_failures(key, n)` | Calls `record_failure` n times | The breaker decides what n failures mean; assigning `failure_count` asserts against the test's own arithmetic |
| `env.set_breaker_state(key, "OPEN")` | Forces a starting state | A Given that names a state describes where the scenario starts |
| `env.elapse_breaker_timeout(key, seconds=61)` | Ages the last failure | Moves the clock, not the state, so production still performs the transition |
| `env.drive_breaker_transition(key)` | Calls `can_attempt()` for its side effect and discards the verdict | Asserting the verdict grades the gate's opinion of itself, which is unfalsifiable across a process boundary |
| `env.breaker_snapshot(endpoint_url=None)` | `(state, failure_count)` through `get_circuit_breaker_state` | The only read path: a private-dict read could report state production cannot surface |

Then observe the consequence at the endpoint, not the breaker: with the breaker
OPEN, a further send returns `False` and `env.delivery_attempts` does not move
(`tests/integration/test_delivery_service_behavioral.py`,
`test_service_skips_delivery_when_circuit_open`).

A BDD step may not touch breaker internals at all.
`tests/unit/test_architecture_bdd_wire_discipline.py`
(`test_no_private_circuit_breaker_state_in_steps`) forbids any step under
`tests/bdd/steps/` from indexing `service._circuit_breakers`, with a permanently
empty allowlist: breaker state is process-local and therefore unfalsifiable
across a process boundary, so a scenario claiming deliveries happen asserts the
delivery effect instead.

## The same scenario over e2e

A webhook scenario stays transport-independent because `@realize_e2e`
(`tests/harness/_realize.py`) wraps `LocalOriginMixin`'s members and
dispatches on `env.is_e2e` (`tests/harness/_base.py`) to a
per-method e2e realization instead of branching inside a step.

Under e2e, the Docker server cannot reach the runner's loopback.
`LocalOriginMixin._enter_pre` calls `register_capture_key()` for each scenario.
In `docker-compose.e2e.yml`, the long-lived `webhook-capture` service sits
behind `tls-proxy`, which has the `webhooks.adcp.test` alias.

`tests/e2e/_webhook_capture.py` separates delivery from test control.

- **Delivery.** `_e2e_capture_url` in `tests/harness/_mixins.py` calls
  `delivery_url_for(key)` to build `https://webhooks.adcp.test:8443/webhook/<key>`.
  A real delivery passes through the TLS proxy.
- **Readback and control.** `ReceivedView` reads and drains the same key with
  `GET` and `DELETE` on `/webhook/<key>`. `program_rejections` uses
  `POST /control/<key>`. These calls use the plain HTTP address from
  `_readback_base_url()` so a problem with readback is distinguishable from
  a delivery failure.

Keep `delivery_url_for` paired with `ReceivedView`. The in-network helpers
`delivery_url` and `captures` use `webhooks.adcp-e2e.dev` and the Compose
service name for readback. Both hosts reach the same receiver. Only the key
identifies the bucket, and an unknown key returns an empty capture list.

Before returning a fresh UUID key and a drained `ReceivedView`,
`register_capture_key()` calls `_assert_own_stack()`. The health check requires
a project name and compares it with `COMPOSE_PROJECT_NAME` when set.
`ReceivedView` fetches each read from the service. `clear()` uses
`_CaptureStore.drain` in `tests/e2e/webhook_capture_service.py` to clear both
parsed and raw captures atomically. A delivery arriving after the drain stays
available. A transport failure raises `WebhookReadbackError` so a broken
readback cannot pass as evidence of zero deliveries.

### What the control plane can and cannot express

In `tests/harness/_mixins.py`, `_e2e_set_http_status` and
`_e2e_set_http_sequence` program a run of rejections followed by success.
A sequence with mixed failure statuses or no final success raises an error
because approximating it would test a different scenario.

| In-process call | Over e2e |
|---|---|
| `set_http_status(2xx)` | A rejection run of length zero |
| `set_http_status(failing)` | A run of 1000 — finite but longer than any scenario's schedule |
| `set_http_sequence([(500, ""), (200, "")])` | One 500, then success. Repeat the failing pair N times to reject N deliveries |
| `set_http_sequence` with two different failure statuses, or ending on a failure | `NotImplementedError` |
| `set_http_sequence` with a full `OriginResponse` (hang-up, malformed body, delay) | `NotImplementedError` |
| `set_http_error()` | Reading `env.origin` raises `AttributeError` because the live service cannot simulate a hang-up this way |

**Read the bytes that arrived.** The capture service stores both the parsed
payload (`received`) and the original headers and body (`received_raw`).
In `tests/harness/_mixins.py`, `_e2e_delivered_requests` wraps the results of
`ReceivedView.raw()` in `_CapturedDelivery`. The older parsed-only reader
raised `AttributeError` for `.headers` and `.body` to avoid passing an
assertion on missing evidence. The current reader exposes both, so a signature
check can use the same received bytes in process and over e2e.

**Count retries within one delivery.** `_e2e_attempts_at_one_delivery` groups
receipts since the trigger by the first request's body bytes. That keeps a
second delivery from a background sweep out of `env.delivery_attempts`.
`_e2e_assert_retry_backoff_schedule` compares gaps between `received_at`
timestamps against `BR_RULE_029_BASE_DELAYS`, allowing for jitter and the
extra time spent on TLS, proxying and serialization. The receiver can measure
those gaps but cannot count the sender's calls to `random.uniform`.

For an intent with no live surface, use `e2e_unsupported(reason)` in
`tests/harness/_realize.py`. The `pytest_runtest_makereport` hook in
`tests/bdd/conftest.py` reports `E2EUnsupportedSetup` as a non-strict xfail
with the reason. The same scenario still runs on the in-process transports.
For example, `CircuitBreakerMixin.assert_no_retry_schedule_entered` reads
a process-local sleep mock. The breaker helpers, including
`assert_circuit_breaker_failure_recorded`, access the runner's service.
The live scheduler sends through `ProtocolWebhookService` and does not
consult that breaker.

One hermetic e2e module keeps an in-process loopback receiver
(`tests/e2e/_webhook_capture_loopback.py`) because it runs without the compose
stack and cannot resolve the alias.

## Write a webhook test

1. **Pick the production entry point** your test drives.
2. **Choose the env that drives it** from the table above. Add an env only if
   none drives your function.
3. **Compose `LocalOriginMixin`** if you are adding an env, and let `_enter_pre`
   acquire the origin. Register anything else you acquire with `_guard` on the
   line you acquire it.
4. **Point the configuration at `env.webhook_url`.** Build the row through the
   env. For HMAC, use `CircuitBreakerEnv.make_webhook_config` in
   `tests/harness/delivery_circuit_breaker.py` with
   `auth_type="HMAC-SHA256", auth_token=secret`. For
   `ProtocolWebhookEnv.make_config` in `tests/harness/protocol_webhook.py`,
   use `authentication_type="HMAC-SHA256", authentication_token=secret`.
   Neither accepts `secret=`. That parameter wrote to a column with no
   production writer and exercised an abandoned signing branch.
5. **Program the origin** with `set_http_status`, `set_http_sequence`,
   `set_http_error`, or `reject_next` — program the recovery point rather
   than counting attempts yourself.
6. **Call production** through the env method, and keep its return value: a
   sender's own verdict is part of the contract.
7. **Assert three things**: the verdict, `env.delivery_attempts`, and a fact off
   `env.last_delivery` (or the rows through `recorded_outcomes`). Use the shared
   helpers for signatures and backoff; do not hand-roll either.
8. **If the scenario runs over e2e too**, check the control-plane table: program
   it with `reject_next` or a single-status sequence, and read it back through
   the realize-aware accessors, never `env.origin`.

## Related documents

- [Outbound egress](../security/outbound-egress.md) — the one gateway, what it
  refuses, and how to add a call.
- [Egress gateway and the SDK boundary](egress-sdk-boundary.md) — what the `adcp`
  SDK owns and what this repo carries.
- [Test architecture](../../tests/CLAUDE.md) — the harness, the factories, and
  the wire-envelope assertion policy.
