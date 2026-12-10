"""Factories for the package values passed to ad-server adapters."""

import factory

from src.core.schemas import MediaPackage


class AdapterPackageFactory(factory.Factory):
    class Meta:
        model = MediaPackage

    package_id = factory.Sequence(lambda n: f"adapter_package_{n}")
    name = "Adapter package"
    product_id = "adapter_product"
    delivery_type = "non_guaranteed"
    cpm = 5.0
    impressions = 10000
