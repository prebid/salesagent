"""Create a tenant: the operator's provisioning commands' one write path (#2260).

The serving application creates no tenant. A deployment's tenants come from a super admin
in the Admin UI, from ``scripts/setup/setup_tenant.py`` (:func:`create_tenant`), or, for a
local demo on an empty database, from ``scripts/setup/demo_tenant.py`` (:func:`provision_demo`).
The commands parse arguments and print; everything they write is written here, in one
``TenantProvisioningUoW`` per tenant, so a refused run writes nothing.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from adcp.types import DeliveryType as LibraryDeliveryType
from adcp.types import PricingModel as LibraryPricingModel
from adcp.types.domains.core.product_format_declaration import ProductFormatDeclaration as LibraryFormatDeclaration

from src.adapters import mock
from src.adapters.base import AdapterSettings
from src.core.adapter_factory import adapter_id_of, store_settings
from src.core.credentials import mint_token
from src.core.database.models import (
    CurrencyLimit,
    PricingOption,
    Product,
    ProductPublisherSelection,
    Tenant,
    User,
)
from src.core.database.repositories.adapter_config import AdapterConfigRepository
from src.core.database.repositories.tenant_provisioning import TenantProvisioningRepository
from src.core.database.repositories.uow import TenantProvisioningUoW
from src.core.json_validators import format_options_document
from src.core.platform_mappings import MOCK_ADVERTISER_PREFIX
from src.core.schemas.advertising_policy import AdvertisingPolicy
from src.services.publisher_ingest import seed_publisher_document, website_document, website_property_id

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

#: The currencies a new tenant can be bought in. USD is required for budget validation.
DEFAULT_CURRENCIES = ("USD", "EUR", "GBP")


class PricingSpec(TypedDict):
    model: LibraryPricingModel
    rate: float | Decimal
    is_fixed: bool
    currency: NotRequired[str]


class ProductSpec(TypedDict):
    """The internal seed specification, distinct from an AdCP wire product."""

    product_id: str
    name: str
    description: str
    format_options: list[LibraryFormatDeclaration]
    targeting_template: dict[str, Any]
    delivery_type: LibraryDeliveryType
    pricing: PricingSpec


@dataclass(frozen=True)
class CurrencyLimitSetup:
    currency_code: str
    min_package_budget: Decimal = Decimal("0")
    max_daily_package_spend: Decimal = Decimal("100000")


DEFAULT_CURRENCY_LIMITS = tuple(CurrencyLimitSetup(currency) for currency in DEFAULT_CURRENCIES)


@dataclass(frozen=True)
class TenantSetup:
    """Provisioning inputs shared by the CLI, Admin, signup and explicit seeders."""

    name: str
    virtual_host: str
    tenant_id: str | None = None
    subdomain: str | None = None
    authorized_domains: Sequence[str] | None = None
    authorized_emails: Sequence[str] | None = None
    admin_email: str | None = None
    admin_name: str | None = None
    admin_last_login: datetime | None = None
    principal_token: str | None = None
    principal_id: str | None = None
    principal_name: str | None = None
    auth_setup_mode: bool = True
    billing_plan: str = "standard"
    billing_contact: str | None = None
    currency_limits: Sequence[CurrencyLimitSetup] = DEFAULT_CURRENCY_LIMITS
    human_review_required: bool = True
    auto_approve_format_ids: Sequence[str] | None = ("display_300x250_image", "display_728x90_image")
    enable_axe_signals: bool = True
    is_active: bool = True
    account_sandbox: bool = False
    measurement_providers: dict[str, Any] | None = None
    slack_webhook_url: str | None = None
    slack_audit_webhook_url: str | None = None
    hitl_webhook_url: str | None = None
    advertising_policy: AdvertisingPolicy | None = None

    @property
    def resolved_tenant_id(self) -> str:
        return self.tenant_id or self.name.lower().replace(" ", "_")

    @property
    def resolved_subdomain(self) -> str:
        return self.subdomain or self.resolved_tenant_id


@dataclass(frozen=True)
class CreatedTenant:
    """What was created. ``token`` is the only copy of the first principal's credential."""

    tenant_id: str
    subdomain: str
    principal_id: str
    token: str


@dataclass(frozen=True)
class DemoCatalogue:
    """The publisher a demo tenant sells, whole, and the products selling it."""

    publisher_domain: str
    publisher_name: str
    products: Sequence[ProductSpec]


class TenantAlreadyExistsError(Exception):
    """A unique key the new tenant needs (id, subdomain or virtual host) is already held."""


def create_tenant(setup: TenantSetup, settings: AdapterSettings) -> CreatedTenant:
    """Create the tenant *setup* describes, with its first principal, in one transaction.

    Its ad server is the one whose ``Settings`` *settings* are, stored as every change to them is
    (``adapter_factory.store_settings``).
    Creates the ``Tenant``, its ``AdapterConfig``, the configured ``CurrencyLimit`` rows,
    one ``Principal`` with the supplied or freshly minted token and, when ``admin_email``
    is given, one admin ``User``. Nothing else.

    Raises :class:`TenantAlreadyExistsError`, having written nothing, when the id, subdomain
    or virtual host is taken by any tenant, active or not.
    """
    with TenantProvisioningUoW(setup.resolved_tenant_id) as uow:
        return _add_tenant(uow, setup, settings)


