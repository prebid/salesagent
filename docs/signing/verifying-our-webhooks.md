# Verifying our outbound webhooks

For counterparties receiving webhooks from this sales agent. It covers how our webhook
signatures are constructed, where to fetch the key that verifies them, and what the
deprecated HMAC scheme means for you.

Companion pages: [Signing posture and key discovery](posture-and-discovery.md), the
operator-facing [signing key runbook](../operations/signing-key-runbook.md), and
[Request signature architecture](../design/signature-architecture.md), which describes how
this agent mints, stores, and publishes the keys you verify against.

See [AdCP spec versions](../adcp-spec-version.md) to identify the seller’s webhook signing contract.

## What we send

Every AdCP webhook leaves this agent through one outbound boundary, so there is exactly
one answer to "how is this signed" regardless of which subsystem raised the event —
delivery notifications, creative status changes, order approvals, and the
proof-of-control challenge all take the same path.

Signed deliveries carry an RFC 9421 `Signature` and `Signature-Input` header.

**`content-digest` is always covered** — the webhook profile pins it, so a signature of
ours that does not cover the body digest does not exist. Verify the digest against the
bytes you received, not just the signature.

`content-type` is covered too, because we always send it explicitly rather than leaving
it to the HTTP client. A verifier that rejects a signature whose covered components omit
`content-type` is behaving correctly, and we do not produce one.

The bytes we sign are the bytes we send. The payload is serialized once and handed to the
signer and the socket unchanged — the signature never covers a re-encoding you did not
receive.

### The profile tag

We declare `webhook_signing.profile` in `get_adcp_capabilities`, and its value is
`adcp/webhook-signing/v1`. It is the same constant the signer emits as the `tag=`
parameter, so you can statically validate the declared profile against what arrives on
the wire — that match is the whole point of the field.

**`profile` is emitted only when `supported` is true.** The spec makes `supported` the
only required member of the block, and `supported: false` is a promise that no
`Signature` header will be sent at all. A declared profile alongside that would be a
claim about a header we never send, so we omit it. If you see `webhook_signing` without a
`profile`, check `supported` — the absence is deliberate and it means "we do not sign",
not "we sign with an unstated profile".

### Algorithms

`ed25519` and `ecdsa-p256-sha256`. `ed25519` is what we provision by default.

## Where to fetch the key

Two documents answer two different questions. Use the right one.

**Operator-side webhook signatures** — the ones this agent sends as itself — are verified
through the same chain as request signatures: `identity.brand_json_url` → brand.json →
`agents[].jwks_uri` → JWKS. See
[the walk](posture-and-discovery.md#key-discovery), including why a bare
`.well-known/jwks.json` lookup is not the discovery mechanism.

**Sell-side webhook delivery** is pinned by the publisher: `authorized_agents[].signing_keys[]`
in `<publisher-domain>/.well-known/adagents.json`. That pin is authoritative for exactly
that tuple and is **not** part of the request-signing chain.

Both are built from one query against the same publishable key set, so they cannot
disagree about which keys exist.

A revoked key stays published for a grace period and carries a revocation marker into
both documents. **Do not trust a key that carries the marker**, even though you fetched it
successfully — see
[Revoked keys stay published](posture-and-discovery.md#revoked-keys-stay-published-and-carry-a-marker).

## Legacy HMAC-SHA256, and its removal

Before RFC 9421 signing, webhook authentication was a shared secret: a receiver
registered `HMAC-SHA256` with a credential, and we signed deliveries with it. That path
still exists and is reachable only when a receiver explicitly registers for it. RFC 9421
is the default for every registration that declares no `authentication` block at all —
legacy is never a silent fallback.

`webhook_signing.legacy_hmac_fallback` tells you whether this build still has that arm.

**It is a property of the build, not a declaration.** No operator of this agent can turn
it on or off; it is derived from whether the legacy sending arm is present in the running
code. This matters for how you plan: it is a migration path you **wait out, not one you
opt out of**. There is no configuration flag to ask an operator for, and no per-tenant
setting that will change the answer.

The AdCP-legacy HMAC scheme is the 3.x fallback and is **removed in AdCP 4.0**. Three
consequences worth planning around now:

- A `Bearer` registration is answered with `Authorization: Bearer <credential>` and no
  body signature of any kind — not the legacy HMAC digest, and not an RFC 9421
  `Signature` header either. Registering an `authentication` block selects the legacy
  arm, and a delivery is authenticated one way or not at all.
- **Legacy scheme names are case-sensitive.** Use `Bearer` or `HMAC-SHA256`
  as defined in `enums/auth-scheme.json`. A registration naming anything
  outside that pair — `Basic`, or a lowercase `hmac-sha256` — is **refused**: nothing is
  dialled, nothing is delivered, and a log names the stored scheme so your operator
  contact can find the row. A registration that cannot be authenticated correctly is not
  authenticated incorrectly instead.
- **An HMAC credential shorter than 32 characters is refused, not signed with a weak
  key.** The pinned schema puts `minLength: 32` on `credentials`, and a shorter one earns
  the same zero-attempt refusal. A short shared secret is a password, not a signature.

A refusal is not a delivery failure you can retry into: it is a verdict on the stored
registration, and it stands until the registration is corrected.

### Migrating

Drop the `authentication` block from your webhook registration. That single change moves
you to RFC 9421 signing, because an absent `authentication` block IS the RFC 9421 arm.
Then verify against the JWKS reached by the walk above.

If you are looking for `docs/webhooks/migration-from-fragmented-senders.md`, that path is
named by a deprecation warning inside the `adcp` SDK's own `WebhookSender`. It points at
the SDK's documentation, it does not resolve in this repository, and this agent does not
emit it — our legacy arm calls the SDK's signing function directly and never constructs
that sender. If you see the warning, it came from your own SDK usage. This page is the
migration path for this agent.
