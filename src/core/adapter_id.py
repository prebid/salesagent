"""The ad-server adapter ids: what an ``adapter_config.adapter_type`` record may name.

A leaf module, importing only ``typing``, so the ORM model and the repositories can name an
adapter without importing ``src.adapters``, whose package ``__init__`` imports every adapter
(``ruff-layers.toml``). Each adapter class declares its own ``id`` as one of these
(``AdServerAdapter.id``); code outside the data layer compares against the class's ``id``.
"""

from typing import Final, Literal, TypeGuard, get_args

AdapterId = Literal["google_ad_manager", "mock"]
"""The id of an ad-server adapter, one per adapter class, with no aliases."""

# Each adapter's id, written once: the adapter class declares its ``id`` as this constant, and the
# data layer, which cannot import the class, compares against the same constant.
GAM_ADAPTER_ID: Final[AdapterId] = "google_ad_manager"
MOCK_ADAPTER_ID: Final[AdapterId] = "mock"


def is_adapter_id(raw: str | None) -> TypeGuard[AdapterId]:
    """Whether *raw*, a stored ``adapter_type``, names an adapter: exactly, in its own spelling.

    A pure check. The read that refuses a record naming anything else is
    ``AdapterConfigRepository.parse_adapter_id``.
    """
    return raw in get_args(AdapterId)
