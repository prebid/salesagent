"""Readback is the authority for an uncertain GAM restoration reply."""

from builtins import ExceptionGroup
from collections.abc import Callable

from src.adapters.gam.utils.error_handler import GAM_CALL_ERRORS
from src.core.exceptions import AdCPGamUpdateError


def restore_and_verify[T](write: Callable[[], object], read: Callable[[], T], restored: Callable[[T], bool]) -> None:
    failure: Exception | None = None
    try:
        write()
    except GAM_CALL_ERRORS as error:
        failure = error
    try:
        observed = read()
    except Exception as verification:
        if failure is None:
            raise
        causes = ExceptionGroup("GAM restoration result unknown", [failure, verification])
    else:
        if restored(observed):
            return
        if failure is not None:
            raise failure
        raise AdCPGamUpdateError()
    raise AdCPGamUpdateError(internal_detail=causes) from causes
