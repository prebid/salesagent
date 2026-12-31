"""Only the binding pricing terms need to survive a change to a catalog row."""

from typing import Any

from pydantic import BaseModel


def price_terms(options: list[Any]) -> list[dict[str, Any]]:
    return [option.model_dump(mode="json", exclude_none=True) for option in options]


def overlay_fields(overlay: BaseModel) -> dict[str, Any]:
    return overlay.model_dump(mode="json", exclude_unset=True)