def provision_demo(setup: TenantSetup, settings: AdapterSettings, catalogue: DemoCatalogue) -> CreatedTenant | None:
    """Create the demo tenant *setup* describes and its *catalogue*, or nothing when any tenant exists.

    First-run only: returns ``None``, having written nothing, when the database already holds
    a tenant. Otherwise creates what :func:`create_tenant` creates plus one stored publisher
    and the catalogue's products selling it whole, in one transaction.
    """
    with TenantProvisioningUoW(setup.resolved_tenant_id) as uow:
        assert uow.tenants is not None and uow.publishers is not None and uow.products is not None
        if uow.tenants.any_exists():
            return None
        created = _add_tenant(uow, setup, settings)
        tenant = uow.tenants.find_by_id(created.tenant_id)
        assert tenant is not None
        agent_url = tenant.agent_url
        document = website_document(
            agent_url,
            domain=catalogue.publisher_domain,
            property_id=website_property_id(catalogue.publisher_domain),
            name=catalogue.publisher_name,
        )
        seed_publisher_document(
            uow.publishers,
            catalogue.publisher_domain,
            document,
            agent_url=agent_url,
            display_name=catalogue.publisher_name,
        )
        selectors = whole_publisher_selectors((catalogue.publisher_domain,))
        for spec in catalogue.products:
            uow.products.create(seeded_product(created.tenant_id, spec, selectors))
        return created


def whole_publisher_selectors(domains: Iterable[str]) -> list[dict[str, str]]:
    """Sell each named publisher's whole inventory using the canonical selector shape."""
    return [{"publisher_domain": domain, "selection_type": "all"} for domain in domains]


def seeded_product(tenant_id: str, spec: ProductSpec, publisher_selectors: list[dict[str, str]]) -> Product:
    """The ``Product`` *spec* describes, with its one ``PricingOption``, selling *publisher_selectors*.

    A product is never one row: without the pricing option it answers ``get_products``
    with a price nobody can buy at. Every JSONB column the model does not default is set
    to ``None`` explicitly, because the table's constraints tell SQL NULL from an absent key.
    """
    pricing = spec["pricing"]
    return Product(
        tenant_id=tenant_id,
        product_id=spec["product_id"],
        name=spec["name"],
        description=spec["description"],
        format_options=format_options_document(spec["format_options"]),
        targeting_template=spec["targeting_template"],
        delivery_type=spec["delivery_type"],
        measurement=None,
        creative_policy=None,
        price_guidance=None,
        countries=None,
        implementation_config=None,
        publisher_selections=ProductPublisherSelection.from_selectors(tenant_id, publisher_selectors),
        pricing_options=[
            PricingOption.create(
                tenant_id=tenant_id,
                product_id=spec["product_id"],
                pricing_model=pricing["model"],
                rate=Decimal(str(pricing["rate"])),
                currency=pricing.get("currency", "USD"),
                is_fixed=pricing["is_fixed"],
                price_guidance=None,  # Not used for fixed-price products
            )
        ],
    )


def _add_tenant(uow: TenantProvisioningUoW, setup: TenantSetup, settings: AdapterSettings) -> CreatedTenant:
    assert uow.tenants is not None and uow.principals is not None
    assert uow.provisioning is not None and uow.adapter_configs is not None
    tenant_id = setup.resolved_tenant_id
    subdomain = setup.resolved_subdomain
    if uow.tenants.find_by_id_or_subdomain(tenant_id, subdomain) is not None:
        raise TenantAlreadyExistsError(f"a tenant with id {tenant_id!r} or subdomain {subdomain!r} already exists")
    if uow.tenants.find_by_virtual_host(setup.virtual_host) is not None:
        raise TenantAlreadyExistsError(f"a tenant is already served at {setup.virtual_host!r}")

    now = datetime.now(UTC)
    _write_tenant(
        uow.provisioning,
        uow.adapter_configs,
        build_tenant(setup, now=now),
        settings,
        currency_limits=build_currency_limits(tenant_id, setup.currency_limits),
        admin_user=build_admin_user(setup, now=now) if setup.admin_email else None,
    )

    token = setup.principal_token if setup.principal_token is not None else mint_token()
    principal_id = setup.principal_id or f"{tenant_id}_default"
    uow.principals.create_with_token(
        token,
        principal_id=principal_id,
        name=setup.principal_name or f"{setup.name} Default Principal",
        platform_mappings=default_platform_mappings(tenant_id, adapter_id_of(settings)),
    )
    return CreatedTenant(tenant_id=tenant_id, subdomain=subdomain, principal_id=principal_id, token=token)


