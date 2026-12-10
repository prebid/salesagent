"""The one way a seeder puts a product in a tenant's catalogue.

A product is never one row. It is a ``Product`` plus the ``PricingOption`` that makes it
quotable, and a catalogue missing the second half is a catalogue that answers
``get_products`` with prices nobody can buy at. Three seeders each spelled that pair out
in full -- the CI tenant, the CI isolation tenant and the storyboard tenant -- so a field
added to either row had to be found in three places, and the day one copy was missed the
symptom surfaced storyboards later as a conformance gap rather than as a seeding error.

The spec dict each seeder already writes is the input, unchanged; what moved here is the
operation.

A product names only publishers whose adagents.json authorizes this agent (#1845), so the
publisher backing a seeded catalogue is seeded here too: :func:`seed_verified_website`
stores a document for a publisher the seeder controls, through the ingest service's apply
half, without fetching it.
"""

from __future__ import annotations

from typing import Any

from adcp.types.domains.core.product_format_declaration import ProductFormatDeclaration as LibraryFormatDeclaration
from pydantic import TypeAdapter
from sqlalchemy import select

from src.core.database.models import Product, ProductPublisherSelection
from src.core.database.repositories.publisher import PublisherRepository
from src.core.helpers.adapter_helpers import tenant_connection
from src.services.tenant_provisioning import ProductSpec, seeded_product, whole_publisher_selectors

#: The canonical creative agent, which the pin names as the namespace for IAB-standard
#: ``v1_format_ref`` entries (core/product-format-declaration.json, "AAO-hosted convention").
AAO_CREATIVE_AGENT_URL = "https://creative.adcontextprotocol.org"


def canonical_declaration(format_kind: str, v1_format_id: str, **params: Any) -> LibraryFormatDeclaration:
    """One canonical format declaration that asserts its legacy projection.

    Seeders author products canonically (core/product.json: "New products MUST author
    canonical format_options[] ... Do not author a new product from format_ids alone"). The
    ``v1_format_ref`` is the seller's assertion of the named format this declaration is, so
    a legacy buyer is served ``format_ids`` derived from it.
    """
    return TypeAdapter(LibraryFormatDeclaration).validate_python(
        {
            "format_kind": format_kind,
            "params": params,
            "v1_format_ref": [{"agent_url": AAO_CREATIVE_AGENT_URL, "id": v1_format_id}],
        }
    )


def seed_product(session, tenant_id: str, spec: ProductSpec) -> bool:
    """Create *spec* in *tenant_id*'s catalogue, unless it is already there.

    Returns True when it created the product, False when one with that id existed. Does
    NOT commit: the caller owns the transaction, because each seeder batches its own. The
    rows are :func:`src.services.tenant_provisioning.seeded_product`'s.
    """
    exists = session.scalars(select(Product).filter_by(tenant_id=tenant_id, product_id=spec["product_id"])).first()
    if exists:
        return False

    # A product books on its tenant's connection, so a tenant with none cannot be seeded.
    connection = tenant_connection(tenant_id, session=session)
    if connection is None:
        raise RuntimeError(f"Tenant {tenant_id} has no ad-server connection to seed products on")
    session.add(seeded_product(tenant_id, connection.connection_id, spec, publishers_whole(session, tenant_id)))
    return True


def publishers_whole(session, tenant_id: str) -> list[dict]:
    """One ``all`` selector per publisher *tenant_id* holds.

    What a seeded product sells: every publisher whole, each named explicitly (#1845). Seed
    the publishers first; a tenant with none gets ``[]``, a product buyers are not offered.
    """
    session.flush()  # the session may not autoflush, and the caller has just added the publishers
    return whole_publisher_selectors(
        publisher.domain for publisher in PublisherRepository(session, tenant_id).list_all()
    )


def whole_publisher_selections(session, tenant_id: str) -> list[ProductPublisherSelection]:
    """The selection rows of a product selling every publisher of *tenant_id* whole (:func:`publishers_whole`)."""
    return ProductPublisherSelection.from_selectors(tenant_id, publishers_whole(session, tenant_id))


def seed_verified_website(session, tenant_id: str, domain: str, name: str | None = None) -> bool:
    """Give *tenant_id* the publisher *domain*, whose stored adagents.json authorizes it for one website.

    The document a seeder stores for a publisher it controls (``publisher_ingest.website_document``),
    its ``property_id`` the domain spelled to the property-id pattern, stored without a fetch
    (``publisher_ingest.seed_document``). Returns True when it created the publisher. Does
    NOT commit, for the same reason as :func:`seed_product`.

    The document is fresh for 24 hours from now, like a fetched one; past that the
    scheduled refresh must fetch the publisher's real file for the tenant to keep selling.
    """
    from src.core.database.repositories.tenant_config import TenantConfigRepository
    from src.services.publisher_ingest import seed_document, website_document, website_property_id

    session.flush()  # a tenant the seeder has just added is read back below
    tenant = TenantConfigRepository(session, tenant_id).get_tenant()
    if tenant is None:
        return False
    document = website_document(
        tenant.agent_url, domain=domain, property_id=website_property_id(domain), name=name or domain
    )
    return seed_document(session, tenant_id, domain, document, display_name=name)
