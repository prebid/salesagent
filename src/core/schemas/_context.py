"""One construction/assignment guard for boundary-stamped envelope context."""

from typing import Any, Self

from pydantic import model_validator


class BoundaryContextGuard:
    """The boundary stamps context; normal constructors and assignments refuse it."""

    @model_validator(mode="after")
    def _context_is_the_boundarys(self) -> Self:
        if self.__dict__.get("context") is not None:
            raise ValueError(
                "context is stamped by the boundary (src/core/tools/_boundary._served); a response is constructed without one"
            )
        return self

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "context":
            raise AttributeError(
                "context is stamped by the boundary (src/core/tools/_boundary._served); nothing else assigns it"
            )
        super().__setattr__(name, value)
