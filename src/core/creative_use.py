"""Whether a creative can be used: the one rule every path that assigns or traffics a creative asks.

Two states refuse any use: ``error`` and ``rejected``. A creative in either is not trafficked,
whether it is newly assigned or already assigned to a buy being approved or pushed.

Archive refuses only NEW use. enums/creative-status.json (AdCP 3.2.7), ``archived``: "Creative has
been archived and is excluded from default queries", and the enum makes no archived creative
ineligible for delivery (it says that of ``suspended`` alone). So an archived creative keeps serving
on the packages it is already assigned to, and a new assignment of it is refused. The buyer
unarchives it by resending it through ``sync_creatives`` (``CreativeRepository.unarchive``).

The refusal is ``INVALID_STATE`` (enums/error-code.json: "Operation is not permitted for the
resource's current status"), one ``ErrorProblem`` per creative naming the state that refused it.
"""

from collections.abc import Collection, Iterable

from src.core.database.models import CREATIVE_ARCHIVED_STATUS, Creative
from src.core.errors.details import ErrorProblem, InvalidStateDetails
from src.core.exceptions import AdCPGoneError

#: The review states in which a creative is not trafficked at all.
_REFUSED_STATES = frozenset({"error", "rejected"})


def refused_state(creative: Creative, *, new: bool) -> str | None:
    """The state that refuses *creative* this use, or ``None``. *new* is a new assignment of it."""
    if creative.status in _REFUSED_STATES:
        return creative.status
    if new and creative.archived_at is not None:
        return CREATIVE_ARCHIVED_STATUS
    return None


def refuse_use(creatives: Iterable[Creative], *, field: str | None, kept: Collection[str] = ()) -> None:
    """Refuse, with ``INVALID_STATE``, the creatives that cannot be used here.

    *kept* names the creatives already assigned where this use puts them (an approval's replay,
    an update keeping an assignment): an archived one among them keeps serving. Every other
    creative is a new use.
    """
    refused = [
        (creative, state)
        for creative in creatives
        if (state := refused_state(creative, new=creative.creative_id not in kept)) is not None
    ]
    if refused:
        raise AdCPGoneError(
            details=InvalidStateDetails(
                problems=[
                    ErrorProblem(subject_type="creative", subject_id=creative.creative_id, rejected_value=state)
                    for creative, state in refused
                ]
            ),
            field=field,
        )