def add_tenant(
    session: Session,
    tenant: Tenant,
    settings: AdapterSettings | None,
    *,
    currency_limits: Iterable[CurrencyLimit] = (),
    admin_user: User | None = None,
) -> None:
    """Add *tenant* with the records a tenant comes with: the one way a tenant is created.

    Signup, the create-tenant form, the tenant management API, :func:`create_tenant` (behind the
    setup commands) and the CI and storyboard seeds call it, and so does the tests'
    ``TenantFactory``: a tenant a test runs against has every record a real one has
    (salesagent-8mynh, where a fixture without the ad-server record took another branch). A caller
    sets its own values on *tenant* before, and adds its other rows after.

    *settings* are its ad server's, stored as every change to them is
    (``adapter_factory.store_settings``); ``None`` is a tenant that has chosen no ad server yet,
    which the tenant management API and the create-tenant form create. *currency_limits* and
    *admin_user* are added with it. The caller commits.
    """
    _write_tenant(
        TenantProvisioningRepository(session, tenant.tenant_id),
        AdapterConfigRepository(session, tenant.tenant_id),
        tenant,
        settings,
        currency_limits=currency_limits,
        admin_user=admin_user,
    )


def _write_tenant(
    provisioning: TenantProvisioningRepository,
    adapter_configs: AdapterConfigRepository,
    tenant: Tenant,
    settings: AdapterSettings | None,
    *,
    currency_limits: Iterable[CurrencyLimit],
    admin_user: User | None,
) -> None:
    """The rows a tenant comes with, through the tenant's repositories: :func:`add_tenant`'s writes."""
    provisioning.add_tenant(tenant, currency_limits, admin_user=admin_user)
    if settings is not None:
        store_settings(adapter_configs, settings)


def build_tenant(setup: TenantSetup, *, now: datetime | None = None) -> Tenant:
    """Build the tenant row for every provisioning entry point; the caller owns persistence.

    The caller adds it with :func:`add_tenant`, which stores its ad server's settings.
    """
    now = now or datetime.now(UTC)
    emails = setup.authorized_emails
    if emails is None and setup.admin_email:
        emails = (setup.admin_email.lower(),)
    return Tenant(
        tenant_id=setup.resolved_tenant_id,
        name=setup.name,
        subdomain=setup.resolved_subdomain,
        virtual_host=setup.virtual_host,
        enable_axe_signals=setup.enable_axe_signals,
        auto_approve_format_ids=list(setup.auto_approve_format_ids)
        if setup.auto_approve_format_ids is not None
        else None,
        human_review_required=setup.human_review_required,
        advertising_policy=setup.advertising_policy,
        authorized_domains=list(setup.authorized_domains) if setup.authorized_domains is not None else None,
        authorized_emails=list(emails) if emails is not None else None,
        is_active=setup.is_active,
        auth_setup_mode=setup.auth_setup_mode,
        billing_plan=setup.billing_plan,
        billing_contact=setup.billing_contact,
        account_sandbox=setup.account_sandbox,
        measurement_providers=setup.measurement_providers,
        slack_webhook_url=setup.slack_webhook_url,
        slack_audit_webhook_url=setup.slack_audit_webhook_url,
        hitl_webhook_url=setup.hitl_webhook_url,
        signals_agent_config=None,
        ai_policy=None,
        created_at=now,
        updated_at=now,
    )


def build_admin_user(setup: TenantSetup, *, now: datetime | None = None) -> User:
    """Build the initial admin, including the signup flow's name and last-login value."""
    if setup.admin_email is None:
        raise ValueError("An admin email is required to build an admin user")
    now = now or datetime.now(UTC)
    email = setup.admin_email.lower()
    return User(
        user_id=str(uuid.uuid4()),
        tenant_id=setup.resolved_tenant_id,
        email=email,
        name=setup.admin_name or email.split("@")[0].title(),
        role="admin",
        is_active=True,
        created_at=now,
        last_login=setup.admin_last_login,
    )


def build_currency_limits(tenant_id: str, limits: Iterable[CurrencyLimitSetup]) -> list[CurrencyLimit]:
    """Build explicitly configured limits; callers choose the budgets, not a second row constructor."""
    return [
        CurrencyLimit(
            tenant_id=tenant_id,
            currency_code=limit.currency_code,
            min_package_budget=limit.min_package_budget,
            max_daily_package_spend=limit.max_daily_package_spend,
        )
        for limit in limits
    ]


def default_platform_mappings(tenant_id: str, adapter_id: str | None) -> dict[str, dict[str, str]]:
    """The platform mapping a tenant's default principal starts with: the one writer of it.

    *adapter_id* is the ad server stored for the tenant, or None when it has none, and then there
    is no mapping. The mock adapter gets an advertiser of its own. Any other adapter gets an empty
    advertiser under its id, the key it reads, chosen per principal in the Admin UI.
    """
    if adapter_id is None:
        return {}
    # FIXME(#2523): adapters/17-platform-mappings maps every ad server's principal alike and drops this branch.
    # ast-grep-ignore: no-ad-server-id-branch
    return {adapter_id: {"advertiser_id": f"{MOCK_ADVERTISER_PREFIX}{tenant_id}" if adapter_id == mock.ID else ""}}
