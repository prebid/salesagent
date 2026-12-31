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

In the [grading release](../.storyboard-version), see
`dist/compliance/<grading-release>/protocols/media-buy/scenarios/pending_creatives_to_start.yaml`.
The synchronous create step checks that `status` is `completed` while
`media_buy_status` is `pending_creatives`. The task has finished even though
the buy still needs creatives. Older storyboards expected the two values
to match (#4908).

The `_dual_emit_media_buy_status` validator additionally backfills the
deprecated **body** `status` from `media_buy_status` for the deprecation
window; it never touches the wire top-level `status`. That backfill remains
live production code — it is the deprecation window, not a divergence from the
pin. Behavior is pinned by
`tests/bdd/features/BR-UC-002-media-buy-status-dual-emit.feature` and the
`then_dual_emit_media_buy_status` step in
`tests/bdd/steps/domain/uc002_create_media_buy.py` (see PR #1417).

## Wire negotiation

[`src/core/version_negotiation.py`](../src/core/version_negotiation.py)
derives `SERVED_ADCP_VERSION` from the major and minor components of the
SDK's spec version. The tool boundary echoes that release in `adcp_version`.
Use the full spec version for schema URLs and spec tags.

## Bumping the seller SDK

`tests/helpers/adcp_pin.py` reads the spec target from the installed wheel.
Review its changelog and update the SDK fixtures when that target changes.

1. Read the AdCP spec changelog for the target version.
2. Update the `adcp` pin in `pyproject.toml`.
3. `uv lock --upgrade-package adcp`. **`EXPECTED_SPEC_VERSION` now follows on its
   own** — it is `get_adcp_spec_version()`, so there is no constant to edit.
4. Refresh the vendored trust-root schemas and request-signing vectors,
   including their manifest, from the spec tag reported by the new wheel.

   ```bash
   uv run python -m tests.fixtures.adcp_schemas_pinned._refresh
   ```

5. Review the refreshed files. Run the checks for the schema directory,
   vector readers and vector manifest. They compare committed artifacts
   with the installed SDK's target. There is no separate version constant
   or README declaration to update.

   ```bash
   uv run pytest tests/unit/test_adcp_spec_version.py tests/unit/test_adcp_conformance_vectors_pin.py
   ```

6. If the seller changes AdCP major or minor versions, align the runner's `@adcp/sdk` dependency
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

[`tests/helpers/pinned_schema.py`](../tests/helpers/pinned_schema.py) selects
a schema source from the reference passed to it.

- **Unversioned references** such as `media-buy/get-products-request.json`
  select the installed SDK's plain schema tree. The `bundled/` subset omits
  some categories. The helper uses a `referencing.Registry` and a local
  `file://` URI for each schema's `$id` to resolve relative `$ref` values
  offline. `normalize_ref` rejects absolute URLs and site-rooted paths so
  callers cannot accidentally validate against a different release.
- **Version-prefixed references** such as
  `f"{EXPECTED_SPEC_VERSION}/adagents.json"` select the upstream documents
  under `tests/fixtures/adcp_schemas_pinned/<version>/`. The trust-root tests
  use these copies because the SDK's generated schemas can differ from the
  published documents, including the shape of `signing_keys[]`.
  `test_the_vendored_schema_tree_matches_the_pin` checks the directory name.

The older `tests/fixtures/adcp_schemas_pinned/enums/error-code.json` snapshot
has its own commit pin (`PINNED_SHA` in `_refresh.py`).
`tests/unit/test_pinned_fixture_id_convention.py` still checks its `$id`.
It is not a source for runtime errors. `CODE_TABLE` in
`src/core/errors/codes.py` reads the installed SDK's error metadata, including
recovery and suggestions. See [#1883](https://github.com/prebid/salesagent/issues/1883)
for the history of the separate snapshot.

## Related files

- `pyproject.toml` — SDK pin
- `tests/unit/test_adcp_spec_version.py` — vendored schema and signing-vector reader checks
- `tests/unit/test_adcp_conformance_vectors_pin.py` — conformance-vector pin guard
- `tests/fixtures/adcp_conformance_vectors/` — the vendored, sha256-pinned vectors
- `tests/helpers/pinned_schema.py` — single source of truth for schema-SHAPE resolution (the installed SDK's plain tree by default; the vendored tree only for a version-prefixed ref)
- `tests/helpers/adcp_pin.py` — derives `EXPECTED_SPEC_VERSION` from the installed SDK
- `tests/unit/test_pinned_schema_single_source.py` — pins that `pinned_schema.py` tracks the SDK's own version, not an independently vendored one
- `tests/helpers/adcp_schema_validator.py` — e2e request/response validation, delegates to `pinned_schema.py`
- `tests/fixtures/adcp_schemas_pinned/<version>/` — the spec repo's own trust-root documents at the SDK's spec tag, selected by a version-prefixed ref; consumer `tests/integration/test_trust_root_documents.py`. Pin-coupled: `test_the_vendored_schema_tree_matches_the_pin`
- `tests/fixtures/adcp_schemas_pinned/enums/error-code.json` — separate commit-pinned snapshot described above
- `.storyboard-version` and `tests/fixtures/adcp_storyboards_pinned/index.json` — grading release and offline snapshot
- `tests/storyboard/runner/package.json` — the TS conformance runner's `@adcp/sdk` pin; its spec target must share the seller and grading major.minor line. Guarded by `tests/storyboard/test_runner_sdk_pin.py`
- `docs/adcp-spec-version.md` — this document
