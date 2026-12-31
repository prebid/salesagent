"""Unsaved media packages for update_media_buy tests with a mocked unit of work.

Use the model so computed properties such as ``catalog_product_id`` read the current
``package_config``. A bare MagicMock invents a product ID even for an unlinked package,
which sends creative validation looking for a format contract that was never booked.

For tests of persistence, use ``MediaPackageFactory`` in ``tests/integration``.
"""

from typing import Any

from src.core.database.models import MediaPackage

#: The MediaPackage columns, from the model rather than transcribed from it.
_PACKAGE_COLUMNS: tuple[str, ...] = tuple(column.name for column in MediaPackage.__table__.columns)


def stub_package_row(**overrides: Any) -> MediaPackage:
    """Build an unsaved package and reject overrides outside the mapped columns.

    The configuration defaults to an empty dictionary. Other unset columns read as
    ``None``. For a product with no explicit format selection or booked contract,
    record the unrestricted contract that booking would have stored.
    """
    from src.core.format_resolver import BOOKED_FORMAT_CONTRACT

    unknown = set(overrides) - set(_PACKAGE_COLUMNS)
    if unknown:
        raise AttributeError(f"MediaPackage has no column(s): {', '.join(sorted(unknown))}")
    overrides.setdefault("package_config", {})
    row = MediaPackage(**overrides)
    config = row.package_config
    if (
        config
        and config.get("product_id")
        and not config.get("formats_to_provide")
        and BOOKED_FORMAT_CONTRACT not in config
    ):
        row.package_config = {**config, BOOKED_FORMAT_CONTRACT: {"format_ids": []}}
    return row
