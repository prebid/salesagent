# GAM request schemas

These are public Google Ad Manager WSDL metadata, with their original URLs,
raw source byte counts and SHA256 hashes in each version's manifest. The
checked-in XML trims trailing whitespace and has one final newline so the normal
repository hooks apply; its separate `bytes`/`sha256` fields grade those fixture
bytes, while `source_bytes`/`source_sha256` identify the public originals. The eight services
are the stand-in's declared surface. Their schemas are inline; this closure
has no external WSDL/XSD imports. Each file fits the normal large-file hook.

Validation derives the API version from the installed `googleads` client's
default. It uses that SDK's request packing, Zeep's renderer and the original
inline XSD, without HTTP or credentials. A missing fixture, changed hash or
version mismatch fails. Extra Python arguments are rejected before the SDK's
argument zip can truncate them. XSD-optional fields and arguments stay optional.
Documentation-only requirements and vendor behavior belong to observed cases;
this gate does not assert them or establish live GAM conformance.

To refresh offline, obtain the eight original `<Service>.wsdl` files from the
public metadata URLs for the API selected by the installed SDK, and place
them together in an archive directory. Then run:

```sh
uv run python -m tests.helpers.gam_wsdl --refresh-from /path/to/wsdl-archive
```

The command reads that local archive, verifies its selected-version inline
schemas and absence of external imports, and writes the fixtures and provenance
manifest with the same deterministic whitespace normalization. It makes no
network requests. Review the source URLs and fixture diff,
then run the offline harness checks through Cassini:

```sh
cassini run ci tests/harness/test_gam_wsdl.py
```

All target-network contract cases remain separate from this structural gate.
