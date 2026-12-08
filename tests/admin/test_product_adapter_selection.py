"""The actual connection selects both the product editor and its save path.

These are operator-only forms, reached through the real Flask app and PostgreSQL;
AdCP transports do not expose this authoring surface. No adapter is constructed.
"""

import copy
import json

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import select

from src.core.database.models import ProductInventoryMapping
from src.core.database.repositories.product import ProductRepository
from src.core.operator_errors import GENERIC_OPERATOR_MESSAGE, logged_failure_pattern
from tests.factories import AdapterConfigFactory, GAMInventoryFactory, ProductFactory, TenantFactory
from tests.factories.core import seed_property_tag_selection
from tests.helpers.admin_product_form import minimal_product_create_form, minimal_product_edit_form
from tests.helpers.admin_session import admin_auth_session

pytestmark = [pytest.mark.admin, pytest.mark.requires_db]

IMAGE_DECLARATION = {"format_kind": "image", "params": {"width": 300, "height": 250}}
PRODUCT_ID = "selected_connection_product"


@pytest.fixture
def product_seller(factory_session):
    def create(adapter_type="gam", *, legacy_adapter="mock", existing_product=False):
        tenant = TenantFactory(ad_server=legacy_adapter)
        selection = seed_property_tag_selection(tenant)
        if adapter_type is not None:
            AdapterConfigFactory(tenant=tenant, adapter_type=adapter_type)
        for inventory_id in ("12345", "67890"):
            GAMInventoryFactory(tenant=tenant, inventory_id=inventory_id)
        if existing_product:
            ProductFactory(
                tenant=tenant,
                product_id=PRODUCT_ID,
                format_ids=None,
                format_options=[IMAGE_DECLARATION],
                implementation_config={"targeted_ad_unit_ids": ["12345"]},
            )
        factory_session.commit()
        return tenant, selection

    return create


@pytest.fixture
def product_state(factory_session):
    """Durable, tenant-scoped state, refreshed after the route's separate transaction."""

    def read(tenant_id):
        factory_session.expire_all()
        product = ProductRepository(factory_session, tenant_id).get_by_id(PRODUCT_ID)
        if product is None:
            return None
        mappings = factory_session.scalars(
            select(ProductInventoryMapping).filter_by(tenant_id=tenant_id, product_id=PRODUCT_ID)
        ).all()
        return {
            "product_id": product.product_id,
            "name": product.name,
            "format_options": copy.deepcopy(product.format_options),
            "implementation_config": copy.deepcopy(product.implementation_config),
            "mappings": sorted((row.inventory_type, row.inventory_id, row.is_primary) for row in mappings),
        }

    return read


def _product_url(tenant_id, operation):
    suffix = "add" if operation == "add" else f"{PRODUCT_ID}/edit"
    return f"/tenant/{tenant_id}/products/{suffix}"


def _create_form(selection, **overrides):
    return minimal_product_create_form(
        selection,
        product_id=PRODUCT_ID,
        format_options=json.dumps([IMAGE_DECLARATION]),
        **overrides,
    )


@pytest.mark.parametrize("operation", ("add", "edit"))
@pytest.mark.parametrize(
    ("adapter_type", "legacy_adapter", "editor"),
    (
        ("google_ad_manager", "google_ad_manager", "gam"),
        ("mock", "mock", "mock"),
        ("google_ad_manager", "mock", "gam"),
        ("gam", "mock", "gam"),
        ("mock", "google_ad_manager", "mock"),
        ("kevel", "google_ad_manager", "generic"),
        ("triton", "google_ad_manager", "generic"),
        ("triton_digital", "google_ad_manager", "generic"),
        ("broadstreet", "google_ad_manager", "generic"),
    ),
)
def test_product_editor_uses_the_registered_connection(
    product_seller, admin_client, operation, adapter_type, legacy_adapter, editor
):
    tenant, _ = product_seller(adapter_type, legacy_adapter=legacy_adapter, existing_product=operation == "edit")
    admin_auth_session(admin_client, tenant.tenant_id)

    response = admin_client.get(_product_url(tenant.tenant_id, operation))

    assert response.status_code == 200, response.data[:2000]
    page = BeautifulSoup(response.data, "html.parser")
    assert (page.select_one('[name="targeted_ad_unit_ids"]') is not None) is (editor == "gam")
    assert (page.select_one('.adapter-product-config[data-adapter-type="mock"]') is not None) is (editor == "mock")
    assert page.select_one('[name="format_options"]') is not None


