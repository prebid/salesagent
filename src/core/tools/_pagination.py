"""Offset cursors for ordered seller queries."""

from src.core.errors.details import ValidationDetails
from src.core.exceptions import AdCPInvalidRequestError

#: core/pagination-request.json's own default for ``max_results``, applied when the buyer
#: sends no pagination object at all.
DEFAULT_MAX_RESULTS = 50

#: What this seller's opaque pagination cursor carries, and nothing else. The buyer never
#: parses a cursor — core/pagination-request.json calls it "Opaque" — so the encoding is
#: the seller's business; prefixing it means a value from somewhere else is recognisably
#: not ours instead of being read as an offset by coincidence.
_CURSOR_PREFIX = "off:"


def cursor_for_offset(offset: int) -> str:
    """The opaque cursor naming where the next page starts."""
    return f"{_CURSOR_PREFIX}{offset}"


def offset_from_cursor(cursor: str | None) -> int:
    """Where the requested page starts: 0 for no cursor, otherwise the cursor's offset.

    A cursor this seller did not mint is REFUSED rather than treated as the first page.
    Silently restarting would answer a paging request with page one, which a buyer walking
    pages cannot distinguish from a genuine page and would read as a duplicate of results
    it already has. INVALID_REQUEST is the pinned code for a malformed request value.
    """
    if cursor is None:
        return 0
    remainder = cursor.removeprefix(_CURSOR_PREFIX) if cursor.startswith(_CURSOR_PREFIX) else None
    if not remainder or len(remainder) > 18 or not remainder.isascii() or not remainder.isdecimal():
        raise AdCPInvalidRequestError(
            field="pagination.cursor",
            details=ValidationDetails(rejected_value=cursor),
        )
    return int(remainder)
