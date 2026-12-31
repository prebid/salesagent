"""Fill two plan-only requests in the runner's selected signing profile.

The published webhook storyboard already discovers its product. The signing
bundle also supplies complete operation bodies except for two runnable
create_media_buy probes. The seller parses the request before verification,
so a plan_id alone would test request validation. Keep the original plan,
headers, expected outcomes and all other documents, including the legacy
root vectors and the unroutable multiple-trailing-dots case.
"""

from __future__ import annotations

import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any

from tests.helpers.signing_vectors import create_media_buy_body, profile_document_vector_ids

# Only the two selected vectors that still need setup. An upstream repair
# must pass through unchanged, even if the document name stays the same.
_PLAN_ONLY = (
    "profile-3.2/positive/001-post-with-content-digest",
    "profile-3.2/negative/001-base64url-sf-binary",
)

#: The window every corrected ``create_media_buy`` body declares.
#:
#: FIXED, not ``now``-relative. Two reasons: the runner reads these files in a different
#: process from the one that generated them, and a corpus offered upstream must be
#: reproducible from its own bytes rather than from the clock of whoever ran the
#: generator.
#:
#: KNOWN CEILING: a seller that refuses a flight starting in the past will, after
#: 2027-01-04, answer these bodies on a business rule rather than on the signature. That
#: does not change what any vector grades HERE — the storyboard grades the HTTP status and
#: the ``WWW-Authenticate`` code, and an MCP seller answers a business rejection inside an
#: HTTP 200 exactly as it answers a success — but an upstream corpus should carry a
#: convention (a relative offset, or a per-release bump) rather than a literal. Raised in
#: the upstream issue.
_FLIGHT_START = "2027-01-04T00:00:00Z"
_FLIGHT_END = "2027-02-01T00:00:00Z"


def _create_media_buy_body(vector_id: str) -> dict[str, Any]:
    """Use the same payload as the seller's request-signing integration tests."""
    payload = dict(create_media_buy_body(vector_id))
    payload["start_time"] = _FLIGHT_START
    payload["end_time"] = _FLIGHT_END
    payload["brand"] = {"domain": "brand.example"}
    return payload


#: ``"body": "<json string>"`` — the ONE member :func:`correct_vector_text` rewrites.
#: ``(?:[^"\\]|\\.)*`` is a JSON string body: any character that is neither a quote nor a
#: backslash, or any backslash-escape, so an escaped quote inside the payload does not end
#: the match.
_BODY_MEMBER = re.compile(r'("body"\s*:\s*)"(?:[^"\\]|\\.)*"')


def correct_vector_text(vector_id: str, source: str) -> str:
    """Replace only an exact create stub. Preserve all other bytes."""
    request = json.loads(source)["request"]
    if not request["url"].endswith("/create_media_buy") or json.loads(request["body"]) != {"plan_id": "plan_001"}:
        return source
    body = json.dumps(_create_media_buy_body(vector_id), separators=(",", ":"))
    replaced, count = _BODY_MEMBER.subn(lambda m: m.group(1) + json.dumps(body), source, count=2)
    if count != 1:
        raise ValueError(f"{vector_id}: expected exactly one 'body' member, found {count}")
    return replaced


def _discard(tree: Path) -> None:
    """Get *tree* out of the way, WITHOUT needing permission to delete its contents.

    The in-network runner builds this tree from inside the container, where the process is
    root; a later host-side rebuild then runs as an ordinary user and ``shutil.rmtree``
    dies on the first root-owned file. Invisible in CI, where the uid matches both times,
    and reliably confusing locally — a raw ``PermissionError`` several frames inside
    ``shutil`` says nothing about containers.

    RENAMING is the fix, because it needs write permission on the PARENT directory rather
    than on the files: the parent is created by whoever ran first, but the rebuild only
    ever has to move a name within it. The renamed-aside copy is then deleted
    best-effort — it is garbage at that point, and failing to remove garbage must not fail
    a rebuild that has already succeeded.

    If even the rename is refused the parent itself is unwritable, which no amount of
    cleverness here fixes, so it is reported with the remedy instead of a stack trace.
    """
    # Sweep what earlier calls could not delete. A discard whose contents are root-owned
    # survives its own run's best-effort removal, so it is retried here — the first run
    # that HAS permission clears it, and the directory cannot grow without bound.
    for leftover in tree.parent.glob(f"{tree.name}.discarded-*"):
        shutil.rmtree(leftover, ignore_errors=True)
    if not tree.exists():
        return
    # A FRESH empty directory per call, not a name derived from the pid: two calls in one
    # process share a pid, so a pid-suffixed name collides with the caller's OWN
    # undeletable leftover and the rename fails ENOTEMPTY — which the handler below would
    # then report as an unwritable parent, blaming the wrong thing. Renaming ONTO an empty
    # directory is permitted, so mkdtemp gives a target that cannot collide.
    discarded = Path(tempfile.mkdtemp(prefix=f"{tree.name}.discarded-", dir=tree.parent))
    try:
        tree.rename(discarded)
    except OSError as exc:
        raise RuntimeError(
            f"cannot rebuild {tree}: its parent is not writable by this user ({exc}). "
            f"It was most likely written from inside a container as root — remove it with "
            f"`sudo rm -rf {tree}` and re-run."
        ) from exc
    shutil.rmtree(discarded, ignore_errors=True)


def corrected_compliance_tree(source: Path) -> Path:
    """Build a sibling copy of the bundle with the two signing probes completed.

    The whole compliance tree is copied, not just the vectors: ``--compliance-dir`` is
    the runner's root for storyboards, schemas and test-kits alike, so pointing it at a
    vectors-only directory would take every OTHER storyboard out of the run — which is
    the same false green, arriving as "fewer checks" instead of "wrong checks".

    Rebuilt from scratch on every call. A stale tree left by an earlier revision of this
    module would be graded as if it were current, which is exactly the
    measured-not-inferred rule the storyboard suite exists to hold.
    """
    dest = source.parent.parent / f"{source.parent.name}-corrected" / source.name
    _discard(dest)
    shutil.copytree(source, dest)

    vectors = dest / "test-vectors" / "request-signing"
    if not vectors.is_dir():
        raise FileNotFoundError(f"no request-signing vectors under {vectors}")
    ids = profile_document_vector_ids()
    for document in _PLAN_ONLY:
        path = vectors / f"{document}.json"
        source_text = path.read_text(encoding="utf-8")
        corrected = correct_vector_text(ids[document], source_text)
        if corrected != source_text:
            path.write_text(corrected, encoding="utf-8")
    return dest