@pytest.mark.parametrize("adapter_type", ("google_ad_manager", "gam"))
def test_gam_connection_creates_and_edits_numeric_inventory(product_seller, admin_client, product_state, adapter_type):
    tenant, selection = product_seller(adapter_type)
    admin_auth_session(admin_client, tenant.tenant_id)
    url = _product_url(tenant.tenant_id, "add")

    created = admin_client.post(url, data=_create_form(selection, targeted_ad_unit_ids="12345"))

    assert created.status_code == 302, created.data[:2000]
    initial = product_state(tenant.tenant_id)
    assert initial["product_id"] == PRODUCT_ID
    assert initial["format_options"] == [IMAGE_DECLARATION]
    assert initial["implementation_config"]["targeted_ad_unit_ids"] == ["12345"]
    assert initial["mappings"] == [("ad_unit", "12345", True)]

    edit_url = _product_url(tenant.tenant_id, "edit")
    refused = admin_client.post(
        edit_url, data=minimal_product_edit_form(name="Must not persist", targeted_ad_unit_ids="not-numeric")
    )

    assert refused.status_code == 302
    rejection_page = admin_client.get(refused.location)
    assert b"Invalid ad unit IDs" in rejection_page.data
    assert product_state(tenant.tenant_id) == initial

    edited = admin_client.post(
        edit_url, data=minimal_product_edit_form(name="Updated selected inventory", targeted_ad_unit_ids="67890")
    )

    assert edited.status_code == 302, edited.data[:2000]
    final = product_state(tenant.tenant_id)
    assert final["name"] == "Updated selected inventory"
    assert final["format_options"] == [IMAGE_DECLARATION]
    assert final["implementation_config"]["targeted_ad_unit_ids"] == ["67890"]
    assert final["mappings"] == [("ad_unit", "67890", True)]


def test_gam_connection_rejects_invalid_create_without_storing_a_product(product_seller, admin_client, product_state):
    tenant, selection = product_seller()
    admin_auth_session(admin_client, tenant.tenant_id)

    response = admin_client.post(
        _product_url(tenant.tenant_id, "add"), data=_create_form(selection, targeted_ad_unit_ids="not-numeric")
    )

    assert response.status_code == 200
    assert b"Invalid ad unit IDs" in response.data
    assert BeautifulSoup(response.data, "html.parser").select_one('[name="targeted_ad_unit_ids"]') is not None
    assert product_state(tenant.tenant_id) is None


@pytest.mark.parametrize("adapter_type", ("mock", "kevel", "triton", "triton_digital", "broadstreet"))
def test_non_gam_connection_uses_the_existing_generic_save_path(
    product_seller, admin_client, product_state, adapter_type
):
    tenant, selection = product_seller(adapter_type, legacy_adapter="google_ad_manager")
    admin_auth_session(admin_client, tenant.tenant_id)

    created = admin_client.post(
        _product_url(tenant.tenant_id, "add"), data=_create_form(selection, targeted_ad_unit_ids="not-gam-inventory")
    )

    assert created.status_code == 302, created.data[:2000]
    initial = product_state(tenant.tenant_id)
    assert initial["format_options"] == [IMAGE_DECLARATION]
    assert initial["mappings"] == []
    assert "not-gam-inventory" not in initial["implementation_config"].get("targeted_ad_unit_ids", [])

    edited = admin_client.post(
        _product_url(tenant.tenant_id, "edit"),
        data=minimal_product_edit_form(name="Generic update", targeted_ad_unit_ids="still-not-gam-inventory"),
    )

    assert edited.status_code == 302, edited.data[:2000]
    final = product_state(tenant.tenant_id)
    assert final["name"] == "Generic update"
    assert final["implementation_config"] == initial["implementation_config"]
    assert final["mappings"] == []


@pytest.mark.parametrize("operation", ("add", "edit"))
@pytest.mark.parametrize("method", ("get", "post"))
@pytest.mark.parametrize("adapter_type", (None, "unregistered", "creative_engine"))
def test_product_authoring_refuses_a_missing_or_unsupported_connection(
    product_seller, admin_client, product_state, operation, method, adapter_type
):
    tenant, selection = product_seller(adapter_type, legacy_adapter="mock", existing_product=operation == "edit")
    admin_auth_session(admin_client, tenant.tenant_id)
    before = product_state(tenant.tenant_id)
    form = _create_form(selection) if operation == "add" else minimal_product_edit_form(name="Must not persist")

    response = admin_client.open(
        _product_url(tenant.tenant_id, operation),
        method=method.upper(),
        data=form,
        headers={"Accept": "application/json"},
    )

    assert response.status_code == (409 if adapter_type is None else 500), response.data[:2000]
    envelope = response.get_json()
    assert envelope["success"] is False
    if adapter_type is None:
        assert envelope["error"] == "No adapter configured. Choose an ad server adapter first."
    else:
        assert logged_failure_pattern(GENERIC_OPERATOR_MESSAGE).fullmatch(envelope["error"])
        assert adapter_type not in envelope["error"]
    assert product_state(tenant.tenant_id) == before


@pytest.mark.parametrize("operation", ("add", "edit"))
def test_selected_product_editor_keeps_reverse_proxy_urls(product_seller, admin_client, operation):
    tenant, _ = product_seller(existing_product=operation == "edit")
    admin_auth_session(admin_client, tenant.tenant_id)

    response = admin_client.get(_product_url(tenant.tenant_id, operation), environ_overrides={"SCRIPT_NAME": "/seller"})

    assert response.status_code == 200, response.data[:2000]
    page = BeautifulSoup(response.data, "html.parser")
    assert page.select_one('[name="targeted_ad_unit_ids"]') is not None
    assert page.select_one(f'a[href="/seller/tenant/{tenant.tenant_id}/products/"]') is not None
    scripts = "\n".join(script.get_text() for script in page.find_all("script"))
    assert 'window.scriptRoot = "/seller"' in scripts
