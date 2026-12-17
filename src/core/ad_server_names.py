"""The ``adapter_type`` spellings that name Google Ad Manager.

A leaf module, with no imports, so the ORM model and the repositories can ask "is this record
GAM" without importing ``src.adapters``, whose package ``__init__`` imports every adapter. The
registry (``src/adapters/__init__.py``) checks at import that these are exactly its keys for
the GAM class. #2523 PR 2's ``AdServer`` enum replaces this module.
"""

#: Every ``adapter_type`` spelling the registry resolves to Google Ad Manager, lower-cased as
#: the registry's lookup is: the set a SQL filter on ``adapter_config.adapter_type`` matches.
GAM_ADAPTER_TYPES: frozenset[str] = frozenset({"gam", "google_ad_manager"})


def is_gam_adapter_type(adapter_type: str | None) -> bool:
    """Whether *adapter_type* names Google Ad Manager, in any registry spelling and letter case.

    The one answer to "is this record GAM", so ``gam`` and ``google_ad_manager`` agree
    everywhere, as they do where the adapter factory builds the adapter.
    """
    return adapter_type is not None and adapter_type.lower() in GAM_ADAPTER_TYPES
