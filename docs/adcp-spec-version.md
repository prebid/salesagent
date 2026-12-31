# AdCP Spec Version

## Which release to use

The seller uses the Python SDK pinned in `pyproject.toml`. Read its spec
version for production types, served schemas and request-signing fixtures.
The storyboard job uses `.storyboard-version` for its compliance suite, test
kits, grading schemas and offline index. Advancing that release changes the
tests a seller faces without changing what the seller advertises.

```bash
SPEC=$(uv run python -c 'import adcp; print(adcp.get_adcp_spec_version())')
GRADING=$(cat .storyboard-version)
echo "Seller $SPEC, storyboard grading $GRADING"

git -C ~/projects/adcp show "v$SPEC:dist/schemas/$SPEC/<path>"
git -C ~/projects/adcp show "v$SPEC:docs/<path>"
git -C ~/projects/adcp show "v$GRADING:dist/compliance/$GRADING/<path>"
git -C ~/projects/adcp show "v$GRADING:dist/schemas/$GRADING/<path>"
```

Match the tag and directory version when citing a schema or storyboard.
Spec prose lives in the root `docs/` tree at the corresponding tag.

## Bumping storyboard grading

1. Set `.storyboard-version` to the published release in `major.minor.patch`
   form. Python tooling reads it via `scripts.audit.storyboard_spec.pinned_version(repo)`.
2. Use the SHA-256 verified bundle from `.github/actions/_adcp-bundle` in
   `tests/storyboard/runner/adcp-<version>/`, or set `ADCP_HOME` to the
   extracted release root. The offline audit can also read a clone containing
   the versioned compliance tree.
3. Run `uv run python tests/fixtures/adcp_storyboards_pinned/_refresh.py`.
   Review the gate and phase changes and commit the refreshed index.
   `tests/unit/test_storyboard_compliance_pin.py` checks it against the bundle.
4. Compare the cited steps in both releases before updating the storyboard
   `@source` refs and versioned paths in `tests/bdd/features/`. Include
   feature headers, untagged scenarios and test kits. Seller schemas and
   vendored signing vectors follow the Python SDK.
   Check moved steps in `docs/test-obligations/storyboard-wireability.yaml`.
   Run `uv run python scripts/audit/storyboard_binding_sweep.py --markdown`.
5. Run storyboard conformance on both MCP and A2A. Compare the named checks
   and skips as well as pass counts. A capability gate can change which
   checks are eligible. The runner verifies both release indexes before grading.
   The runner, seller SDK and grading bundle may target different patches
   on the same major.minor line. Review runner support for any new
   gate or check type before accepting a patch bump.
