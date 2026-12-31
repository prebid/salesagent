# Error architecture

Every buyer-facing error resolves through one mechanism. This page describes it: the one
code table, the two lanes an error can travel in, and the reason neither lane authors
its own text. Its companion, [Building a tool § Errors](../development/building-tools.md#errors),
states the rules for writing a raise site. Read this page when you add a code, decide
which lane a failure belongs in, or change how an error reaches the wire.

**Measured at:** `073987796`, 2026-09-18, against AdCP 3.1.1 (`adcp==6.6.0`).

## Contents

- [One table classifies every code](#one-table-classifies-every-code)
- [The code vocabulary is open; recovery is not](#the-code-vocabulary-is-open-recovery-is-not)
- [An error names its code by its class](#an-error-names-its-code-by-its-class)
- [Two lanes: a raised failure and an advisory](#two-lanes-a-raised-failure-and-an-advisory)
- [Neither lane authors text](#neither-lane-authors-text)
- [A code's group decides whether it also travels in a header](#a-codes-group-decides-whether-it-also-travels-in-a-header)
- [Field-level rejections travel in issues](#field-level-rejections-travel-in-issues)
- [retry_after is clamped once](#retry_after-is-clamped-once)
- [Worked case: format discovery](#worked-case-format-discovery)
- [Enforcement](#enforcement)

## One table classifies every code

`CODE_TABLE` ([`src/core/errors/codes.py`](../../src/core/errors/codes.py)) maps a code to the four things a buyer
needs with it: the recovery classification, the suggestion, the message, and the HTTP
status that signals the failure. Nothing else decides those four, and nothing decides
them per raise site.

At the measurement above the table held 128 entries from two sources. For the current population, follow `_build_code_table`.

The SDK supplied the vocabulary for 120 of them. `_load_published_codes` reads the 92
codes AdCP 3.1.1 publishes from the pinned bundle's `enums/error-code.json` through
`importlib.resources`, so the table cannot drift from the file it came from. The other
28 at that revision were the request-signature family, which `SignatureErrorCode` derives from
`adcp.signing.errors.REQUEST_TO_WEBHOOK_CODE`.

The remaining 8 at that revision belonged to this platform. `AppErrorCode` declares them with their
`CodeEntry` inline, so declaring a code and declaring what it means are one act — a
member with no entry raises `TypeError` at class creation.

The pin publishes the signature family in a file of its own,
`enums/request-signing-error-code.json`, whose `enumMetadata` carries each code's recovery and
suggestion ("SDKs MUST consume enumMetadata for recovery classification"). `_load_published_codes`
reads both files. The family keeps its 401, its `CodeGroup.SIGNATURE`, and a message per recovery
class (`SIGNATURE_MESSAGES` in `src/core/errors/signature_codes.py`): the pin's descriptions of
these codes name which verification step refused, and `transport-errors.mdx` forbids that detail
in a client-facing field.

For published codes, `recovery` and `suggestion` come from the pinned files.
Outside the signature family, `_build_code_table` takes the first available
message from two sources. It checks for an authored override where the
pinned text addresses implementers (nine overrides at the measurement above)
(`_AUTHORED_SPEC_MESSAGES` in `src/core/errors/codes.py`), then the pinned
`enumDescriptions` with the trailing `Recovery: …` clause stripped. The SDK is a cross-check here, as it is everywhere else.

`CodeEntry` refuses an empty suggestion or message, and a status outside 100..599, at
construction (`CodeEntry.__post_init__` in [`src/core/errors/_entry.py`](../../src/core/errors/_entry.py)). That check runs at the one place that
builds both the loaded and the authored entries, so no test and no raise site re-checks
non-emptiness.

The HTTP status belongs to the code, not to the class that raised it. `_HTTP_STATUS`
(`src/core/errors/codes.py`) maps the published codes this seller emits to a status
inside the band the pin fixes per code; a published code this seller never raises
resolves to 500. `AppErrorCode` members carry their status in their own entry.
`CODE_BY_VALUE` (`src/core/errors/codes.py`) is the same vocabulary keyed by the
wire string, which is how `AdcpErrorResponse.http_status`
(`src/core/schemas/_base.py`) turns a serialized code back into a status.

## The code vocabulary is open; recovery is not

AdCP 3.1.1 types `error.code` in `core/error.json` as a string rather than a closed
enum: the published codes are documentary, a sender may emit a code outside that set,
and a receiver decodes an unknown one by reading `error.recovery`. So a platform code
reaches the buyer verbatim, and nothing between the raise site and the envelope rewrites
a code.

That openness is what makes `recovery` the field with a closed set. `Recovery`
(`src/core/errors/_entry.py`) is a `StrEnum` of `correctable`, `transient`, and
`terminal` — the one transcription of the wire schema's closed set, and the one
vocabulary in this codebase for that axis.

## An error names its code by its class

`AdCPSalesAgentError` ([`src/core/exceptions.py`](../../src/core/exceptions.py)) is generic in its details class, so
each of the 77 concrete subclasses declares its exact detail type in its type parameter
and mypy rejects both a dict and a foreign detail class at every raise site.

An error names its code by its class. There is no second way and no exception:
`__init_subclass__` (`src/core/exceptions.py`) refuses at class creation a subclass
whose `_code` the table does not classify, and `__new__` (`src/core/exceptions.py`)
refuses to construct a class that declares none — which is what makes
`AdCPSalesAgentError` and `AdCPRequestSignatureError` abstract.

That rule used to read "by its class **or explicitly**, never both and never neither",
and `__new__` carried a second refusal for an `error_code=` on a class that already
declared one. Both halves existed for a single caller. `AdCPRequestSignatureError` was
the only class in the tree declaring no `_code`, so the RFC 9421 verifier was the only
raise site naming its own — which made the invariant a convention with one exception in
it rather than a property nothing can violate. The class is now the abstract parent of
the request-signature exceptions in `src/core/exceptions.py`. Each subclass in
`_SIGNATURE_ERROR_BY_CODE` declares its code, and `error_code` is off the constructor entirely.

The subclasses (28 at the original measurement) are **written out**, one class statement each, never generated from
`SignatureErrorCode`. The enum is derived from the SDK's taxonomy, so generating classes
from it would let an SDK upgrade rename this seller's public error classes — silently,
with no source line to change and no diff to review. Typed out, the same upstream change
is an `AttributeError` at import on the line that names the member.

`AdCPSalesAgentError.__init__` (`src/core/exceptions.py`) has no `message` parameter and no
`error_code` parameter. Its keyword-only parameters are `details`, `issues`, `field`,
`retry_after`, and `internal_detail`. `message`, `recovery`, `suggestion`, and
`status_code` are read-only properties that resolve from `CODE_TABLE` at every read
(`src/core/exceptions.py`). No instance can carry a value that disagrees with the
table by any route, assignment included, and `__str__` returns the property.

`adcp_error_for` (`src/core/exceptions.py`) is the one normalizer from an untyped
exception to a typed one. Every branch carries a type mapping and no text. A typed error
passes through unchanged. The SDK's `SignatureVerificationError` becomes the
request-signature class its `code` names, through the written-out
`_SIGNATURE_ERROR_BY_CODE` table (`src/core/exceptions.py`) — the one seam where a
code arrives as a string, because checks 1-13 run inside `adcp.signing.verifier` and it
reports which failed the only way it can. A pydantic `ValidationError` becomes
`AdCPInvalidRequestError` with a derived `field` and `issues[]`, and the function tests
for it before `ValueError`, which it subclasses. A plain `ValueError` becomes
`AdCPValidationError`, a `PermissionError` becomes `AdCPAuthorizationError`, and anything
else becomes `AdCPInternalError`.

## Two lanes: a raised failure and an advisory

There are exactly two ways an error reaches a buyer, and the response type says which.

| Lane | What the buyer gets | What builds it |
|---|---|---|
| Raised failure | `AdcpErrorResponse` — `status: "failed"`, the error at both `adcp_error` and `errors[0]`, and no tool payload | `AdcpErrorResponse.of` (`src/core/schemas/_base.py`), from the boundary's `failure_response` (`src/core/tools/_boundary.py`) |
| Advisory | The tool's own success response, carrying the failure in its declared `errors[]` array | `Error.of` / `Error.from_exception` ([`src/core/schemas/_base.py`](../../src/core/schemas/_base.py)) at the tool |

An implementation raises an `AdCPSalesAgentError` subclass and returns only on success.
The boundary records the fault, builds the response once, and raises `AdcpFailure`
(`src/core/exceptions.py`) — the one exception a transport catches. Each transport
adds only its own failure marker: an HTTP status, an MCP `ToolError`, or a failed A2A
task state. All three serialize the body with the same `to_wire` the success path uses.

An advisory is different in kind: the call succeeded, the response is the answer the
buyer asked for, and `errors[]` reports what the tool degraded to produce it. The pinned
response schema has to declare the array — it is per tool, not on the envelope — so the
lane exists only for tools whose schema carries `errors`.

### Which lane a failure takes

Ask whether the response the tool is about to return is still an answer. If the
operation produced its result, the failure is an advisory and the response stays a
success. If there is no result to return, raise.

Two consequences are worth stating, because both have gone wrong here before:

- A partial failure is a successful response. It does not become a failure because
  several entries failed; what kind of wrong an entry is decides the level, not how many.
  [Building a tool § Batch tools have two levels of failure](../development/building-tools.md#batch-tools-have-two-levels-of-failure)
  tabulates the batch case.
- A degraded success must say so. An empty result array with no `errors[]` entry claims
  the seller genuinely has nothing to return. Answering that shape when a dependency
  failed is the defect the advisory lane exists to prevent, and the buyer cannot detect
  it: the response validates, the status is `completed`, and nothing distinguishes
  "none exist" from "the source is unreachable".

Examples across six tools and one service show where each degraded section comes from.

- `get_adcp_capabilities` — `_get_adcp_capabilities_impl` in [`capabilities.py`](../../src/core/tools/capabilities.py)
  exposes the advisories `describe_seller` collects in [`seller_capabilities.py`](../../src/services/seller_capabilities.py).
- `get_media_buys` — `_persisted_value_advisory` describes unreadable stored values.
  `_get_media_buys_impl` returns the accumulated row advisories in [`media_buy_list.py`](../../src/core/tools/media_buy_list.py).
- `sync_accounts` — `_gate_failures_to_errors` and `_unmatched_settings_update_result`
  report per-account failures in [`accounts.py`](../../src/core/tools/accounts.py).
- `get_media_buy_delivery` — `get_media_buy_delivery` collects per-buy failures in
  `advisory_errors` in [`media_buy_delivery.py`](../../src/core/tools/media_buy_delivery.py).
- `list_creatives` — `_list_creatives_impl` returns `unreadable_status_advisories`
  in [`creatives/listing.py`](../../src/core/tools/creatives/listing.py).
- `list_creative_formats` — `CreativeAgentRegistry._report` and `_route_agent_failures`
  separate catalog failures from unresolved buyer references, as in the worked case below.
- The targeting-capabilities service builds property-list advisories in
  `build_property_list_unsupported_advisories` in [`targeting_capabilities.py`](../../src/services/targeting_capabilities.py).

## Neither lane authors text

Both lanes resolve the same three graded fields from the same table, and neither offers
a parameter for them.

On the exception, they are read-only properties (above). On the advisory, `Error`
(`src/core/schemas/_base.py`) narrows the SDK's `code: str` to `ErrorCodeT` while
carrying the parent's length constraints forward, and a `mode="before"` model validator
overwrites `message`, `suggestion`, and `recovery` from `CODE_TABLE`
(`Error._derive_graded_fields` in `src/core/schemas/_base.py`). `Error.of` takes `code`, `field`, `details`, and
`retry_after` and nothing else, so a call site cannot author a sentence — the name does
not exist to pass. `Error.from_exception` takes the typed exception that already knows
its code, so nothing can pair a code with another failure's details.

`frozen=True` alone does not close a derived field: measured against pydantic 2.12.5,
five routes overwrite one. So `model_copy`, `__replace__`, and `model_construct` each
re-validate instead (`src/core/schemas/_base.py`), which also means
`model_copy(update={"code": X})` correctly yields X's message rather than carrying the
previous one.

[ADR-010](../decisions/adr-010-graded-wire-fields-are-functions-of-the-code.md) is the
decision that a graded wire field is a function of the code. Its 2026-08-21 amendment
chose an AST guard banning `model_copy` over an override; the code ships the override
and no such guard exists in `.ast-grep/rules/`, so that amendment describes a path not
taken.

`internal_detail` is typed `BaseException | None` and holds the caught exception. It is
absent from `AdcpErrorResponse.of`, so it never serializes;
`.ast-grep/rules/internal-detail-is-an-exception.yml` refuses an authored string there in
every spelling, over `src/`, `scripts/`, and `tests/`.

A details block is a declared class, never a dict. `ErrorDetails.to_wire`
(`src/core/errors/details.py`) is the one projection and `_details_to_wire`
(`src/core/exceptions.py`) its one call site. `ErrorProblem`
(`src/core/errors/details.py`) carries a list of problems as structured facts —
`code`, `subject_type`, `subject_id`, `field`, `rejected_value`, `accepted_values` — and
declares no free-text field, so there is no slot for a sentence to move into.

## A code's group decides whether it also travels in a header

Most codes reach the buyer one way, inside the response envelope. The
request-signature codes reach the buyer twice. AdCP requires a refused signature to
name its code in a `WWW-Authenticate: Signature error="<code>"` header beside the
envelope that already carries it.

`CodeEntry.group` records which family a code belongs to. `CodeGroup` has two members:

- `GENERAL` is the default for a code that needs no special transport.
  Published general codes and platform codes take it.
- `SIGNATURE` marks the request-signature rows built by `_build_code_table`.

The fact lives on the code rather than on the reader that needs it.
`AuthChallengeResponder` reads an AdCP code off a finished response body, by which point
the exception class that knew the code's family is gone. A set of code strings held by
that renderer would work and would be one line, and it would also be a second vocabulary
that drifts from this table. A field named for what the code **is**, rather than for what
one reader does with it, keeps the dependency pointing at the table.

The wire gives no way to mark the family. `core/error.json` types `error.code` as an open
string, and `enums/error-code.json` does not publish the signature codes at all, so the
grouping has to be re-added on this side.

`AuthChallengeResponder` (`src/core/auth_middleware.py`) is the one renderer. It buffers a
JSON response, reads the AdCP code out of the finished body, and when
`CODE_TABLE[code].group` is `SIGNATURE` it sets the status to `401` and attaches the
challenge. A bearer refusal takes the same path and answers `Bearer` or
`Bearer error="invalid_token"`.

Three properties follow from putting this in one place:

1. **Every transport answers the same way.** MCP, A2A, and REST each wrote their own
   `401` before, and the three disagreed.
2. **A second renderer cannot win.** The responder strips any inbound
   `WWW-Authenticate` header unconditionally, then re-derives it from the body. Anything
   further in that writes its own challenge has it overwritten.
3. **The renderer knows nothing about tools.** Which tool a request called, and whether
   that tool requires a caller, is decided at the boundary where the name is available.

For how a signature refusal reaches the responder, see
[Request signature architecture](signature-architecture.md).

## Field-level rejections travel in issues

`issues[]` is the pin's structured field-level rejection map, and no raise site authors
an item's text. `ErrorIssue` (`src/core/errors/issues.py`) extends the SDK `Issue`,
takes no `message` parameter, derives the message from its `keyword` through
`_KEYWORD_SENTENCES` (`src/core/errors/issues.py`), and refuses a passed `message`
explicitly rather than leaving it to the extra mode: `message` is a required field on
the SDK parent, and production's `extra="ignore"` otherwise accepts one silently.

A pydantic error type becomes a JSON Schema keyword through `PYDANTIC_KEYWORD_MAP`
(`src/core/errors/issues.py`). At import, `_verify_keyword_map_is_total`
(`src/core/errors/issues.py`) verifies that the map is total in both directions over
`pydantic_core.ErrorType`: an unclassified member, or a stale entry pydantic no longer
defines, raises `RuntimeError` at import instead of failing later on a buyer's error
path. A member with no honest JSON Schema equivalent maps to `None`, which omits the
issue rather than naming a cause the seller cannot substantiate.

The pin asks for the same path twice, in two spellings, and one class owns both.
`JsonPointer` (`src/core/errors/issues.py`) renders RFC 6901 for `issues[].pointer`
and the JSONPath-lite form for the top-level `field`, and `pointer_to_field`
(`src/core/errors/issues.py`) is the translation the pin makes a MUST. The exception
derives `field` from `issues[0].pointer` in `__init__` when the caller passed none
(`src/core/exceptions.py`), so every reader of the error sees one value.

## retry_after is clamped once

The pin bounds `retry_after` at 1..3600 and requires a seller to stay inside it.
`RETRY_AFTER_MAX` and `clamp_retry_after` (`src/core/exceptions.py`) are the
one floor and ceiling, shared by the idempotency policy's rejection branches, the egress
attempt recorder, and the outbound error mapping. It is a spec constant, not an
operational knob, so it is deliberately not settings-tunable.

## Worked case: format discovery

Format discovery is where the advisory lane was first argued for, and it is the clearest
case: one tool aggregates over several creative agents, any of which can fail
independently while the rest answer.

`list_creative_formats` reads the pinned response schema's optional `errors` array
(`media-buy/list-creative-formats-response.json` in the 3.1 bundle declares
`errors: array of core/error.json`, with only `formats` required). The registry returns
a `FormatFetchResult` carrying formats, one advisory per failed agent, and — never
serialized — the failed agent URLs in the same order
(`CreativeAgentRegistry.list_all_formats_with_errors` in
[`src/core/creative_agent_registry.py`](../../src/core/creative_agent_registry.py)).
`_list_creative_formats_impl` in [`src/core/tools/creative_formats.py`](../../src/core/tools/creative_formats.py)
then decides the code and builds the response.

These product obligations are what the tests and the source comments cite. They are not
AdCP obligations: the pin permits the array and does not mandate it for this condition.

| Obligation | What it requires | Where it holds |
|---|---|---|
| FD-ERR-01 | A failed agent yields formats from the healthy agents plus one `errors[]` entry for the failed one | `CreativeAgentRegistry._report` records the failure, then `_list_creative_formats_impl` returns the routed `agent_errors` |
| FD-ERR-02 | All agents failing yields empty `formats` plus `errors[]`, never a bare empty array | `list_all_formats_with_errors` collects all failures. `_list_creative_formats_impl` omits `errors` only when the list is empty. |
| FD-ERR-03 | A registry that cannot be created raises `AdCPServiceUnavailableError`, so the failure takes the raised lane and the buyer gets `status: "failed"` | `_list_creative_formats_impl` handles failure of `get_creative_agent_registry` |
| FD-ERR-04 | Each entry is a spec `error.json` object with at least a code and a message | structural: `Error` derives the message from the code and `CodeEntry` refuses an empty one |
| FD-ERR-05 | All agents succeeding leaves `errors` absent | `_list_creative_formats_impl` (`errors=agent_errors if agent_errors else None`) |
| FD-ERR-06 | An agent whose catalog has entries the pinned schema cannot validate yields its conforming formats plus one `AGENT_FORMATS_DISCARDED` entry with `field="formats"`; a wholly discarded catalog is reported the same way, never as an empty success | `CreativeAgentRegistry.list_all_formats_with_errors`; the entries are validated one by one through `PeerFormat` |

Two further facts about this case matter more than the obligations.

**One internal cause, two buyer-facing conditions.** A failed agent means different
things depending on whether the request referenced it, and only the tool can tell —
the registry never sees the request. `_route_agent_failures`
(`src/core/tools/creative_formats.py`) splits them: when `req.format_ids` names a
format on the failed agent, the reference did not resolve, and the entry becomes
`REFERENCE_NOT_FOUND` with `field="format_ids"`; when nobody asked for it, the agent
merely failed during seller-side aggregation and the entry stays `AGENT_UNREACHABLE`
with `field="formats"`, naming the response section it degrades. AdCP 3.1.1 is explicit
about the first half — "Requested `format_id` doesn't exist, or referenced creative
agent is unavailable / not accessible. `error.field` MUST identify which typed parameter
failed to resolve" ([`list_creative_formats`, Error Handling, `REFERENCE_NOT_FOUND`](https://github.com/adcontextprotocol/adcp/blob/v3.1.1/docs/creative/task-reference/list_creative_formats.mdx#error-handling)).

Only `AGENT_UNREACHABLE` is split this way. `AGENT_FORMATS_DISCARDED` names an agent
that answered, so the referenced format may be among the ones it returned, and the entry
stays as it is.

The split is buyer-visible in `recovery`, which is the point: `AGENT_UNREACHABLE` is
`transient`, so retrying the same request may work, and `REFERENCE_NOT_FOUND` is
`correctable`, so retrying the same `format_ids` never does. Both derive from the code,
so the raise site authors neither.

**No advisory names the agent.** Every field of an `error.json` object is client-facing,
so nothing interpolates the caught exception or the seller-configured `agent_url` into
one. Correlation between an advisory and the agent that caused it travels on
`FormatFetchResult.failed_agent_urls`, parallel to `errors` and never serialized; the
raw cause goes to the server-side log.

**The admin helper is a separate path, and it degrades.**
`list_available_formats` (`src/core/format_resolver.py`) returns `[]` for every
failure, typed or not. A comment at the site records that as deliberate: its only caller
is the admin UI (`get_creative_formats` in `src/admin/blueprints/products.py`), which catches the SDK's
`adcp.exceptions.ADCPError` — a different class tree from `AdCPSalesAgentError` — so
propagating a typed error there reaches no buyer and turns a degrading page into a 500.
The obligations above are about the buyer-facing tool, not this helper.

## Enforcement

| What it holds | Mechanism |
|---|---|
| A class cannot name a code the table does not classify | `__init_subclass__` at class creation (`src/core/exceptions.py`) |
| An error cannot be built by a class that declares no code | `__new__` (`src/core/exceptions.py`) |
| A code table entry cannot be blank or carry a non-status | `CodeEntry.__post_init__` (`src/core/errors/_entry.py`) |
| Every pydantic error type is classified, or explicitly omitted | `_verify_keyword_map_is_total` at import (`src/core/errors/issues.py`) |
| A raise site cannot author message, recovery, or suggestion | no such parameter, on either lane; properties and a `mode="before"` validator |
| `internal_detail` cannot take a string | `.ast-grep/rules/internal-detail-is-an-exception.yml` plus mypy on `src/` |
| Business logic cannot construct a wire error directly | `tests/unit/test_architecture_no_error_construction_in_impl.py` — `Error(code=...)` literal construction under `src/core/tools/` and `src/adapters/`, with an empty cap dict, so a new site fails immediately; the sanctioned constructors are `Error.of` and `Error.from_exception` |
| Recovery values stay inside the pinned set | `tests/unit/test_architecture_error_recovery_enum_conformance.py` |
| The two authentication errors are the resolver's alone | `ruff-boundary.toml` TID251 |
| A failure body is a valid response envelope | `AdcpErrorResponse` is a declared response class; the pin requires `status` and `of` sets it |