6. Refresh the [storyboard baseline](#storyboard-regression-gate) from that
   run. When the grading release changes, review the new passing steps and
   counts against the previous release before committing them with the pin.

## Storyboard regression gate

CI Summary requires Storyboard Conformance. For each of MCP and A2A,
`.storyboard-pass-floor` holds the runner's pass count and
`tests/storyboard/passing_steps.json` lists the passing steps by track,
scenario and step ID. The runner includes aggregate checks in its count, so
the two numbers can differ.

For the same `.storyboard-version`, every pass on the PR base must still
pass. A new pass cannot compensate for a failed, skipped or missing step.
The live pytest suite still checks failures against
`tests/storyboard/known_failures.txt`. Skips stay out of the ledger.
A release change can alter which checks are eligible. CI then requires
a fresh baseline matching the new release on both protocols.

Include improvements in the same PR. If the baseline lags the measured run,
CI puts `storyboard-baseline.patch` in the `storyboard-reports` artifact.
Apply it with `git apply storyboard-baseline.patch`, review the diff and
commit the changed files. To generate the update locally, use the
`storyboard/` directory from one complete in-network run. Replace the
example run name with the directory printed by the test script.

```bash
./run_all_tests.sh storyboard
uv run python -m scripts.ci.storyboard_baseline test-results/innet_311226_0131/storyboard --base origin/main --write
git diff -- .storyboard-pass-floor tests/storyboard/passing_steps.json
```

Use the target branch in place of `origin/main` for a stacked PR. Omit
`--write` to check without editing. A same-release regression against
the base stops generation before either file changes.

## `status` vs `media_buy_status` on media-buy responses

The SDK pin in `pyproject.toml` fixes the request/response
*type shapes* we build against. It does **not** always fix the graded
*behavior*. One field is worth spelling out: the `media_buy_status` dual-emit
on create-/update-media-buy responses.

The two fields are different namespaces and are **not** identical:

- top-level `status` is the PROTOCOL `TaskStatus` (`submitted` / `completed`),
  set by `TaskResultEnvelope._serialize`;
- `media_buy_status` is the DOMAIN status, mirrored by
  `_mirror_media_buy_status` (`src/core/schemas/_base.py`).

What the storyboards grade:

- **Then (3.1.0-beta.3):** the storyboard graded the body `status` as
  `field_value_or_absent` that MUST equal `media_buy_status` — the deprecated
  "both identical" model (#4908). Our wire deliberately diverged from it.
- **Now (at the pin):**
  `dist/compliance/<pinned version>/domains/media-buy/scenarios/pending_creatives_to_start.yaml`
  grades `media_buy_status` as `field_value` (the DOMAIN status, L176-179) and
  separately grades `status` as `field_value` `'completed'` (the PROTOCOL
  `TaskStatus`, protocol envelope, L180-183). There are ZERO
  `field_value_or_absent` checks in that file — which is the model our wire
  already implements.

The `_dual_emit_media_buy_status` validator additionally backfills the
deprecated **body** `status` from `media_buy_status` for the deprecation
window; it never touches the wire top-level `status`. That backfill remains
live production code — it is the deprecation window, not a divergence from the
pin. Behavior is pinned by
`tests/bdd/features/BR-UC-002-media-buy-status-dual-emit.feature` and the
`then_dual_emit_media_buy_status` step in
`tests/bdd/steps/domain/uc002_create_media_buy.py` (see PR #1417).
`tests/unit/test_adcp_spec_version.py` guards the SDK pin and the version
claims in this document — not this behavior.

## Wire negotiation

AdCP wire values for `adcp_version` are release-precision (`"3.0"`, `"3.1"`).
The SDK accepts patch-precision input for backwards compatibility but
normalizes to release-precision on the wire.

## Bumping the seller SDK

`tests/helpers/adcp_pin.py` reads the spec target from the installed wheel.
Review its changelog and update the SDK fixtures when that target changes.

1. Read the AdCP spec changelog for the target version.
2. Update the `adcp` pin in `pyproject.toml`.
3. `uv lock --upgrade-package adcp`. **`EXPECTED_SPEC_VERSION` now follows on its
   own** — it is `get_adcp_spec_version()`, so there is no constant to edit.
4. Re-vendor the **pinned schema tree** to the new version — the directory under
   `tests/fixtures/adcp_schemas_pinned/` is named for the spec version, and
   `test_the_vendored_schema_tree_matches_the_pin` fails until it matches. A stale tree
   grades our trust-root documents against the previous version's schemas while every
   version literal in production has already moved.
5. Re-vendor the request-signing conformance vectors and their `MANIFEST.json`:

   ```bash
   uv run python -m tests.fixtures.adcp_schemas_pinned._refresh
   ```

   Nothing to edit in that script first: `VECTORS_REV`, `VECTORS_SPEC_VERSION`,
   `VECTORS_SRC` and the root sets all derive from `EXPECTED_SPEC_VERSION` and
   `SPEC_REV`, which followed the wheel on their own. `tests/unit/test_adcp_conformance_vectors_pin.py`
   ties the vendored snapshot to the pin, so skipping the re-vendor fails CI rather
   than silently grading the verifier against the previous version's conformance data.
6. If the SDK changes major.minor lines, align the runner's `@adcp/sdk` dependency
   and lockfile in `tests/storyboard/runner/`. Run `npm ci` there and verify
   the CLI options and A2A signing support with `tests/storyboard/test_runner_sdk_pin.py`
   and the live suite.
7. If moving across protocol lines, review and update storyboard grading separately.
8. Run `make quality` and address Pydantic field/type changes.
9. Re-verify integration and BDD coverage.

Nothing needs updating for the served `$schema` values: `_SCHEMA_BASE`
(`src/core/signing/trust_root.py`) derives them from `adcp.get_adcp_spec_version()`, so
they move with the pin. They were literals until #1757, and the `$schema` assertion in
`tests/integration/test_trust_root_documents.py` graded only that the KEY was present —
so a bump would have left every trust-root document pointing at the previous version with
nothing to catch it.

## Pinned schema sources

Every JSON-schema-SHAPE consumer in the repo resolves through one module,
`tests/helpers/pinned_schema.py`, which reads the installed `adcp` SDK's own
"plain" tree (`adcp/_schemas/<major.minor>/`, sibling of the SDK's `bundled/`
subset). That tree moves automatically with the `pyproject.toml` SDK pin —
there is exactly one upstream pin for schema *structure* (request/response
shapes, `$ref` graphs, `required`/`properties`), and the CI guard above
(`tests/unit/test_adcp_spec_version.py`) keeps it honest. Consumers:
`tests/unit/test_adcp_contract.py`, `tests/helpers/adcp_schema_validator.py`,
and the schema-validating integration tests (`tests/integration/test_get_products_placement_schema.py`
and friends). The plain tree is deliberately used over `bundled/`: `bundled/`
only physically ships 8 of the SDK's 16 top-level categories (no `account/`,
`enums/`, `governance/`, etc.), so validating a task in a missing category
against `bundled/` alone would raise "not found" even though the schema
exists. `pinned_schema.py` resolves the plain tree's relative `$ref`s
(`../core/x.json`) by stamping each loaded schema with its own `file://` URI
(`path.as_uri()`) as its `$id`, wired through a `referencing.Registry`. It also
owns the single ref-normalization rule (`normalize_ref`): the only accepted
form is the category-qualified, version-root-relative one the SDK index itself
uses. An absolute URL or a site-rooted `/schemas/<version>/…` path raises rather
than being rewritten onto the pin — a ref in that form means the caller believes
it is grading something other than the pin, and quietly redirecting it hides
that.

A version-prefixed ref (`3.1.1/adagents.json`, spelled from
`EXPECTED_SPEC_VERSION` rather than as a literal) deliberately selects a SECOND
source instead: the vendored, version-namespaced tree at
`tests/fixtures/adcp_schemas_pinned/<version>/`, which holds the spec repo's own
documents fetched verbatim at tag `v3.1.1`. Of the 73 vendored files, 29 differ
STRUCTURALLY from the SDK's generated copies — including the trust-root
documents where `signing_keys[]` lives — which is why they are vendored at all,
and the spec-grounding gate is why they win for those documents. That tree is a
pin in its own right: `tests/integration/test_trust_root_documents.py` consumes
it, step 5 of the bump procedure re-vendors it, and
`test_the_vendored_schema_tree_matches_the_pin` fails until its directory name
matches the pin.

A THIRD root set survives in that same fixture directory, SHA-pinned rather than
version-pinned, for error-code **enumMetadata `suggestion` text**
(`tests/fixtures/adcp_schemas_pinned/enums/error-code.json`, at the upstream
commit recorded in its `_refresh.py` `PINNED_SHA`). It no longer has a content
reader. Its only one,
`tests/unit/test_architecture_error_suggestion_enum_conformance.py`, went with
the error-taxonomy suite #1721 deleted: `recovery`, `suggestion` AND `message`
are now LOADED per code by `CODE_TABLE` (`src/core/errors/codes.py`) from the
installed SDK wheel's own `enums/error-code.json`, so a loaded table cannot
drift from the file it came from and there is nothing left to grade. What still
reads the vendored copy is `tests/unit/test_pinned_fixture_id_convention.py`,
and only its `$id`.

Verified at migration time: the installed SDK's error-code enum is a strict
superset of the fixture's (92 vs. 64 codes, fixture-only set empty), and its
`recovery` classification is IDENTICAL across all 64 shared codes (0
divergences; 30 `AdCPSalesAgentError` subclasses graded, unchanged before/after).
Reproduce the fixture's code count: `uv run python3 -c "import json;
print(len(json.load(open('tests/fixtures/adcp_schemas_pinned/enums/error-code.json'))['enum']))"`
-> 64 (65 `enumMetadata` keys, one of which is `$comment`). Every other
error-code reader had already migrated off the fixture:
`tests/harness/transport.py` and
`tests/unit/test_architecture_error_recovery_enum_conformance.py` read through
`tests/helpers/pinned_schema.py` alongside the schema-shape consumers above,
and `scripts/verify_feature_error_codes.py` resolves through `CODE_TABLE` — the
codes a raise site can EMIT, which is the question the wire assertions it backs
ask. Only `suggestion` wording diverges (4 codes: `CREDENTIAL_IN_ARGS`,
`MEDIA_BUY_NOT_FOUND`, `PACKAGE_NOT_FOUND`, `REQUOTE_REQUIRED`) — with the last
reader gone, the reconciliation tracked as
[#1883](https://github.com/prebid/salesagent/issues/1883) now RETIRES this root
set rather than repointing it, which `test_the_fixture_set_is_not_empty` in
`tests/unit/test_pinned_fixture_id_convention.py` says in as many words. A spec
bump must still consider it separately from the schema-shape pin above.

## Related files

- `pyproject.toml` — SDK pin
- `tests/unit/test_adcp_spec_version.py` — CI guard
- `tests/unit/test_adcp_conformance_vectors_pin.py` — conformance-vector pin guard
- `tests/fixtures/adcp_conformance_vectors/` — the vendored, sha256-pinned vectors
- `tests/helpers/pinned_schema.py` — single source of truth for schema-SHAPE resolution (the installed SDK's plain tree by default; the vendored tree only for a version-prefixed ref)
- `tests/helpers/adcp_pin.py` — `EXPECTED_SPEC_VERSION`, the one constant the guards and the version-prefixed refs read
- `tests/unit/test_pinned_schema_single_source.py` — pins that `pinned_schema.py` tracks the SDK's own version, not an independently vendored one
- `tests/helpers/adcp_schema_validator.py` — e2e request/response validation, delegates to `pinned_schema.py`
- `tests/fixtures/adcp_schemas_pinned/<version>/` — the spec repo's own trust-root documents at the SDK's spec tag, selected by a version-prefixed ref; consumer `tests/integration/test_trust_root_documents.py`. Pin-coupled: `test_the_vendored_schema_tree_matches_the_pin`
- `tests/fixtures/adcp_schemas_pinned/enums/error-code.json` — SHA-pinned `enumMetadata` `suggestion` text with no content reader left (see "Pinned schema sources"); retired by the #1883 reconciliation — NOT a general schema-shape source
- `.storyboard-version` and `tests/fixtures/adcp_storyboards_pinned/index.json` — grading release and offline snapshot
- `tests/storyboard/runner/package.json` — the TS conformance runner's `@adcp/sdk` pin; its spec target must share the seller and grading major.minor line. Guarded by `tests/storyboard/test_runner_sdk_pin.py`
- `docs/adcp-spec-version.md` — this document
