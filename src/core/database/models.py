"""SQLAlchemy models for database schema."""

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from adcp.types import BrandReference
from adcp.types import PlacementReference as LibraryPlacementReference
from adcp.types.domains.core.account import (
    CreditLimit,
    GovernanceAgent,
    Setup,
)  # TODO: no stable alias in adcp.types
from adcp.types.domains.core.business_entity import (
    BusinessEntity,
)  # TODO: no stable alias in adcp.types
from pydantic import RootModel
from sqlalchemy import (
    DECIMAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.orm import DeclarativeBase, Mapped, backref, mapped_column, relationship, synonym, validates
from sqlalchemy.sql import func

from src.core.adapter_product import PublishedOffer
from src.core.adapter_types import HeldAssociation
from src.core.billing_policy import BILLING_PARTY_VALUES
from src.core.credentials import hash_token, mint_token, token_prefix
from src.core.database.json_type import JSONType
from src.core.database.product_version_ddl import install_after_create
from src.core.errors.details import ConfigurationDetails
from src.core.exceptions import AdCPConfigurationError, AdCPPersistedStateError
from src.core.http_utils import canonical_publisher_domain, is_publisher_domain
from src.core.json_validators import PLACEMENTS_ARE_EXPLICIT_CHECK, PLACEMENTS_ARE_EXPLICIT_SQL, JSONValidatorMixin
from src.core.operator_errors import InvalidDomainNameError
from src.core.schemas.advertising_policy import AdvertisingPolicy

# The ONE NotificationConfig, whose authentication block is the one Authentication class
# (src/core/schemas/notification.py): a stored row reads back as the same type the request
# chain carries, so nothing downstream holds two spellings of the block.
from src.core.schemas.notification import NotificationConfig
from src.core.signing.algorithms import (
    REQUEST_SIGNING,
    signing_alg_check_clause,
    signing_purpose_check_clause,
)
from src.core.signing.grading import SignedRequestsGrading
from src.core.traffic_carrier import TrafficSize

if TYPE_CHECKING:
    from src.core.format_resolver import FormatContract
    from src.core.helpers.publisher_property_helpers import SelectableProperty

logger = logging.getLogger(__name__)


class BookedCreativeSizes(RootModel[dict[str, tuple[TrafficSize, ...]]]):
    """Typed JSON persistence of actual slot facts, using the existing size value."""


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy models using SQLAlchemy 2.0 declarative style."""

    pass


event.listen(Base.metadata, "after_create", install_after_create)


class Tenant(Base, JSONValidatorMixin):
    __tablename__ = "tenants"

    tenant_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    subdomain: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    virtual_host: Mapped[str] = mapped_column(Text, nullable=False)
    #: ``virtual_host`` with its port removed, derived by ``hostname_of`` and stored so the
    #: unique key below is a PLAIN COLUMN. Maintained by ``_fold_virtual_host``; never
    #: assigned directly.
    virtual_host_name: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    billing_plan: Mapped[str] = mapped_column(String(50), default="standard")
    billing_contact: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # New columns from migration
    ad_server: Mapped[str | None] = mapped_column(String(50), nullable=True)
    # NOTE: currency_code, max_daily_budget, min_product_spend moved to currency_limits table
    enable_axe_signals: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    authorized_emails: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    authorized_domains: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    slack_webhook_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    slack_audit_webhook_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    hitl_webhook_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # List of format ID strings (just the id part, not full FormatId objects)
    # Validated at database level via CHECK constraint (see migration: rename_formats_to_format_ids)
    #
    # A LEGACY-ONLY CONVENIENCE THAT CANNOT CHANGE AN APPROVAL OUTCOME. Recorded here because
    # it reads like policy and is not: no canonical sibling is needed, and adding one would
    # add a reader where there is none.
    #
    # Its value reaches ``config["creative_engine"]["auto_approve_formats"]`` (admin/utils/
    # helpers.py, core/utils/tenant_utils.py, admin/tenant_management_api.py) and the only
    # object that consumes that key is ``MockCreativeEngine``, whose ``process_creatives`` has
    # no caller in ``src/`` at all -- the module-level instance that once existed in
    # ``core/main.py`` was built from a hardcoded ``{}`` and read by nothing, and is deleted.
    # The one live behaviour anywhere downstream of this column is
    # ``setup_checklist_service``'s ``has_approval_config``, which tests PRESENCE and reads no
    # element.
    #
    # THE REAL APPROVAL DECISION IS ``approval_mode`` BELOW: a tri-state applied to every
    # creative whatever its format (``core/tools/creatives/_sync.py`` ->
    # ``_processing.py``). The pin has nothing to say about approval POLICY -- it defines
    # outcomes (``core/creative-approval-scope.json``, ``enums/creative-approval-status.json``)
    # and no policy input -- so keying this on ``format_kind`` would be new ungraded
    # behaviour, not a migration of existing behaviour (salesagent-ol033.8 D4, measured in
    # salesagent-b8gf9).
    auto_approve_format_ids: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    human_review_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    supported_billing: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)  # BR-RULE-059
    # Default FALSE: a seller advertises sandbox support by configuring it, never
    # by the absence of configuration. A true-by-default column made every
    # unconfigured tenant declare account.sandbox support it had not opted into,
    # and made the sync_accounts provisioning gate admit sandbox entries for it.
    account_sandbox: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )  # #1592 C2/A2
    # Whether this seller federates the AdCP standard creative agent (the deployment's
    # operator agent) in its format catalog and its ``creative_agents`` referrals. Default
    # TRUE: a seller federates it unless an operator turns it off on the creative-agents
    # admin page, which a seller listing only its own creative agents does.
    use_default_creative_agent: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    account_approval_mode: Mapped[str | None] = mapped_column(
        String(50), nullable=True
    )  # BR-RULE-060: auto|credit_review|legal_review
    signals_agent_config: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    creative_review_criteria: Mapped[str | None] = mapped_column(Text, nullable=True)
    _gemini_api_key: Mapped[str | None] = mapped_column("gemini_api_key", String(500), nullable=True)
    approval_mode: Mapped[str] = mapped_column(String(50), nullable=False, default="require-human")
    creative_auto_approve_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.9")
    creative_auto_reject_threshold: Mapped[float] = mapped_column(Float, nullable=False, server_default="0.1")
    ai_policy: Mapped[dict | None] = mapped_column(
        JSONType, nullable=True, comment="AI review policy configuration with confidence thresholds"
    )
    # The complete policy the operator saved; NULL means the tenant saved none.
    advertising_policy: Mapped[AdvertisingPolicy | None] = mapped_column(
        JSONType(model=AdvertisingPolicy),
        nullable=True,
        comment="Advertising policy configuration with prohibited categories, tactics, and advertisers",
    )

    # Per-tenant AdCP capability declarations (#1592 T1a).
    # STRICT policy: this store may carry only blocks the implementation BACKS --
    # business facts the capabilities response echoes (trusted_match surfaces,
    # measurement catalog, adapter-backed creative_specs, legacy axe_integrations).
    # It deliberately has NO field for a behavioral posture we do not implement
    # (request_signing / webhook_signing / identity signing / webhook or offline
    # report delivery): declaring one would promise the buyer behavior production
    # lacks. Those blocks land with RFC 9421 signing (#1291).
    # NULL means "nothing declared" and reproduces the pre-#1592 wire exactly.
    capability_declarations: Mapped[dict | None] = mapped_column(
        JSONType,
        nullable=True,
        comment="Implementation-backed AdCP capability declaration blocks (#1592); NULL = nothing declared",
    )

    # Pydantic AI configuration for multi-model support
    # Structure: {"provider": "anthropic", "model": "claude-sonnet-4-20250514", "api_key": "encrypted:...", ...}
    ai_config: Mapped[dict | None] = mapped_column(
        JSONType,
        nullable=True,
        comment="Pydantic AI configuration: provider, model, api_key (encrypted), logfire_token, settings",
    )

    # Naming templates (business rules - shared across all adapters)
    order_name_template: Mapped[str | None] = mapped_column(
        String(500), nullable=True, server_default="{campaign_name|brand_name} - {media_buy_id} - {date_range}"
    )
    line_item_name_template: Mapped[str | None] = mapped_column(
        String(500), nullable=True, server_default="{order_name} - {product_name}"
    )

    # Measurement providers configuration
    # Structure: {"providers": ["Provider 1", "Provider 2"], "default": "Provider 1"}
    measurement_providers: Mapped[dict | None] = mapped_column(JSONType, nullable=True)

    # Brand manifest policy - controls product discovery access
    # Values: "require_auth" (standard B2B - signup to see pricing), "require_brand" (brand context required), "public" (visible to all)
    brand_manifest_policy: Mapped[str] = mapped_column(String(50), nullable=False, server_default="require_auth")

    # Auth setup mode - when True, test credentials work; when False, only SSO works
    # New tenants start in setup mode until SSO is configured and tested
    auth_setup_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")

    # Product ranking prompt - optional AI prompt for ranking products based on brief
    # When set, get_products will use AI to rank and filter products
    product_ranking_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Favicon URL - custom favicon for the tenant's admin UI
    # Can be an absolute URL or a path to an uploaded file (e.g., /static/favicons/tenant_id/favicon.ico)
    favicon_url: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # Relationships
    products = relationship("Product", back_populates="tenant", cascade="all, delete-orphan")
    # Read-only: a publisher row and what is derived from it are written by
    # ``PublisherRepository`` alone. ``Product.format_contract`` reads the format catalogs here.
    publishers: Mapped[list["Publisher"]] = relationship(viewonly=True, order_by="Publisher.domain")
    # No `principals` collection. It has no reader, and a relationship traversal is the
    # one way to reach Principal rows without importing the class — which is what the
    # TID251 ban on `src.core.database.models.Principal` outside the four repository
    # modules exists to prevent. Deleting a tenant still deletes its principals: the
    # DATABASE does it, because alembic revision 390461e816ea sets the
    # principals.tenant_id foreign key to ON DELETE CASCADE. That revision is the
    # guarantee, not the `ondelete="CASCADE"` on the mapped column — a declared ondelete
    # does not alter a constraint an earlier migration already created, so the schema
    # keeps whatever the creating revision wrote until a revision alters it. The
    # hard-delete path in src/admin/tenant_management_api.py also deletes principals
    # explicitly through PrincipalRepository.delete_all; that is belt-and-braces, not the
    # guarantee.
    # Principal.tenant survives: the other direction yields a tenant, not a principal.
    users = relationship("User", back_populates="tenant", cascade="all, delete-orphan")
    accounts = relationship("Account", back_populates="tenant", cascade="all, delete-orphan")
    media_buys = relationship("MediaBuy", back_populates="tenant", cascade="all, delete-orphan", overlaps="media_buys")
    # tasks table removed - replaced by workflow_steps
    audit_logs = relationship("AuditLog", back_populates="tenant", cascade="all, delete-orphan")
    strategies = relationship("Strategy", back_populates="tenant", cascade="all, delete-orphan", overlaps="strategies")
    currency_limits = relationship("CurrencyLimit", back_populates="tenant", cascade="all, delete-orphan")
    connections: Mapped[list["AdapterConfig"]] = relationship(
        "AdapterConfig",
        back_populates="tenant",
        cascade="all, delete-orphan",
    )

    @property
    def adapter_config(self) -> "AdapterConfig | None":
        """Legacy sole-connection access; multiple connections require an explicit ID."""
        if len(self.connections) > 1:
            raise MultipleResultsFound("A connection_id is required for a tenant with multiple connections")
        return self.connections[0] if self.connections else None

    creative_agents = relationship(
        "CreativeAgent",
        back_populates="tenant",
        cascade="all, delete-orphan",
    )
    signals_agents = relationship(
        "SignalsAgent",
        back_populates="tenant",
        cascade="all, delete-orphan",
    )
    auth_config = relationship(
        "TenantAuthConfig",
        back_populates="tenant",
        uselist=False,
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        Index("idx_subdomain", "subdomain"),
        # UNIQUE on the host's NAME, port aside, because that is the key routing resolves
        # by: the same tenant answers at `host` and at `host:8443`
        # (@T-TENANTID-host-with-port). A unique index on the RAW column admitted `host` and
        # `host:8443` as two rows, and then BOTH matched `Host: host` while `.first()` chose
        # between them with no ORDER BY. Indexing the expression the lookup compares makes
        # that pair unrepresentable and the comparison sargable, which is the same fix.
        Index("ux_tenants_virtual_host_name", "virtual_host_name", unique=True),
    )

    # JSON validators are inherited from JSONValidatorMixin
    # No need for duplicate validators here

    @validates("virtual_host")
    def _fold_virtual_host(self, _key: str, value: str | None) -> str:
        """``virtual_host`` is PRESENT and ALL LOWERCASE, whatever the assignment was handed.

        A tenant declares the host it is served at, always. There are exactly two ways to
        name a tenant (#2191) — ``Host`` against this column, and the ``x-adcp-tenant``
        literal id — so a tenant holding no host is not merely unpublishable, it is
        UNREACHABLE by ``Host`` at all, addressable only through a header no proxy sends.
        The alternative is a reader inventing a host on the tenant's behalf, which puts a
        string nothing on the network serves onto that tenant's agent card (#1845).

        Two mechanisms, and each catches what the other cannot. This hook fires on every
        ASSIGNMENT — construction with the keyword, and the later ``tenant.virtual_host = x``
        the settings form does — so a path that names the field gets an immediate ValueError
        rather than a constraint violation at flush, and it is the only thing that can refuse
        a blank string, since SQL has no opinion about ``"   "``. A path that omits the field
        ENTIRELY never assigns, so no validator can see it; ``nullable=False`` is what refuses
        that one, at flush. Neither alone makes a host-less tenant unrepresentable.

        A ``Host`` names a DNS name and DNS is case-insensitive (RFC 7230 §5.4), so
        ``Probe-Case.Example.test`` and ``probe-case.example.test`` are one host — but the
        column is ``Text`` and SQL comparison is not case-folding, so storing the first
        and being asked for the second is a miss. Such a row is invisible to every reader
        that answers "which tenant serves this request", leaving the tenant reachable only
        through the ``x-adcp-tenant`` literal-id path (#2191).

        Normalising HERE rather than at each assignment is what makes the mismatch
        unrepresentable: the admin settings form, the storyboard seed script and anything
        added later all write through this hook, so there is no second spelling to keep in
        step. The routing lookups in ``TenantLookupRepository`` fold the column as well,
        which is what resolves a row that was stored mixed-case before this hook existed.
        """
        from src.core.http_utils import InvalidVirtualHost, hostname_of, validate_virtual_host

        try:
            host = validate_virtual_host(value)
        except InvalidVirtualHost as exc:
            # The same type, so the admin error handler answers it as the refusal it is;
            # the tenant id is in the logged text, never in the answer (that is MESSAGE).
            raise InvalidVirtualHost(f"tenant {self.tenant_id!r}: {exc}") from exc
        # The hostname is derived here, by stdlib, and stored, so the unique key below is a
        # plain column and nothing takes a URL apart in SQL.
        self.virtual_host_name = hostname_of(host)
        return host

    @property
    def gemini_api_key(self) -> str | None:
        """Get decrypted Gemini API key."""
        if not self._gemini_api_key:
            return None
        from src.core.utils.encryption import decrypt_api_key

        try:
            return decrypt_api_key(self._gemini_api_key)
        except ValueError as exc:
            raise AdCPConfigurationError(details=ConfigurationDetails(tenant_id=self.tenant_id)) from exc

    @gemini_api_key.setter
    def gemini_api_key(self, value: str | None) -> None:
        """Set encrypted Gemini API key."""
        if not value:
            self._gemini_api_key = None
            return

        from src.core.utils.encryption import encrypt_api_key

        self._gemini_api_key = encrypt_api_key(value)

    @property
    def agent_url(self) -> str:
        """Where this tenant's agent is reachable: its canonical ORIGIN, scheme included.

        The ONE accessor. A caller that wants an agent URL reads this name, so "put a scheme
        in front of a host" has no spelling left anywhere — a hardcoded ``https://`` has
        nothing to concatenate from, because nobody reaches for the column (#1845). The
        derivation stays in :func:`src.core.agent_identity.canonical_agent_url`, which this
        delegates to: one place computes, one name reads.

        Always a string, and never a fallback: ``virtual_host`` is mandatory, so a tenant
        always has a URL. A caller wanting one for a tenant it does not hold is a different
        bug than a missing default here.
        """
        from src.core.agent_identity import canonical_agent_url

        return canonical_agent_url(self)

    @property
    def is_gam_tenant(self) -> bool:
        """Check if this tenant is using Google Ad Manager adapter.

        Checks both legacy ad_server field and current adapter_config.adapter_type.
        This is the single source of truth for GAM tenant detection.

        Returns:
            bool: True if tenant is using GAM, False otherwise
        """
        from src.adapters.onboarding import is_gam_adapter

        return is_gam_adapter(self.ad_server) or any(is_gam_adapter(row.adapter_type) for row in self.connections)


# There is no CreativeFormat model and no formats table: creative formats are fetched from
# creative agents over AdCP (list_creative_formats), never stored locally.


class Product(Base, JSONValidatorMixin):
    __tablename__ = "products"

    tenant_id: Mapped[str] = mapped_column(
        String(50),
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
        primary_key=True,
    )
    product_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    published_version_id: Mapped[int | None] = mapped_column(BigInteger)
    published_version: Mapped["ProductVersion"] = relationship(viewonly=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # THE TWO HALVES of a product's format declaration. core/product.json's root anyOf has
    # TWO arms -- "Named-format product" (requires format_ids, and marked
    # `deprecated: true`) and "Canonical-format product" (requires format_options) -- and
    # satisfying either admits the row, so NEITHER column can be NOT NULL on the strength of
    # the spec. `format_ids` kept a NOT NULL it had only because it predated
    # `format_options`, which made a canonically-authored product unrepresentable; migration
    # 08cd415b3d91 drops it.
    #
    # The two arms are NOT equally available to a new product, and nothing here should be
    # read as saying so. The pin's permission to carry either lives in the `format_ids`
    # PROPERTY description, which time-boxes it: "Deprecated in AdCP; removed in AdCP
    # 4.0. ... Products MUST carry format_ids, format_options, or both during the 3.x
    # migration window. New products MUST author canonical format_options[]; sellers MAY
    # additionally project those declarations to format_ids for legacy buyers. When both
    # fields are present they MUST describe the same underlying formats, and buyers MUST
    # prefer format_options. Do not author a new product from format_ids alone."
    # So the nullability below is a migration-window accommodation, not a standing choice.
    # Which arm is present is checked where the anyOf is readable as a whole -- in
    # product_conversion, against the pair -- and not by a per-column NOT NULL that can only
    # see one arm.
    #
    # Type hint: list of FormatId dicts with {agent_url: str, id: str}
    # Validated at database level via CHECK constraint (see migration: rename_formats_to_format_ids).
    # That CHECK tolerates NULL -- measured, with both controls, in 08cd415b3d91's docstring.
    format_ids: Mapped[list[dict[str, str]] | None] = mapped_column(JSONType, nullable=True)
    # The canonical half: core/product-format-declaration.json documents, each requiring
    # `format_kind` + `params` and admitting fifteen more members. Stored as the document it
    # is -- the pinned type is a sixteen-branch discriminated union over `format_kind`, and
    # the DTO already declares it by inheritance, so nothing here reshapes it.
    #
    # Each declaration's `v1_format_ref[]` rides INSIDE it, which is what makes serving a
    # legacy peer a lookup rather than a synthesis: the projection runs one way only, so a
    # seller that wants a v1 projection asserts one, and `canonical_formats_only` says there
    # is none.
    format_options: Mapped[list[dict] | None] = mapped_column(JSONType, nullable=True)
    # Type hint: targeting template dict structure
    targeting_template: Mapped[dict] = mapped_column(JSONType, nullable=False)
    delivery_type: Mapped[str] = mapped_column(String(50), nullable=False)

    # Other fields
    # Type hint: measurement dict (AdCP measurement object)
    measurement: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # Type hint: creative policy dict (AdCP creative policy object)
    creative_policy: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # Type hint: price guidance dict (legacy field)
    price_guidance: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    is_custom: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Type hint: countries list
    countries: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    # Advertising channels: MediaChannel values (e.g., ["display", "olv", "ctv"])
    channels: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    # Type hint: implementation config dict
    implementation_config: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # Note: PR #79 fields (estimated_exposures, floor_cpm, recommended_cpm) are NOT stored in database
    # They are calculated dynamically from product_performance_metrics table

    # Inventory profile reference (optional)
    # If set, product uses inventory profile configuration instead of custom config
    inventory_profile_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("inventory_profiles.id", ondelete="SET NULL"),
        nullable=True,
    )

    # Product detail fields (AdCP v1 spec compliance)
    # Type hint: delivery measurement dict with provider (required) and notes (optional)
    delivery_measurement: Mapped[dict] = mapped_column(
        JSONType,
        nullable=False,
        server_default=text('\'{"provider": "publisher"}\'::jsonb'),
    )
    # Type hint: product card dict with format_id and manifest
    product_card: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # Type hint: detailed product card dict with format_id and manifest
    product_card_detailed: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # core/placement.json documents, served as stored. Each one states kind, placement_id and
    # mode (plus name for seller_inline, publisher_domain for publisher_ref);
    # ck_products_placements_explicit below refuses a row that omits one.
    placements: Mapped[list[dict] | None] = mapped_column(JSONType, nullable=True)
    # Type hint: reporting capabilities dict
    reporting_capabilities: Mapped[dict | None] = mapped_column(JSONType, nullable=True)

    # product fields
    property_targeting_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    signal_targeting_allowed: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    # Type hint: CatalogMatch object (matching criteria for product catalogs)
    catalog_match: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # Type hint: list of CatalogType enum values
    catalog_types: Mapped[list | None] = mapped_column(JSONType, nullable=True)
    # Type hint: ConversionTracking object (conversion measurement config)
    conversion_tracking: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # Type hint: list of DataProviderSignalSelector objects
    data_provider_signals: Mapped[list | None] = mapped_column(JSONType, nullable=True)
    # Type hint: DeliveryForecast object (delivery predictions)
    forecast: Mapped[dict | None] = mapped_column(JSONType, nullable=True)

    # Dynamic product fields
    # Type hint: whether this product is a dynamic template that generates variants
    is_dynamic: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Type hint: whether this product is a variant generated from a dynamic template
    is_dynamic_variant: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Type hint: product_id of parent template (for variants only)
    parent_product_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Type hint: array of signals agent IDs to query for this dynamic product
    signals_agent_ids: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    # Type hint: template string for variant name generation (macros: {{name}}, {{signal.name}}, etc.)
    variant_name_template: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Type hint: template string for variant description generation (macros: {{description}}, {{signal.name}}, etc.)
    variant_description_template: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Type hint: maximum number of signal variants to create from this template
    max_signals: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    # Type hint: activation key from signal (key/value pair for targeting)
    activation_key: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # Type hint: full signal metadata from signals agent response
    signal_metadata: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    # Type hint: when variants were last synced from signals agent
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Type hint: when variant was archived (soft delete)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Type hint: days until variant expires (null = use tenant default)
    variant_ttl_days: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Principal access control
    # Type hint: list of principal IDs that can see this product
    # NULL or empty means visible to all principals (default)
    allowed_principal_ids: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)

    # Relationships
    # load_on_pending: a product built in a session reads its tenant's publishers' format
    # catalogs (``format_contract``) before its first flush.
    tenant = relationship("Tenant", back_populates="products", load_on_pending=True)
    inventory_profile = relationship("InventoryProfile", back_populates="products")
    # No SQLAlchemy cascade - let database CASCADE handle pricing_options deletion
    # This avoids triggering the prevent_empty_pricing_options constraint
    # Use passive_deletes=True to tell SQLAlchemy to rely on database CASCADE
    pricing_options = relationship("PricingOption", back_populates="product", passive_deletes=True)
    connection_memberships: Mapped[list["ProductConnection"]] = relationship(
        back_populates="product", cascade="all, delete-orphan", passive_deletes=True
    )
    # The publishers the product sells, one selector per row (core/product.json
    # publisher_properties). A linked inventory profile's selections replace these
    # (:attr:`publisher_selection_rows`).
    # Loaded with the product (selectin), so a product read in one session still names its
    # publishers after that session closes, as the JSON column it replaced did.
    publisher_selections: Mapped[list["ProductPublisherSelection"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="ProductPublisherSelection.id", lazy="selectin"
    )

    # Effective properties - auto-resolve from inventory profile if set
    @property
    def format_contract(self) -> "FormatContract":
        """The format contract this product is served and graded against.

        A linked inventory profile supplies the contract, as it supplies the publisher
        properties; the product's own columns answer only when it has no profile. The one
        exception is a profile that carries no canonical arm while the product does: the
        product's declarations are then the canonical source, because the pin makes
        ``format_options`` the source of truth and a legacy-only profile has none to offer.

        The canonical arm, wherever it comes from, decides the whole contract
        (:func:`~src.core.format_resolver.format_contract`): its legacy projection is derived
        from the declarations and no stored ``format_ids`` column is read. Only a product
        with no canonical arm is served the legacy arm it, or its profile, authored.

        A publisher-backed declaration is stored as its key alone and served as the
        publisher's current catalog entry (``publisher_format_catalog.resolve_declarations``),
        read through the tenant's publishers only when a declaration names one.

        The FK column is tested before the relationship so a detached row with no profile
        never triggers a lazy load.
        """
        from src.core.format_resolver import linked_format_contract
        from src.core.publisher_format_catalog import names_a_publisher, options_by_key

        profile = self.inventory_profile if self.inventory_profile_id and self.inventory_profile else None
        authored = [*((profile.format_options or []) if profile else []), *(self.format_options or [])]
        publisher_options = (
            options_by_key(self.tenant.publishers) if names_a_publisher(authored) and self.tenant is not None else {}
        )
        return linked_format_contract(
            profile=profile,
            format_options=self.format_options,
            format_ids=self.format_ids,
            publisher_options=publisher_options,
        )

    def resolve_publisher_properties(self, authorized_properties: Sequence["SelectableProperty"]) -> list[dict]:
        """This product's ``publisher_properties``, one selector per publisher.

        *authorized_properties* are the properties the seller's publishers authorize it for
        now (``PublisherCatalog.refs``), loaded once per request by the caller. An inventory
        profile's selections, or else the product's own, name their publishers, and are
        narrowed to the authorized properties they name (``authorized_selectors``).

        A tenant is a SELLER: its host is where its agent answers, not a publisher, and a
        buyer verifies a product at ``https://<publisher_domain>/.well-known/adagents.json``
        (#1845). So a product no authorized property backs resolves to ``[]`` rather than
        borrowing the host; the caller does not offer it.
        """
        from src.core.helpers.publisher_property_helpers import authorized_selectors

        return authorized_selectors(self.stored_publisher_properties, authorized_properties)

    @property
    def publisher_selection_rows(self) -> list["_PublisherSelectionColumns"]:
        """The selection rows this product sells: its inventory profile's, or else its own."""
        if self.inventory_profile_id and self.inventory_profile:
            return list(self.inventory_profile.publisher_selections)
        return list(self.publisher_selections)

    @property
    def stored_publisher_properties(self) -> list[dict]:
        """The selectors this product's publishers are stored as: its inventory profile's, or else its own.

        What the seller authored, before :meth:`resolve_publisher_properties` narrows it to the
        authorized properties buyers are sold. Format coverage reads it to slice a multi-publisher
        product by the publishers it names (``format_satisfaction.coverage_publishers``).
        """
        return [row.as_selector() for row in self.publisher_selection_rows]

    @property
    def effective_implementation_config(self) -> dict:
        """The product's GAM implementation config, with its inventory profile's inventory (if set) overlaid.

        When inventory_profile_id is set, the profile supplies the inventory keys and the
        product's own config supplies everything else (priority, line item type, formats,
        goals...), so a profile changes where a product's line items run and nothing else.
        When inventory_profile_id is null, returns product's own config.

        Keys the profile supplies:
        - targeted_ad_unit_ids: List of GAM ad unit IDs
        - targeted_placement_ids: List of GAM placement IDs
        - include_descendants: Whether to include child ad units
        """
        if self.inventory_profile_id and self.inventory_profile:
            profile = self.inventory_profile
            return {
                **(self.implementation_config or {}),
                "targeted_ad_unit_ids": profile.inventory_config.get("ad_units", []),
                "targeted_placement_ids": profile.inventory_config.get("placements", []),
                "include_descendants": profile.inventory_config.get("include_descendants", True),
            }
        return self.implementation_config or {}

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id", "published_version_id"],
            ["product_versions.tenant_id", "product_versions.product_id", "product_versions.version_id"],
            name="fk_product_published_version",
        ),
        Index("idx_products_tenant", "tenant_id"),
        CheckConstraint(PLACEMENTS_ARE_EXPLICIT_SQL, name=PLACEMENTS_ARE_EXPLICIT_CHECK),
    )


class ProductVersion(Base):
    """The immutable terms and connection mappings for one publication of an offer."""

    __tablename__ = "product_versions"

    version_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"))
    product_id: Mapped[str] = mapped_column(String(100))
    terms: Mapped[PublishedOffer] = mapped_column(JSONType(model=PublishedOffer), nullable=False)

    @property
    def name(self) -> str:
        return self.terms.product["name"]

    @property
    def delivery_type(self) -> str:
        return self.terms.product["delivery_type"]

    @property
    def property_targeting_allowed(self) -> bool:
        return self.terms.product["property_targeting_allowed"]

    @property
    def pricing_options(self) -> list["PricingOption"]:
        return [PricingOption(**terms) for terms in self.terms.pricing_options]

    @property
    def placements(self) -> list[dict]:
        return self.terms.product.get("placements") or []

    @property
    def stored_publisher_properties(self) -> list[dict]:
        return self.terms.publisher_properties

    @property
    def format_contract(self) -> "FormatContract":
        from types import SimpleNamespace

        from src.core.format_resolver import linked_format_contract
        from src.core.publisher_format_catalog import PublisherOption

        options = {
            (row["publisher_domain"], row["format_option_id"]): PublisherOption(
                row["publisher_domain"],
                row["format_option_id"],
                row["declaration"],
                frozenset(row["applies_to_property_ids"] or ()),
                frozenset(row["applies_to_property_tags"] or ()),
            )
            for row in self.terms.publisher_formats
        }
        profile = self.terms.profile
        return linked_format_contract(
            profile=SimpleNamespace(**profile) if profile is not None else None,
            format_options=self.terms.product.get("format_options"),
            format_ids=self.terms.product.get("format_ids"),
            publisher_options=options,
        )

    __table_args__ = (UniqueConstraint("tenant_id", "product_id", "version_id", name="uq_published_product_version"),)


class ProductConnection(Base):
    """The ad server and configuration this product is sold through."""

    __tablename__ = "product_connections"

    tenant_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    config_document: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    requires_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    product: Mapped[Product] = relationship(back_populates="connection_memberships")

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.product_id"],
            name="fk_product_connections_product",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["ad_server_connections.tenant_id", "ad_server_connections.connection_id"],
            name="fk_product_connections_connection",
            ondelete="CASCADE",
        ),
    )


class PricingOption(Base):
    """Pricing option for a product (AdCP PR #88).

    Each product can have multiple pricing options with different pricing models,
    currencies, and rate structures (fixed or auction-based).
    """

    __tablename__ = "pricing_options"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(50), nullable=False)
    product_id: Mapped[str] = mapped_column(String(100), nullable=False)
    pricing_option_id: Mapped[str] = mapped_column(String(100), nullable=False)
    pricing_model: Mapped[str] = mapped_column(String(20), nullable=False)
    rate: Mapped[Decimal | None] = mapped_column(DECIMAL(10, 2), nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    is_fixed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    price_guidance: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    parameters: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    min_spend_per_package: Mapped[Decimal | None] = mapped_column(DECIMAL(10, 2), nullable=True)

    # Relationships
    product = relationship("Product", back_populates="pricing_options")

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.product_id"],
            ondelete="CASCADE",
        ),
        Index("idx_pricing_options_product", "tenant_id", "product_id"),
        UniqueConstraint(
            "tenant_id",
            "product_id",
            "pricing_option_id",
            name="uq_pricing_options_option_id",
        ),
    )

    @staticmethod
    def default_option_id(pricing_model: str, currency: str, is_fixed: bool) -> str:
        """The id assigned to a row whose writer supplies none.

        ``{model}_{currency}_{fixed|auction}``, lowercase. This is a DEFAULT for a new
        row, not a derivation: once written, the column is what every reader reads, and a
        publisher is free to give an option any id it likes.

        CPA is the one model whose suffix ignores *is_fixed*. It always prices off
        ``fixed_price`` (``pricing-options/cpa-option.json`` puts it in ``required``), so
        an ``auction`` suffix would name a shape the option cannot take.
        """
        model = pricing_model.lower()
        suffix = "fixed" if (is_fixed or model == "cpa") else "auction"
        return f"{model}_{currency.lower()}_{suffix}"

    @classmethod
    def create(
        cls,
        *,
        pricing_model: str,
        tenant_id: str | None = None,
        product_id: str | None = None,
        currency: str,
        is_fixed: bool,
        rate: Decimal | None = None,
        pricing_option_id: str | None = None,
        price_guidance: dict | None = None,
        parameters: dict | None = None,
        min_spend_per_package: Decimal | None = None,
    ) -> "PricingOption":
        """A row for *product_id*, defaulting ``pricing_option_id`` when the writer has none.

        ``tenant_id``/``product_id`` are optional because a writer can build the row before
        the product exists — the admin create form parses its pricing options out of the
        submitted form, then stamps both ids once the product row has been flushed. The
        columns stay NOT NULL, so a row that reaches the database without them is refused
        there rather than accepted quietly.

        Every writer goes through here so that no row can reach the database without the
        identifier the spec requires. ``pricing-options/*.json`` puts ``pricing_option_id``
        in ``required`` for all nine models, and ``media-buy/package-request.json`` marks
        it ``x-entity: product_pricing_option`` — a reference to a stored entity, which is
        what makes storing it rather than recomputing it the correct shape.
        """
        return cls(
            tenant_id=tenant_id,
            product_id=product_id,
            pricing_option_id=pricing_option_id or cls.default_option_id(pricing_model, currency, is_fixed),
            pricing_model=pricing_model,
            rate=rate,
            currency=currency,
            is_fixed=is_fixed,
            price_guidance=price_guidance,
            parameters=parameters,
            min_spend_per_package=min_spend_per_package,
        )


class CurrencyLimit(Base):
    """Currency-specific budget limits per tenant.

    Each tenant can support multiple currencies with different min/max limits.
    This avoids FX conversion and provides currency-specific controls.

    **IMPORTANT**: All limits are per-package (not per media buy) to prevent
    buyers from splitting large budgets across many packages/line items.
    """

    __tablename__ = "currency_limits"

    tenant_id: Mapped[str] = mapped_column(
        String(50),
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
        primary_key=True,
    )
    currency_code: Mapped[str] = mapped_column(String(3), primary_key=True)

    # Minimum total budget per package/line item in this currency
    min_package_budget: Mapped[Decimal | None] = mapped_column(DECIMAL(15, 2), nullable=True)

    # Maximum daily spend per package/line item in this currency
    # Prevents buyers from creating many small line items to bypass limits
    max_daily_package_spend: Mapped[Decimal | None] = mapped_column(DECIMAL(15, 2), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant", back_populates="currency_limits")

    __table_args__ = (
        Index("idx_currency_limits_tenant", "tenant_id"),
        UniqueConstraint("tenant_id", "currency_code", name="uq_currency_limit"),
    )


class Principal(Base, JSONValidatorMixin):
    __tablename__ = "principals"

    tenant_id: Mapped[str] = mapped_column(
        String(50),
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
        primary_key=True,
    )
    principal_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    platform_mappings: Mapped[dict] = mapped_column(JSONType, nullable=False)
    #: sha256 of the token, never the token (src/core/credentials.py). Unique across tenants
    #: so a lookup by hash is an index hit; the resolver still scopes it by tenant.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    #: The displayable head of the token, so an operator can tell tokens apart.
    token_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    # RFC 9421 (#1291 B1): the counterparty's own AdCP agent URL, from onboarding.
    # This is the ONLY legitimate source for it — security.mdx §"agent_url
    # derivation" forbids taking the signer's agent URL from a header, a body field or any
    # other self-assertion, because that would let the signer choose which brand.json (and
    # therefore which key set) it is verified against. NULL means we cannot resolve a key
    # for this counterparty, not that it is trusted.
    #
    # Unique PER TENANT because ``(tenant_id, agent_url)`` is the counterparty's brand.json
    # ``agents[]`` coordinate: one entry is one principal.
    agent_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # The signed-requests test kit's relaxations (accepted JWKS, replay cap, replay TTL) when
    # this principal is the kit's test counterparty (src/core/signing/grading.py). NULL for
    # every other counterparty: its keys come from the walk and its replay cap is the floor.
    signed_requests_grading: Mapped[SignedRequestsGrading | None] = mapped_column(
        JSONType(model=SignedRequestsGrading),
        nullable=True,
        comment="signed_requests test counterparty: the kit's JWKS, replay cap and TTL; NULL = an ordinary counterparty",
    )
    # The agent's commercial relationship, from onboarding: TRUE when it is onboarded as
    # passthrough-only (no payments relationship, so only the operator can be invoiced).
    # sync_accounts answers BILLING_NOT_PERMITTED_FOR_AGENT from it (enums/error-code.json).
    billing_passthrough_only: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    # Relationships. `tenant` has no back_populates: Tenant declares no `principals`
    # collection to pair with. This direction stays —
    # it yields a TENANT row from a principal, which is not the traversal the ban on
    # importing this class is about, and every ORM factory in tests/factories builds its
    # parent row through exactly this attribute.
    tenant = relationship("Tenant", overlaps="principals")
    media_buys = relationship("MediaBuy", back_populates="principal", overlaps="media_buys")
    strategies = relationship("Strategy", back_populates="principal", overlaps="strategies")
    push_notification_configs = relationship(
        "PushNotificationConfig",
        back_populates="principal",
        overlaps="push_notification_configs,tenant",
    )

    __table_args__ = (
        Index("idx_principals_tenant", "tenant_id"),
        Index("idx_principals_token_hash", "token_hash"),
        UniqueConstraint("tenant_id", "agent_url", name="uq_principals_tenant_agent_url"),
    )

    @classmethod
    def issue(cls, **fields: Any) -> "tuple[Principal, str]":
        """A new principal with a freshly minted token, and the token itself.

        The ONE way a principal gets a credential. The plaintext is returned to the caller
        for showing once and is stored nowhere; the row carries its hash and prefix.
        """
        token = mint_token()
        return cls.with_token(token, **fields), token

    @classmethod
    def with_token(cls, token: str, **fields: Any) -> "Principal":
        """A new principal whose token is *token*: for seeds and CI fixtures whose token is
        documented in advance. The row still stores only the hash."""
        return cls(token_hash=hash_token(token), token_prefix=token_prefix(token), **fields)

    def rotate_token(self) -> str:
        """Replace this principal's token; returns the new plaintext, to be shown once.

        The old token stops resolving the moment the row is committed."""
        token = mint_token()
        self.token_hash = hash_token(token)
        self.token_prefix = token_prefix(token)
        return token

    def get_adapter_id(self, adapter_name: str) -> str | None:
        """Get the adapter-specific ID for this principal.

        Delegates to the shared resolve_adapter_id() so ORM and Pydantic
        Principal objects use identical lookup logic.
        """
        from src.core.platform_mappings import resolve_adapter_id

        return resolve_adapter_id(self.platform_mappings, adapter_name)


class PrincipalSigningKeyid(Base):
    """One request-signing keyid a tenant onboarded for one counterparty.

    security.mdx L1323-1329, checklist step 1: given a keyid, the verifier resolves
    the signing agent to its brand.json ``agents[]`` entry, and "Discovery MAY come from prior
    onboarding". This row is that onboarding: the keyid maps to the counterparty principal
    whose ``agent_url`` is the entry, and the keys still come from the agent's own origin. A
    principal with no ``agent_url`` has no entry, so its keyids resolve no key.

    The primary key ``(tenant_id, keyid)`` makes the entry specific (L1329: a verifier MUST
    NOT accept a keyid it cannot resolve to a specific ``agents[]`` entry).

    ``keyid`` compares byte for byte (``collation="C"``), as ``adcp_replay.keyid`` does.
    Repository-private like ``Principal``: ``PrincipalRepository`` reads and writes it.
    """

    __tablename__ = "principal_signing_keyids"

    tenant_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    keyid: Mapped[str] = mapped_column(Text(collation="C"), primary_key=True)
    principal_id: Mapped[str] = mapped_column(String(50), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["principals.tenant_id", "principals.principal_id"],
            ondelete="CASCADE",
            name="fk_principal_signing_keyids_principal",
        ),
    )


class UserRole(StrEnum):
    """The roles a tenant ``User`` may hold, from least to most access.

    The one list of roles: the ``users.role`` check constraint, the admin UI's role
    pickers and ``role_permits`` (src/admin/utils/helpers.py) all read it. ``StrEnum``,
    so a member compares equal to the string stored in the column.
    """

    VIEWER = "viewer"
    MANAGER = "manager"
    ADMIN = "admin"


class User(Base):
    __tablename__ = "users"

    user_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    google_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_login: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)

    # Relationships
    tenant = relationship("Tenant", back_populates="users")

    __table_args__ = (
        # Sorted, so the SQL is the same text the migrations created: role IN ('admin', 'manager', 'viewer').
        CheckConstraint(f"role IN ({', '.join(repr(str(role)) for role in sorted(UserRole))})"),
        UniqueConstraint("tenant_id", "email", name="uq_users_tenant_email"),  # Unique per tenant
        Index("idx_users_tenant", "tenant_id"),
        Index("idx_users_email", "email"),
        Index("idx_users_google_id", "google_id"),
    )


class TenantAuthConfig(Base):
    """Per-tenant authentication configuration for OIDC/SSO."""

    __tablename__ = "tenant_auth_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False, unique=True
    )

    # OIDC configuration
    oidc_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    oidc_provider: Mapped[str | None] = mapped_column(String(50), nullable=True)  # google, microsoft, custom
    oidc_discovery_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    oidc_client_id: Mapped[str | None] = mapped_column(String(500), nullable=True)
    oidc_client_secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)  # Fernet encrypted
    oidc_scopes: Mapped[str | None] = mapped_column(String(500), nullable=True, default="openid email profile")
    oidc_logout_url: Mapped[str | None] = mapped_column(String(500), nullable=True)  # IdP logout endpoint

    # Verification state - tracks last successful OAuth test
    oidc_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    oidc_verified_redirect_uri: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), onupdate=func.now(), nullable=True)

    # Relationships
    tenant: Mapped["Tenant"] = relationship(back_populates="auth_config")

    __table_args__ = (Index("idx_tenant_auth_configs_tenant_id", "tenant_id", unique=True),)

    @property
    def oidc_client_secret(self) -> str | None:
        """Decrypt and return the OIDC client secret."""
        if not self.oidc_client_secret_encrypted:
            return None
        from src.core.utils.encryption import decrypt_api_key

        try:
            return decrypt_api_key(self.oidc_client_secret_encrypted)
        except ValueError as exc:
            raise AdCPConfigurationError(details=ConfigurationDetails(tenant_id=self.tenant_id)) from exc

    @oidc_client_secret.setter
    def oidc_client_secret(self, value: str | None) -> None:
        """Encrypt and store the OIDC client secret."""
        if value is None:
            self.oidc_client_secret_encrypted = None
        else:
            from src.core.utils.encryption import encrypt_api_key

            self.oidc_client_secret_encrypted = encrypt_api_key(value)


class Creative(Base):
    """Creative database model matching the actual creatives table schema."""

    __tablename__ = "creatives"

    creative_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    principal_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # THE FORMAT IDENTITY. The spec is canonical-first and the projection between the two
    # identities runs ONE WAY -- v1 -> v2 resolves through a normative order, and a seller
    # MUST NOT synthesize a v1 ``format_id`` by inverting a structural match -- so
    # ``format_kind`` is the identity every layer shares and the deprecated ``format_id`` is
    # a RETAINED BUYER ASSERTION: stored verbatim, echoed to a legacy peer, never what
    # business logic keys on.
    #
    # ``format_kind`` is nullable because a legacy reference only has a kind once something
    # projects it, and the sixth normative step is to fail closed rather than guess one.
    #
    # The assertion needs TWO columns because one value cannot serve both obligations: the
    # echo must be VERBATIM (sync_creatives owes the buyer its own format_id back), while a
    # COMPARISON must canonicalize ``agent_url`` first, which ``core/format-id.json`` makes
    # a MUST. So ``legacy_format_id`` keeps the document as sent -- agent_url, id and every
    # parameter ``FormatId`` declares -- and ``legacy_format_key`` carries
    # the ``FormatKey`` of it, indexed, so the comparison is exact rather than
    # tolerant and a filter can use the index.
    #
    # ``CreativeFormatIdentity.from_row`` is the ONE reader of these four. The two-arm
    # exclusivity is not a CHECK constraint: it is a protocol rule the request and state
    # models both enforce as a oneOf on the way in, and restating it here would be another
    # place for it to drift.
    # NOT NULL: the canonical identifier every layer keys on, so a row without one has no
    # identity ``CreativeFormatIdentity.from_row`` can read. The write path refuses a
    # creative whose reference has no canonical projection (``creative_identity_of``), and
    # this constraint is what makes that refusal the only way in rather than a guard a new
    # caller could route around. Migration b4f1a9c27d53 projects pre-existing NULL rows.
    format_kind: Mapped[str] = mapped_column(String(100), nullable=False)
    format_option_ref: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    legacy_format_id: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    legacy_format_key: Mapped[str | None] = mapped_column(String, nullable=True)
    # AdCP CreativeStatus member: the buyer-facing reader (list_creatives) parses this
    # column through the closed spec enum, so a non-member default (this was "pending")
    # makes every row written with the field omitted unreadable. No CHECK constraint or
    # PG enum backs it — the spec enum widens over time and DDL would turn a spec bump
    # into a boot-blocking migration.
    status: Mapped[str] = mapped_column(String(50), nullable=False, default="pending_review")

    # Data field stores creative content and metadata as JSON
    data: Mapped[dict] = mapped_column(JSONType, nullable=False, default=dict)

    # Relationships and metadata
    group_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, server_default=func.current_timestamp()
    )
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    strategy_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Relationships
    tenant = relationship("Tenant", backref="creatives")
    reviews = relationship("CreativeReview", back_populates="creative", cascade="all, delete-orphan")

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(["tenant_id", "principal_id"], ["principals.tenant_id", "principals.principal_id"]),
        Index("idx_creatives_tenant", "tenant_id"),
        Index("idx_creatives_principal", "tenant_id", "principal_id"),
        Index("idx_creatives_status", "status"),
        # The retained assertion's canonical comparison key. One column, so the
        # list_creatives format_ids filter is an indexed IN over keys rather than a
        # disjunction of per-pair column comparisons.
        Index("idx_creatives_legacy_format_key", "legacy_format_key"),
    )


class CreativeReview(Base):
    """Creative review records for analytics and learning.

    Stores AI and human review decisions to enable:
    - Review history tracking per creative
    - AI accuracy measurement and improvement
    - Human override analytics
    - Confidence threshold tuning
    """

    __tablename__ = "creative_reviews"

    review_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    creative_id: Mapped[str] = mapped_column(String(100), nullable=False)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    principal_id: Mapped[str] = mapped_column(String(100), nullable=False)

    # Review metadata
    reviewed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    review_type: Mapped[str] = mapped_column(String(20), nullable=False)
    reviewer_email: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # AI decision
    ai_decision: Mapped[str | None] = mapped_column(String(20), nullable=True)
    confidence_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    policy_triggered: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Review details
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    recommendations: Mapped[dict | None] = mapped_column(JSONType, nullable=True)

    # Learning system
    human_override: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    final_decision: Mapped[str] = mapped_column(String(20), nullable=False)

    # Relationships
    creative = relationship("Creative", back_populates="reviews")
    tenant = relationship("Tenant", overlaps="creative,reviews")

    __table_args__ = (
        ForeignKeyConstraint(
            ["creative_id", "tenant_id", "principal_id"],
            ["creatives.creative_id", "creatives.tenant_id", "creatives.principal_id"],
            ondelete="CASCADE",
        ),
        Index("ix_creative_reviews_creative_id", "creative_id"),
        Index("ix_creative_reviews_tenant_id", "tenant_id"),
        Index("ix_creative_reviews_reviewed_at", "reviewed_at"),
        Index("ix_creative_reviews_review_type", "review_type"),
        Index("ix_creative_reviews_final_decision", "final_decision"),
    )


class CreativeAssignment(Base):
    """Creative assignments to media buy packages.

    Supports adcp#208 creative management capabilities:
    - weight: Rotation weight for creative delivery (0-100)
    - placement_ids: Placement-specific targeting within package
    """

    __tablename__ = "creative_assignments"

    assignment_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    creative_id: Mapped[str] = mapped_column(String(100), nullable=False)
    principal_id: Mapped[str] = mapped_column(String(100), nullable=False)
    media_buy_id: Mapped[str] = mapped_column(String(100), nullable=False)
    package_id: Mapped[str] = mapped_column(String(100), nullable=False)
    # Omission is unweighted; a default would silently replace explicit None with 100.
    weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    # adcp#208: placement-specific targeting within package
    placement_ids: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    placement_refs: Mapped[list[LibraryPlacementReference] | None] = mapped_column(
        JSONType(model=LibraryPlacementReference, is_list=True), nullable=True
    )
    # Whether the assignment came in through a package's inline ``creatives``. The two
    # package arrays replace different sets (update_media_buy.mdx): ``creatives`` "Replace
    # assigned inline creative bodies", ``creative_assignments`` "Replace assigned library
    # creatives", so the inline replacement drops only rows marked here.
    inline: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    # Relationships
    tenant = relationship("Tenant")

    __table_args__ = (
        ForeignKeyConstraint(
            ["creative_id", "tenant_id", "principal_id"],
            ["creatives.creative_id", "creatives.tenant_id", "creatives.principal_id"],
        ),
        ForeignKeyConstraint(["media_buy_id"], ["media_buys.media_buy_id"]),
        # The package is one its buy holds (media_packages' primary key).
        ForeignKeyConstraint(
            ["media_buy_id", "package_id"],
            ["media_packages.media_buy_id", "media_packages.package_id"],
            name="fk_creative_assignments_package_composite",
        ),
        Index("idx_creative_assignments_tenant", "tenant_id"),
        Index("idx_creative_assignments_creative", "creative_id"),
        Index("idx_creative_assignments_media_buy", "media_buy_id"),
        UniqueConstraint("tenant_id", "creative_id", "media_buy_id", "package_id", name="uq_creative_assignment"),
        CheckConstraint(
            "placement_refs IS NULL OR placement_ids IS NULL",
            name="ck_creative_assignments_one_route",
        ),
        CheckConstraint(
            "placement_refs IS NULL OR jsonb_array_length(placement_refs) >= 1",
            name="ck_creative_assignments_refs_nonempty",
        ),
    )


class Account(Base):
    """Billing account per AdCP spec (core/account.json).

    Represents the relationship between a buyer and seller, determining
    rate cards, payment terms, and billing entity.
    """

    __tablename__ = "accounts"

    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), primary_key=True
    )
    account_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    # Required fields (AdCP spec)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)

    # Optional fields (AdCP spec)
    advertiser: Mapped[str | None] = mapped_column(String(255), nullable=True)
    billing_proxy: Mapped[str | None] = mapped_column(String(255), nullable=True)
    operator: Mapped[str | None] = mapped_column(String(255), nullable=True)
    billing: Mapped[str | None] = mapped_column(String(20), nullable=True)
    rate_card: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payment_terms: Mapped[str | None] = mapped_column(String(20), nullable=True)
    account_scope: Mapped[str | None] = mapped_column(String(20), nullable=True)
    brand: Mapped[BrandReference | None] = mapped_column(JSONType(model=BrandReference), nullable=True)
    credit_limit: Mapped[CreditLimit | None] = mapped_column(JSONType(model=CreditLimit), nullable=True)
    setup: Mapped[Setup | None] = mapped_column(JSONType(model=Setup), nullable=True)
    governance_agents: Mapped[list[GovernanceAgent] | None] = mapped_column(
        JSONType(model=GovernanceAgent, is_list=True), nullable=True
    )
    # Account-level notification subscribers (#1592 T2). Whole-array declarative
    # replace (maxItems 16, always read and written entire), so a column rather
    # than a table: there is no cross-account query and no per-entry lifecycle.
    # NULL and [] are DIFFERENT states the wire must distinguish -- NULL means
    # "never configured" (the field is omitted from the echo) and [] means
    # "explicitly cleared" (the echo carries an empty array). JSONType uses
    # JSONB(none_as_null=True), so that distinction survives the round trip; do
    # not collapse it with a falsy check.
    notification_configs: Mapped[list[NotificationConfig] | None] = mapped_column(
        JSONType(model=NotificationConfig, is_list=True), nullable=True
    )
    # Legal/billing entity, permitted in BOTH sync_accounts entry modes and
    # echoed back on the response ("echoed from the request ... Bank details are
    # omitted (write-only)"). Whole-object declarative replace, so a column
    # rather than a table. `bank` IS persisted (the seller needs it to bill) and
    # stripped only on the way out -- see _scrub_business_entity.
    billing_entity: Mapped[BusinessEntity | None] = mapped_column(JSONType(model=BusinessEntity), nullable=True)
    sandbox: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)
    ext: Mapped[dict | None] = mapped_column(JSONType, nullable=True)

    # Internal fields (not in AdCP spec)
    principal_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    platform_mappings: Mapped[dict | None] = mapped_column(JSONType, nullable=True)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant", back_populates="accounts")

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'pending_approval', 'rejected', 'payment_required', 'suspended', 'closed')",
            name="ck_accounts_status",
        ),
        CheckConstraint(
            "billing IS NULL OR billing IN ({})".format(", ".join(repr(v) for v in BILLING_PARTY_VALUES)),
            name="ck_accounts_billing",
        ),
        CheckConstraint(
            "payment_terms IS NULL OR payment_terms IN ('net_15', 'net_30', 'net_45', 'net_60', 'net_90', 'prepay')",
            name="ck_accounts_payment_terms",
        ),
        CheckConstraint(
            "account_scope IS NULL OR account_scope IN ('operator', 'brand', 'operator_brand', 'agent')",
            name="ck_accounts_account_scope",
        ),
        Index("idx_accounts_tenant", "tenant_id"),
        Index("idx_accounts_status", "status"),
        Index("idx_accounts_operator", "operator"),
        # The natural key is IDENTITY, not a search convenience: every resolver
        # reads this tuple (get_by_natural_key resolves a buyer's sync_accounts
        # entry, list_by_natural_key detects ambiguity). salesagent-8sfr made the
        # components immutable so an account cannot be re-keyed; without this
        # index a second CREATE could still land on an occupied key, and then
        # get_by_natural_key().first() answers non-deterministically while
        # list_by_natural_key reports the key unresolvable. The repository's
        # collision check is the good error message; this index is the invariant,
        # and the only thing that closes the check-then-insert race.
        #
        # Two different NULL mechanics, each doing its own job:
        # - COALESCE(sandbox, false) because NULL and false are the SAME key to
        #   get_by_natural_key ("sandbox IS NULL OR sandbox = false"); NULLS NOT
        #   DISTINCT would not merge them, since it equates NULLs to each other,
        #   never to a non-NULL value.
        # - NULLS NOT DISTINCT so a NULL `operator` or a NULL brand_id still
        #   enforces uniqueness on the rest of the tuple, matching the sibling
        #   idx_media_buys_idempotency_key / idx_idempotency_attempts_lookup.
        #
        # PARTIAL on brand.domain for the same reason that sibling is partial on
        # idempotency_key: an account with no brand domain has no natural key at
        # all. The admin form permits one (brand is None when the field is blank)
        # and no resolver can ever reach it — every lookup supplies a domain — so
        # constraining keyless rows would forbid a legitimate shape while
        # preventing no ambiguity.
        Index(
            "uq_accounts_natural_key",
            "tenant_id",
            "operator",
            text("(brand ->> 'domain')"),
            text("(brand ->> 'brand_id')"),
            text("COALESCE(sandbox, false)"),
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("(brand ->> 'domain') IS NOT NULL"),
        ),
    )


class AgentAccountAccess(Base):
    """Junction table linking principals (agents) to accounts they can access.

    Enables multi-agent visibility scoping: different agents see different accounts.
    """

    __tablename__ = "agent_account_access"

    tenant_id: Mapped[str] = mapped_column(String(50), nullable=False, primary_key=True)
    principal_id: Mapped[str] = mapped_column(String(50), nullable=False, primary_key=True)
    account_id: Mapped[str] = mapped_column(String(100), nullable=False, primary_key=True)
    granted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["principals.tenant_id", "principals.principal_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            ["accounts.tenant_id", "accounts.account_id"],
            ondelete="CASCADE",
        ),
        Index("idx_agent_account_access_account", "tenant_id", "account_id"),
    )


# Statuses in which the seller has NOT yet committed to running the buy. The
# `confirmed_at` field ("when the seller committed to this media buy")
# carries no commitment instant for these — on get_media_buys it is serialized as
# PRESENT-AND-NULL, because the pinned item schema types it {"type": ["string",
# "null"]} AND lists it in `required`. "Absent" is only true of the create
# response's not-yet-committed branches, which omit the field entirely.
#
# This is the SINGLE source of truth for "seller committed", consulted by both the
# create path and the repository's write-once confirmation stamp
# (`_stamp_confirmation_if_needed`), so adding a not-yet-committed status here
# reaches both. That is a shared definition, not a guarantee of agreement: each
# consumer still decides independently what to DO with it, and only the tests
# grade that they agree.
#
# Adopted verbatim from PR #1544 (GH #1928 requires reconciling with it rather
# than deciding these semantics independently), minus its `finalizing` member —
# that status belongs to #1544's finalize-lease/recovery machinery, which this
# branch does not carry.
class PersistedMediaBuyStatus(StrEnum):
    """The closed vocabulary the ``media_buys.status`` column may hold.

    A superset of the pinned wire enum (``adcp.types.MediaBuyStatus``): every wire
    member is persistable, plus the states this seller keeps that the protocol has
    no word for (an approval queue, a draft, an adapter failure). The wire
    projection lives in ``src.core.tools._media_buy_status`` — presentation, and
    one of several possible ones.

    ``StrEnum``, so a member IS its value: existing ``== "draft"`` comparisons,
    set/dict membership, SQLAlchemy binds against the ``String`` column and JSON
    serialization all behave exactly as the bare string did.
    """

    # Wire-visible — these are also members of adcp.types.MediaBuyStatus.
    PENDING_CREATIVES = "pending_creatives"
    PENDING_START = "pending_start"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    REJECTED = "rejected"
    CANCELED = "canceled"
    # Persisted-only — no protocol member; the wire projection maps them.
    DRAFT = "draft"
    PENDING = "pending"
    PENDING_APPROVAL = "pending_approval"
    PENDING_ACTIVATION = "pending_activation"
    SCHEDULED = "scheduled"
    APPROVED = "approved"
    READY = "ready"
    FAILED = "failed"

    @classmethod
    def parse(cls, raw: str | None, *, media_buy_id: str | None) -> "PersistedMediaBuyStatus":
        """The member *raw* spells, or ``AdCPPersistedStateError``.

        The ONE coercion between the ``String`` column and the vocabulary. Casing is
        spelling, not meaning, so it is normalized here rather than tolerated by each
        reader; anything with no member is a seller-side store defect and is refused
        at the door it arrives at, never interpreted, defaulted, or passed through.

        ``media_buy_id`` is required to SPELL, and still nullable to pass: a caller
        with no row identity writes ``media_buy_id=None`` and says so. A defaulted
        keyword is a permission to omit, and an omitted id yields a refusal that
        names no row — a defect nobody sees until they are reading a log.

        Refusing is the whole point. A defaulted unknown state reaches the buyer as a
        lifecycle claim nobody defined, and the pinned item schema forbids the
        document it produces (``status: "active"`` with a null ``confirmed_at`` fails
        the ``allOf``/``if`` guard). Owner ruling A3: unknown values are refused at
        the write boundary, never defaulted at read.
        """
        member = cls.parse_or_none(raw)
        if member is None:
            # The buy, the column and the legal member set travel as typed details,
            # not as an authored message: buyer-facing text is a function of the code
            # (``AdCPSalesAgentError.message``), so the raise site names the subject
            # instead of writing the sentence.
            raise AdCPPersistedStateError(
                details=ConfigurationDetails(
                    media_buy_id=media_buy_id,
                    rejected_value=raw,
                    accepted_values=sorted(m.value for m in cls),
                ),
                field="status",
            )
        return member

    @classmethod
    def parse_or_none(cls, raw: str | None) -> "PersistedMediaBuyStatus | None":
        """The member *raw* spells, or ``None`` — the non-raising half of :meth:`parse`.

        Exists for the one caller that must NOT raise: the seller-commitment
        predicate reads an unknown state as "not committed", because raising there
        would abort a legitimate status write over a value its caller did not choose,
        while defaulting to committed would mint a commitment instant for a state
        nobody defined. Both doors that can refuse do; the predicate is not a door.
        """
        try:
            return cls((raw or "").lower())
        except ValueError:
            return None

    @property
    def seller_confirmed(self) -> bool:
        """Whether reaching this status means the seller committed to running the buy.

        This is domain, not presentation: it is *why* ``confirmed_at`` gets stamped,
        and its consumer is the writer.

        Fail-closed by construction. The COMMITTED members are listed and everything
        else is the complement, so a member added to this enum without a decision
        counts as NOT committed — the safe answer, because reading an unknown state
        as committed would mint a seller-commitment instant that reaches the buyer's
        wire. Adopted from PR #1544 (GH #1928 reconciles rather than re-decides),
        minus its ``finalizing`` member, which belongs to finalize-lease machinery
        this branch does not carry.
        """
        return self in _SELLER_COMMITTED_STATUSES


# Listed, not derived: see PersistedMediaBuyStatus.seller_confirmed for why the
# COMMITTED side is the one written out.
_SELLER_COMMITTED_STATUSES: frozenset[PersistedMediaBuyStatus] = frozenset(
    {
        PersistedMediaBuyStatus.ACTIVE,
        PersistedMediaBuyStatus.APPROVED,
        PersistedMediaBuyStatus.READY,
        PersistedMediaBuyStatus.SCHEDULED,
        PersistedMediaBuyStatus.PENDING_ACTIVATION,
        # PENDING_CREATIVES is deliberately ABSENT. It is a hold: the buy is waiting on
        # creative approval and the ad server has not been contacted, so there is no
        # seller commitment to record. Membership here made the repository stamp a
        # write-once, buyer-visible confirmed_at at the moment of the hold, and a buy
        # that later failed ended `failed` still carrying it.
        #
        # Grounded in the pin, not in preference: create-media-buy-response.json @ 3.1.1
        # types confirmed_at ["string","null"], describes it as "May be null in deferred
        # or manual-approval flows until seller commitment occurs", and constrains it in
        # exactly one direction -- if confirmed_at is null then status MUST NOT be
        # "active". A held buy is a manual-approval flow and is not `active`, so NULL is
        # the conformant value; ACTIVE remains in this set, so the stamp lands at
        # activation instead. Removing the member makes the bad stamp unrepresentable
        # rather than merely unreached.
        PersistedMediaBuyStatus.PENDING_START,
        PersistedMediaBuyStatus.PAUSED,
        PersistedMediaBuyStatus.COMPLETED,
        PersistedMediaBuyStatus.CANCELED,
    }
)


def is_media_buy_seller_confirmed(status: str | None) -> bool:
    """True once the seller has committed to running the buy (confirmed_at is set).

    The coercion boundary between the ``String`` column and the vocabulary. The
    column is not yet typed and callers still pass raw strings, so a value with no
    member can arrive here — and it must read as NOT committed rather than raising
    or defaulting to committed. Both failure modes are real: raising would abort a
    legitimate status write over a value the writer did not choose, and defaulting
    to committed would mint a seller-commitment instant for a state nobody defined.

    Case-insensitive, and an empty/missing status reads as not-confirmed — we never
    claim commitment from an unknown state.

    The string-boundary adapter for :attr:`PersistedMediaBuyStatus.seller_confirmed`,
    which is the single implementation of the predicate. Parsing first (rather than
    testing a raw string against the member set) is what keeps the two from drifting:
    there is one place that decides what a column string MEANS, and one place that
    decides what a member IMPLIES.
    """
    member = PersistedMediaBuyStatus.parse_or_none(status)
    return member is not None and member.seller_confirmed


class MediaBuy(Base):
    __tablename__ = "media_buys"

    #: Columns the repository owns outright. ``revision`` is the buyer's concurrency
    #: token and ``confirmed_at`` is the seller-commitment instant; both are derived
    #: from a write the repository performs, never supplied by a caller.
    _SEAM_MANAGED_FIELDS = frozenset({"confirmed_at", "revision"})

    def __init__(self, **kwargs: object) -> None:
        """Reject construction that presets a repository-managed column.

        A row built with ``confirmed_at`` already set never passed
        ``_stamp_confirmation_if_needed``, and one built with a chosen ``revision``
        never took part in the concurrency protocol the token exists for. Neither can be
        caught by *detecting* the shape instead: an AST fixture has to know every spelling
        of a constructor call, and a spelling it does not know is a silent hole.
        ``MediaBuy(**kwargs)`` is one of those, because a double-star call carries a
        single keyword whose ``arg`` is ``None``.

        Raising here removes the shape instead of recognising it, so no spelling has to
        be enumerated: ``MediaBuy(confirmed_at=...)``, ``models.MediaBuy(revision=...)``
        and ``MB(**{"revision": 1})`` all fail identically.

        The repository is not exempted and does not need to be — it constructs the row
        without these fields and then stamps them by attribute assignment, which is
        where the value is actually derived.
        """
        # ``None`` is not a preset. A caller writing ``confirmed_at=None`` is stating the
        # column's own default, which no more bypasses the stamp than omitting it does;
        # refusing it would make the guard about the KEY rather than about the value, and
        # a test that opts out of factory seeding by passing an explicit ``None`` would
        # have to work around the model instead of being served by it.
        preset = {field for field in self._SEAM_MANAGED_FIELDS if kwargs.get(field) is not None}
        if preset:
            raise TypeError(
                f"MediaBuy cannot be constructed with repository-managed field(s) "
                f"{sorted(preset)}: revision is assigned by the concurrency protocol and "
                f"confirmed_at by _stamp_confirmation_if_needed. Construct the row without "
                f"them and let MediaBuyRepository derive them."
            )
        super().__init__(**kwargs)

    media_buy_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    principal_id: Mapped[str] = mapped_column(String(50), nullable=False)
    order_name: Mapped[str] = mapped_column(String(255), nullable=False)
    # The buyer's own display label, echoed verbatim. ``order_name`` is generated for the ad server.
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    advertiser_name: Mapped[str] = mapped_column(String(255), nullable=False)
    campaign_objective: Mapped[str | None] = mapped_column(String(100), nullable=True)
    kpi_goal: Mapped[str | None] = mapped_column(String(255), nullable=True)
    budget: Mapped[Decimal | None] = mapped_column(DECIMAL(15, 2))
    currency: Mapped[str] = mapped_column(String(3), nullable=True, default="USD")
    start_date: Mapped[Date] = mapped_column(Date, nullable=False)
    end_date: Mapped[Date] = mapped_column(Date, nullable=False)
    start_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    # Monotonic optimistic-concurrency counter (`revision`). Starts at
    # 1 on create; bumped by MediaBuyRepository on every successful mutation.
    # Persisted rather than derived: buyers treat it as a concurrency token, so it
    # MUST strictly increase, and anything derived from timestamps collides when
    # two updates land inside the clock resolution.
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    # The instant the seller COMMITTED to running the buy (AdCP.1
    # `confirmed_at`), written once. Distinct from approved_at only in intent —
    # on the manual-approval path it IS the approval instant, while on the
    # synchronous auto-approve path a successful create_media_buy response is
    # itself the confirmation. NULL until commitment.
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # An unfulfilled create may leave an operator reconciliation record with no buyer-visible buy.
    initial_booking_failed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    # The buy-level creative upload deadline the adapter reported on create
    # (create-media-buy-response.json `creative_deadline`), kept so get_media_buys
    # reports the same value. NULL when the adapter set none.
    creative_deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    raw_request: Mapped[dict] = mapped_column(JSONType, nullable=False)
    strategy_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    account_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Canonical hash of the request as hashed by the idempotency probe (see
    # src.core.idempotency_canonical). raw_request is NOT canonicalizable —
    # it carries injected package_ids and alias-dependent field names — so the
    # degraded idempotency fallback conflict-checks against this stored hash.
    # NULL on rows that predate the column (legacy: no conflict signal).
    payload_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="RFC 8785 JCS SHA-256 of the create request (excluded fields stripped); degraded-path IDEMPOTENCY_CONFLICT signal",
    )

    # Relationships
    tenant = relationship("Tenant", back_populates="media_buys", overlaps="media_buys")
    #: ADMIN-ONLY READ. One reader: src/admin/services/dashboard_service.py, which needs
    #: the advertiser's display name and joinedloads this through MediaBuyRepository. A
    #: tool must not traverse it — a tool reads `identity.principal`, and reaching a
    #: Principal row off a media buy is the traversal the TID251 ban on the ORM class
    #: cannot see. This relationship exists only because the admin UI genuinely reads it;
    #: ``Tenant`` declares no ``principals`` relationship for the same reason.
    principal = relationship(
        "Principal",
        foreign_keys=[tenant_id, principal_id],
        primaryjoin="and_(MediaBuy.tenant_id==Principal.tenant_id, MediaBuy.principal_id==Principal.principal_id)",
        overlaps="media_buys,tenant",
    )
    strategy = relationship("Strategy", back_populates="media_buys")
    packages = relationship("MediaPackage", back_populates="media_buy", cascade="all, delete-orphan")
    placements: Mapped[list["MediaBuyPlacement"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", back_populates="media_buy", overlaps="connection,placements"
    )
    account = relationship(
        "Account",
        foreign_keys=[tenant_id, account_id],
        primaryjoin="and_(MediaBuy.tenant_id==Account.tenant_id, MediaBuy.account_id==Account.account_id)",
        overlaps="media_buys,principal,tenant",
        viewonly=True,
    )
    # Removed tasks and context relationships - using ObjectWorkflowMapping instead

    __table_args__ = (
        UniqueConstraint("tenant_id", "media_buy_id", name="uq_media_buys_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["principals.tenant_id", "principals.principal_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["strategy_id"],
            ["strategies.strategy_id"],
            ondelete="SET NULL",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            ["accounts.tenant_id", "accounts.account_id"],
            ondelete="SET NULL",
        ),
        Index("idx_media_buys_tenant", "tenant_id"),
        Index("idx_media_buys_status", "status"),
        Index("idx_media_buys_strategy", "strategy_id"),
        Index("idx_media_buys_account", "account_id"),
        # Dup-booking backstop, scoped per the spec's idempotency tuple
        # (agent + account + key) EXACTLY — no extra dimensions in uniqueness.
        # NULLS NOT DISTINCT so a NULL account (no sub-account) still enforces
        # uniqueness on the rest of the tuple; partial so keyless legacy rows
        # stay out of the index.
        Index(
            "idx_media_buys_idempotency_key",
            "tenant_id",
            "principal_id",
            "account_id",
            "idempotency_key",
            unique=True,
            postgresql_where=text("idempotency_key IS NOT NULL"),
            postgresql_nulls_not_distinct=True,
        ),
    )


class IdempotencyAttempt(Base):
    """Cached verbatim SUCCESS response keyed by (tenant, principal, account, idempotency_key).

    The unique scope is the spec's idempotency tuple — (authenticated agent,
    account, key) — EXACTLY. ``tool_name`` is recorded for observability but
    deliberately NOT part of uniqueness or lookups: per the spec, the same key
    reused across two different mutating tools with different payloads is an
    ``IDEMPOTENCY_CONFLICT``, never two independent caches. (General principle:
    spec-defined scope tuples are implemented as written; extra dimensions may
    exist as columns but never in uniqueness/lookup semantics.)

    idempotency: retrying a mutating tool call with the same
    idempotency_key must return the ORIGINAL success response byte-for-byte
    (marked `replayed: true`), and errors are NEVER cached — a retry after an
    error re-executes. This table is the verbatim success cache: it stores the
    original response envelope plus the RFC 8785 canonical hash of the request
    payload, so a replay returns the stored envelope unchanged and a same-key /
    different-payload retry is rejected with `IDEMPOTENCY_CONFLICT`.

    `MediaBuy.idempotency_key` (the partial unique index on `media_buys`) remains
    the dup-booking backstop — it guarantees a single ad-server booking even
    under a concurrent same-key race; this table holds the verbatim response to
    replay once the winner has committed.

    `expires_at` enforces an explicit TTL — expired rows are treated as absent at
    the read path. When the original buy still exists, a post-expiry retry hits
    the `MediaBuy.idempotency_key` backstop and rejects fail-closed
    (`IDEMPOTENCY_EXPIRED`); a within-TTL retry whose cache row is missing or
    unusable rejects transient — verbatim replay is byte-for-byte or nothing,
    never a fabricated body. The default TTL is announced via
    `get_adcp_capabilities.adcp.idempotency.replay_ttl_seconds` (86400 = 24h).
    """

    __tablename__ = "idempotency_attempts"

    attempt_id: Mapped[str] = mapped_column(String(50), primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    principal_id: Mapped[str] = mapped_column(String(50), nullable=False)
    account_id: Mapped[str | None] = mapped_column(
        # String(100) matches accounts.account_id (and every other account_id
        # column) — the same logical value joins on the degraded-path lookup.
        String(100),
        nullable=True,
        comment="Resolved account scope (AdCP idempotency scope is agent+account+key); NULL when the buy targets no sub-account",
    )
    tool_name: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        comment="Tool that produced the cached success (observability only — NOT part of the unique scope)",
    )
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    payload_hash: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        comment="RFC 8785 JCS SHA-256 of the request payload (excluded fields stripped); enables IDEMPOTENCY_CONFLICT detection",
    )
    # Bare JSONType (no model=) is deliberate: the envelope must replay
    # byte-for-byte, and typed coercion on read could rewrite it. The
    # {"status", "response"} shape is written by
    # IdempotencyAttemptRepository.record_success and read by
    # _replay_cached_success — do not migrate to a typed model in a
    # "legacy JSONType" sweep without confirming coercion preserves
    # verbatim fidelity.
    response_envelope: Mapped[dict] = mapped_column(
        JSONType,
        nullable=False,
        comment="Verbatim original success response envelope; returned unchanged on replay (marked replayed=true)",
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Relationships
    tenant = relationship("Tenant")

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["principals.tenant_id", "principals.principal_id"],
            ondelete="CASCADE",
        ),
        Index(
            "idx_idempotency_attempts_lookup",
            "tenant_id",
            "principal_id",
            "account_id",
            "idempotency_key",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("idx_idempotency_attempts_expires_at", "expires_at"),
    )


class MediaPackage(Base):
    """Media package model for structured querying of media buy packages.

    Stores packages separately from MediaBuy.raw_request for efficient lookups
    by package_id, which is needed for creative assignments.

    AdCP package-level fields (budget, bid_price, pacing) are stored as dedicated
    columns for query performance and data integrity, while package_config maintains
    the full package structure for backward compatibility.
    """

    __tablename__ = "media_packages"

    media_buy_id: Mapped[str] = mapped_column(
        String(100), ForeignKey("media_buys.media_buy_id", ondelete="CASCADE"), primary_key=True, nullable=False
    )
    package_id: Mapped[str] = mapped_column(String(100), primary_key=True, nullable=False)

    booked_version_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("product_versions.version_id", ondelete="RESTRICT"), nullable=False
    )
    booked_version: Mapped["ProductVersion"] = relationship()

    # AdCP package-level fields (extracted for querying and constraints)
    budget: Mapped[Decimal | None] = mapped_column(
        DECIMAL(15, 2),
        nullable=True,
        comment="Package budget allocation (AdCP spec: number, package-level)",
    )
    bid_price: Mapped[Decimal | None] = mapped_column(
        DECIMAL(15, 2),
        nullable=True,
        comment="Bid price for auction-based pricing (AdCP spec: number, optional)",
    )
    pacing: Mapped[str | None] = mapped_column(
        String(20),
        nullable=True,
        comment="Pacing strategy: even, asap, front_loaded (AdCP enum)",
    )

    # Full package configuration (includes all AdCP fields + internal fields)
    package_config: Mapped[dict] = mapped_column(JSONType, nullable=False)

    # Relationships
    media_buy = relationship("MediaBuy", back_populates="packages")
    placements: Mapped[list["PackagePlacement"]] = relationship(
        back_populates="package", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        Index("idx_media_packages_media_buy", "media_buy_id"),
        Index("idx_media_packages_package", "package_id"),
        Index("idx_media_packages_budget", "budget", postgresql_where=text("budget IS NOT NULL")),
        CheckConstraint("budget > 0", name="ck_media_packages_budget_positive"),
        CheckConstraint("bid_price >= 0", name="ck_media_packages_bid_price_non_negative"),
        CheckConstraint(
            "pacing IN ('even', 'asap', 'front_loaded')",
            name="ck_media_packages_pacing_values",
        ),
    )


# DEPRECATED: Task and HumanTask models removed - replaced by WorkflowStep system
# Tables may still exist in database for backward compatibility but are not used by application
# Dashboard now uses only audit_logs table for activity tracking
# Workflow operations use WorkflowStep and ObjectWorkflowMapping tables


class AuditLog(Base):
    __tablename__ = "audit_logs"

    log_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    operation: Mapped[str] = mapped_column(String(100), nullable=False)
    principal_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    principal_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    adapter_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    details: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    strategy_id: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Relationships
    tenant = relationship("Tenant", back_populates="audit_logs")

    __table_args__ = (
        ForeignKeyConstraint(
            ["strategy_id"],
            ["strategies.strategy_id"],
            ondelete="SET NULL",
        ),
        Index("idx_audit_logs_tenant", "tenant_id"),
        Index("idx_audit_logs_timestamp", "timestamp"),
        Index("idx_audit_logs_strategy", "strategy_id"),
    )


class TenantManagementConfig(Base):
    __tablename__ = "superadmin_config"

    config_key: Mapped[str] = mapped_column(String(100), primary_key=True)
    config_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[str | None] = mapped_column(String(255), nullable=True)


# Backwards compatibility alias
SuperadminConfig = TenantManagementConfig


def usable_client_email(key_data: object) -> str | None:
    """The key document's ``client_email`` if it is a usable address, stripped; else ``None``.

    The single rule both the ``AdapterConfig.gam_service_account_json`` setter and the admin-UI
    validator (``_service_account_key_issue``) apply, so the email the setter stores and the one
    the validator accepts cannot disagree: a non-blank string, stripped. Anything else -- absent,
    blank, null, non-string, or a document that is not a JSON object -- is ``None``.
    """
    if not isinstance(key_data, dict):
        return None
    client_email = key_data.get("client_email")
    if isinstance(client_email, str) and client_email.strip():
        return client_email.strip()
    return None


class MediaBuyPlacement(Base):
    """The vendor order owned by one connection, independently of the seller buy ID."""

    __tablename__ = "media_buy_placements"

    media_buy_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(50), nullable=False)
    advertiser_id: Mapped[str] = mapped_column(String(100), nullable=False)
    order_id: Mapped[str] = mapped_column(String(100), nullable=False)
    line_item_creative_sizes: Mapped[BookedCreativeSizes | None] = mapped_column(
        JSONType(model=BookedCreativeSizes), nullable=True
    )
    media_buy: Mapped[MediaBuy] = relationship(back_populates="placements", overlaps="connection,placements")
    connection: Mapped["AdapterConfig"] = relationship(back_populates="placements")
    packages: Mapped[list["PackagePlacement"]] = relationship(
        back_populates="placement", cascade="all, delete-orphan", lazy="selectin", overlaps="package,placements"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "media_buy_id"], ["media_buys.tenant_id", "media_buys.media_buy_id"], ondelete="CASCADE"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connection_id"],
            ["ad_server_connections.tenant_id", "ad_server_connections.connection_id"],
            # Tenant cascades can remove both parents in either order; every
            # placement retained at commit must still have its owning connection.
            ondelete="NO ACTION",
            deferrable=True,
            initially="DEFERRED",
        ),
        Index("idx_media_buy_placements_tenant", "tenant_id"),
    )


class PackagePlacement(Base):
    """A seller package's connection membership and its vendor line items, if any."""

    __tablename__ = "package_placements"

    media_buy_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    package_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    connection_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    line_item_ids: Mapped[list[str]] = mapped_column(JSONType, nullable=False)
    held_associations: Mapped[list[HeldAssociation]] = mapped_column(
        JSONType(model=HeldAssociation, is_list=True), nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    placement: Mapped[MediaBuyPlacement] = relationship(back_populates="packages", overlaps="package,placements")
    package: Mapped[MediaPackage] = relationship(back_populates="placements", overlaps="placement,packages")

    __table_args__ = (
        ForeignKeyConstraint(
            ["media_buy_id", "connection_id"],
            ["media_buy_placements.media_buy_id", "media_buy_placements.connection_id"],
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["media_buy_id", "package_id"],
            ["media_packages.media_buy_id", "media_packages.package_id"],
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "jsonb_typeof(line_item_ids) = 'array'",
            name="ck_placement_line_items_array",
        ),
    )


class AdapterConfig(Base):
    __tablename__ = "ad_server_connections"

    connection_id: Mapped[str] = mapped_column(String(50), primary_key=True, default=lambda: uuid4().hex)

    tenant_id: Mapped[str] = mapped_column(
        String(50),
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    adapter_type: Mapped[str] = mapped_column(String(50), nullable=False)

    # Google Ad Manager
    gam_network_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    _gam_refresh_token: Mapped[str | None] = mapped_column(
        "gam_refresh_token",
        Text,
        nullable=True,
        comment="Encrypted OAuth refresh token (OAuth auth method). A credential to the publisher's GAM network.",
    )
    _gam_service_account_json: Mapped[str | None] = mapped_column(
        "gam_service_account_json",
        Text,
        nullable=True,
        comment="Encrypted service account key. Required to authenticate AS the service account when calling GAM API. Partner must also add the email to their GAM for access.",
    )
    # The stored key's client_email, set by the gam_service_account_json setter (pasted or
    # auto-provisioned key alike); the column comment below predates pasted keys.
    gam_service_account_email: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        comment="Email of auto-provisioned service account. Partner adds this to their GAM user list with appropriate permissions.",
    )
    gam_auth_method: Mapped[str] = mapped_column(String(50), nullable=False, server_default="oauth")
    gam_trafficker_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    gam_network_currency: Mapped[str | None] = mapped_column(
        String(3),
        nullable=True,
        comment="Primary currency code from GAM network (ISO 4217). Auto-populated on connection test.",
    )
    gam_secondary_currencies: Mapped[list | None] = mapped_column(
        JSONType,
        nullable=True,
        comment="Secondary currency codes enabled in GAM network (ISO 4217 array). Auto-populated on connection test.",
    )
    gam_network_timezone: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        comment="Timezone of the GAM network (e.g., 'America/New_York'). Auto-populated on connection test.",
    )
    requires_booking_review: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false", nullable=False
    )
    gam_manual_approval_required = synonym("requires_booking_review")
    gam_order_name_template: Mapped[str | None] = mapped_column(String(500), nullable=True)
    gam_line_item_name_template: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # AXE (Audience Exchange) custom targeting keys (AdCP spec requires separate keys for each purpose)
    # These are adapter-agnostic and work with GAM, Kevel, Mock, or any other adapter
    # Note: gam_axe_custom_targeting_key was removed - use the three separate keys below
    axe_include_key: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        comment="Custom targeting key for AXE include segments (axe_include_segment) - works with all adapters",
    )
    axe_exclude_key: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        comment="Custom targeting key for AXE exclude segments (axe_exclude_segment) - works with all adapters",
    )
    axe_macro_key: Mapped[str | None] = mapped_column(
        String(100),
        nullable=True,
        comment="Custom targeting key for AXE creative macro segments (enable_creative_macro) - works with all adapters",
    )

    # Custom targeting key ID mappings for GAM
    # Maps key names → GAM custom targeting key IDs (e.g., {"axe_include_segment": "123456789"})
    # This allows the adapter to resolve key names to IDs without additional API calls
    custom_targeting_keys: Mapped[dict] = mapped_column(JSONType, nullable=False, server_default=text("'{}'::jsonb"))

    # NOTE: gam_company_id (advertiser_id) is per-principal, stored in Principal.platform_mappings

    # Kevel
    kevel_network_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    kevel_api_key: Mapped[str | None] = mapped_column(String(100), nullable=True)
    kevel_manual_approval_required = synonym("requires_booking_review")

    # Mock
    mock_manual_approval_required = synonym("requires_booking_review")

    # Triton
    triton_station_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    triton_api_key: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Schema-driven configuration (coexists with legacy columns during migration)
    config_json: Mapped[dict] = mapped_column(
        JSONType,
        nullable=False,
        server_default=text("'{}'::jsonb"),
        comment="Schema-validated adapter configuration",
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant", back_populates="connections")
    placements: Mapped[list["MediaBuyPlacement"]] = relationship(back_populates="connection", passive_deletes="all")

    __table_args__ = (
        Index("idx_adapter_config_type", "adapter_type"),
        UniqueConstraint("tenant_id", "connection_id", name="uq_connections_tenant_id"),
    )

    @property
    def gam_service_account_json(self) -> str | None:
        """Get decrypted GAM service account JSON."""
        if not self._gam_service_account_json:
            return None
        from src.core.utils.encryption import decrypt_api_key

        try:
            return decrypt_api_key(self._gam_service_account_json)
        except ValueError as exc:
            raise AdCPConfigurationError(details=ConfigurationDetails(tenant_id=self.tenant_id)) from exc

    @gam_service_account_json.setter
    def gam_service_account_json(self, value: str | None) -> None:
        """Set encrypted GAM service account JSON, and ``gam_service_account_email`` with it.

        The email is the key's ``client_email``: every writer of the key (pasted in the
        admin UI or auto-provisioned) keeps the pair in step, and clearing the key clears
        the email, so it never names a credential that is no longer stored.
        """
        if not value:
            self._gam_service_account_json = None
            self.gam_service_account_email = None
            return

        from src.core.utils.encryption import encrypt_api_key

        self._gam_service_account_json = encrypt_api_key(value)
        try:
            key_data = json.loads(value)
        except json.JSONDecodeError:
            key_data = None
        self.gam_service_account_email = usable_client_email(key_data)

    @property
    def gam_refresh_token(self) -> str | None:
        """Get the decrypted GAM OAuth refresh token."""
        if not self._gam_refresh_token:
            return None
        from src.core.utils.encryption import decrypt_api_key

        try:
            return decrypt_api_key(self._gam_refresh_token)
        except ValueError as exc:
            raise AdCPConfigurationError(details=ConfigurationDetails(tenant_id=self.tenant_id)) from exc

    @gam_refresh_token.setter
    def gam_refresh_token(self, value: str | None) -> None:
        """Set the GAM OAuth refresh token, encrypted."""
        if not value:
            self._gam_refresh_token = None
            return

        from src.core.utils.encryption import encrypt_api_key

        self._gam_refresh_token = encrypt_api_key(value)


class CreativeAgent(Base):
    """Tenant-specific creative agent configuration.

    Each tenant can register custom creative agents in addition to the default
    AdCP creative agent at https://creative.adcontextprotocol.org
    """

    __tablename__ = "creative_agents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50),
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
        nullable=False,
    )
    agent_url: Mapped[str] = mapped_column(String(500), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=10)
    auth_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    auth_header: Mapped[str | None] = mapped_column(String(100), nullable=True)
    auth_credentials: Mapped[str | None] = mapped_column(Text, nullable=True)
    timeout: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant", back_populates="creative_agents")

    __table_args__ = (
        Index("idx_creative_agents_tenant", "tenant_id"),
        Index("idx_creative_agents_enabled", "enabled"),
    )


class SignalsAgent(Base):
    """Tenant-specific signals discovery agent configuration.

    Each tenant can register custom signals agents for product discovery enhancement.
    Priority and max_signal_products are configured per-product, not per-agent.
    """

    __tablename__ = "signals_agents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50),
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
        nullable=False,
    )
    agent_url: Mapped[str] = mapped_column(String(500), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    auth_type: Mapped[str | None] = mapped_column(String(50), nullable=True)  # "bearer", "api_key", etc.
    auth_header: Mapped[str | None] = mapped_column(String(100), nullable=True)  # e.g., "x-api-key", "Authorization"
    auth_credentials: Mapped[str | None] = mapped_column(Text, nullable=True)
    forward_promoted_offering: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    timeout: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant", back_populates="signals_agents")

    __table_args__ = (
        Index("idx_signals_agents_tenant", "tenant_id"),
        Index("idx_signals_agents_enabled", "enabled"),
    )


class GAMInventory(Base):
    __tablename__ = "gam_inventory"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    inventory_type: Mapped[str] = mapped_column(String(30), nullable=False)
    inventory_id: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    path: Mapped[list | None] = mapped_column(JSONType, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    inventory_metadata: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    last_synced: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant")

    __table_args__ = (
        UniqueConstraint("tenant_id", "inventory_type", "inventory_id", name="uq_gam_inventory"),
        Index("idx_gam_inventory_tenant", "tenant_id"),
        Index("idx_gam_inventory_type", "inventory_type"),
        Index("idx_gam_inventory_status", "status"),
        Index("idx_gam_inventory_tenant_type_status", "tenant_id", "inventory_type", "status"),
    )


class InventoryProfile(Base, JSONValidatorMixin):
    """Reusable inventory configuration template.

    An inventory profile is a named collection of:
    - Inventory (ad units, placements)
    - Creative formats (which formats work with this inventory)
    - Publisher properties (which sites/apps/properties this represents)
    - Optional default targeting rules

    Multiple products can reference the same profile. When the profile is updated,
    all products using it automatically reflect the changes.
    """

    __tablename__ = "inventory_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50),
        ForeignKey("tenants.tenant_id", ondelete="CASCADE"),
        nullable=False,
    )

    # Profile identification
    profile_id: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Inventory configuration
    # Structure: {
    #   "ad_units": ["23312403859", "23312403860"],
    #   "placements": ["45678901"],
    #   "include_descendants": true
    # }
    inventory_config: Mapped[dict] = mapped_column(JSONType, nullable=False)

    # Creative formats: the same two arms a product carries, and a linked product takes its
    # format contract from here (``Product.format_contract``).
    #
    # The canonical arm: core/product-format-declaration.json documents, stored as
    # ``products.format_options`` stores them. A profile authored today carries this one.
    format_options: Mapped[list[dict] | None] = mapped_column(JSONType, nullable=True)
    # The deprecated arm (FormatId objects): [{"agent_url": "...", "id": "display_300x250_image"}].
    # Nullable since migration a34a2ff137da, so a canonically-authored profile carries none;
    # a profile authored before then keeps the one it has, and its linked products are served
    # it as their legacy arm. Validated at database level via CHECK constraint (see migration:
    # rename_formats_to_format_ids), which tolerates NULL.
    format_ids: Mapped[list | None] = mapped_column(JSONType, nullable=True)

    # Optional default targeting template
    # Structure: AdCP targeting object
    targeting_template: Mapped[dict | None] = mapped_column(JSONType, nullable=True)

    # Optional GAM integration
    gam_preset_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    gam_preset_sync_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant")
    products = relationship("Product", back_populates="inventory_profile")
    # The publishers the profile sells, one selector per row; a linked product sells these.
    publisher_selections: Mapped[list["InventoryProfilePublisherSelection"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="InventoryProfilePublisherSelection.id",
        lazy="selectin",
    )

    @property
    def stored_publisher_properties(self) -> list[dict]:
        """The selectors this profile's publishers are stored as."""
        return [row.as_selector() for row in self.publisher_selections]

    __table_args__ = (
        UniqueConstraint("tenant_id", "profile_id", name="uq_inventory_profile"),
        Index("idx_inventory_profiles_tenant", "tenant_id"),
    )


class ProductInventoryMapping(Base):
    __tablename__ = "product_inventory_mappings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    product_id: Mapped[str] = mapped_column(String(50), nullable=False)
    inventory_type: Mapped[str] = mapped_column(String(30), nullable=False)
    inventory_id: Mapped[str] = mapped_column(String(50), nullable=False)
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())

    # Add foreign key constraint for product
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "product_id"],
            ["products.tenant_id", "products.product_id"],
            ondelete="CASCADE",
        ),
        Index("idx_product_inventory_mapping", "tenant_id", "product_id"),
        UniqueConstraint(
            "tenant_id",
            "product_id",
            "inventory_type",
            "inventory_id",
            name="uq_product_inventory",
        ),
    )


class FormatPerformanceMetrics(Base):
    """Cached historical reporting metrics for dynamic pricing (AdCP PR #79).

    Stores aggregated GAM reporting data by country + creative format.
    Much simpler than product-level: GAM naturally reports COUNTRY_CODE + CREATIVE_SIZE.
    Populated by scheduled job that queries GAM ReportService.
    Used to calculate floor_cpm, recommended_cpm, and estimated_exposures dynamically.
    """

    __tablename__ = "format_performance_metrics"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    country_code: Mapped[str | None] = mapped_column(String(3), nullable=True)
    creative_size: Mapped[str] = mapped_column(String(20), nullable=False)

    # Time period for these metrics
    period_start: Mapped[Date] = mapped_column(Date, nullable=False)
    period_end: Mapped[Date] = mapped_column(Date, nullable=False)

    # Volume metrics from GAM reporting (COUNTRY_CODE + CREATIVE_SIZE dimensions)
    total_impressions: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_clicks: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    total_revenue_micros: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    # Calculated pricing metrics (in USD)
    average_cpm: Mapped[Decimal | None] = mapped_column(DECIMAL(10, 2), nullable=True)
    median_cpm: Mapped[Decimal | None] = mapped_column(DECIMAL(10, 2), nullable=True)
    p75_cpm: Mapped[Decimal | None] = mapped_column(DECIMAL(10, 2), nullable=True)
    p90_cpm: Mapped[Decimal | None] = mapped_column(DECIMAL(10, 2), nullable=True)

    # Metadata
    line_item_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_updated: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())

    # Relationships
    tenant = relationship("Tenant")

    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "country_code",
            "creative_size",
            "period_start",
            "period_end",
            name="uq_format_perf_metrics",
        ),
        Index("idx_format_perf_tenant", "tenant_id"),
        Index("idx_format_perf_country_size", "country_code", "creative_size"),
        Index("idx_format_perf_period", "period_start", "period_end"),
    )


class GAMOrder(Base):
    __tablename__ = "gam_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    order_id: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    advertiser_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    advertiser_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    agency_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    agency_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    trafficker_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    trafficker_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    salesperson_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    salesperson_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    start_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    unlimited_end_date: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    total_budget: Mapped[float | None] = mapped_column(Float, nullable=True)
    currency_code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    external_order_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    po_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_modified_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_programmatic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    applied_labels: Mapped[list | None] = mapped_column(JSONType, nullable=True)
    effective_applied_labels: Mapped[list | None] = mapped_column(JSONType, nullable=True)
    custom_field_values: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    order_metadata: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    last_synced: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant")
    line_items = relationship(
        "GAMLineItem",
        back_populates="order",
        foreign_keys="GAMLineItem.order_id",
        primaryjoin="and_(GAMOrder.tenant_id==GAMLineItem.tenant_id, GAMOrder.order_id==GAMLineItem.order_id)",
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "order_id", name="uq_gam_orders"),
        Index("idx_gam_orders_tenant", "tenant_id"),
        Index("idx_gam_orders_order_id", "order_id"),
        Index("idx_gam_orders_status", "status"),
        Index("idx_gam_orders_advertiser", "advertiser_id"),
    )


class GAMLineItem(Base):
    __tablename__ = "gam_line_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    line_item_id: Mapped[str] = mapped_column(String(50), nullable=False)
    order_id: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    line_item_type: Mapped[str] = mapped_column(String(30), nullable=False)
    priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    start_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    unlimited_end_date: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    auto_extension_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    cost_per_unit: Mapped[float | None] = mapped_column(Float, nullable=True)
    discount_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    discount: Mapped[float | None] = mapped_column(Float, nullable=True)
    contracted_units_bought: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    delivery_rate_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    goal_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    primary_goal_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    primary_goal_units: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    impression_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    click_limit: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    target_platform: Mapped[str | None] = mapped_column(String(20), nullable=True)
    environment_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    allow_overbook: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    skip_inventory_check: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reserve_at_creation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    stats_impressions: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    stats_clicks: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    stats_ctr: Mapped[float | None] = mapped_column(Float, nullable=True)
    stats_video_completions: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    stats_video_starts: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    stats_viewable_impressions: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    delivery_indicator_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    delivery_data: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    targeting: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    creative_placeholders: Mapped[list | None] = mapped_column(JSONType, nullable=True)
    frequency_caps: Mapped[list | None] = mapped_column(JSONType, nullable=True)
    applied_labels: Mapped[list | None] = mapped_column(JSONType, nullable=True)
    effective_applied_labels: Mapped[list | None] = mapped_column(JSONType, nullable=True)
    custom_field_values: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    third_party_measurement_settings: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    video_max_duration: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    line_item_metadata: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    last_modified_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    creation_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_synced: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant")
    order = relationship(
        "GAMOrder",
        back_populates="line_items",
        foreign_keys=[tenant_id, order_id],
        primaryjoin="and_(GAMLineItem.tenant_id==GAMOrder.tenant_id, GAMLineItem.order_id==GAMOrder.order_id)",
        overlaps="tenant",
    )

    __table_args__ = (
        UniqueConstraint("tenant_id", "line_item_id", name="uq_gam_line_items"),
        Index("idx_gam_line_items_tenant", "tenant_id"),
        Index("idx_gam_line_items_line_item_id", "line_item_id"),
        Index("idx_gam_line_items_order_id", "order_id"),
        Index("idx_gam_line_items_status", "status"),
        Index("idx_gam_line_items_type", "line_item_type"),
    )


class SyncJob(Base):
    __tablename__ = "sync_jobs"

    sync_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    adapter_type: Mapped[str] = mapped_column(String(50), nullable=False)
    sync_type: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    triggered_by: Mapped[str] = mapped_column(String(50), nullable=False)
    triggered_by_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    progress: Mapped[dict | None] = mapped_column(JSONType, nullable=True)  # Real-time progress tracking

    # Relationships
    tenant = relationship("Tenant")

    __table_args__ = (
        Index("idx_sync_jobs_tenant", "tenant_id"),
        Index("idx_sync_jobs_status", "status"),
        Index("idx_sync_jobs_started", "started_at"),
    )

    def mark_failed(self, operator_message: str) -> None:
        """Record the failure. The status endpoints return ``error_message`` to the admin UI,
        so ``operator_message`` is fixed text: ``safe_error_message(exc, context)`` for a
        caught exception (which logs it under the reference the text ends with), never
        ``str(exc)``."""
        self.status = "failed"
        self.completed_at = datetime.now(UTC)
        self.error_message = operator_message


class Context(Base):
    """Simple conversation tracker for asynchronous operations.

    For synchronous operations, no context is needed.
    For asynchronous operations, workflow_steps table is the source of truth for status.
    This just tracks the conversation history for clarifications and refinements.
    """

    __tablename__ = "contexts"

    context_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    principal_id: Mapped[str] = mapped_column(String(50), nullable=False)

    # Simple conversation tracking
    conversation_history: Mapped[list] = mapped_column(JSONType, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    last_activity_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    # Relationships
    tenant = relationship("Tenant")
    principal = relationship(
        "Principal",
        foreign_keys=[tenant_id, principal_id],
        primaryjoin="and_(Context.tenant_id==Principal.tenant_id, Context.principal_id==Principal.principal_id)",
        overlaps="tenant",
    )
    # Direct object relationships removed - using ObjectWorkflowMapping instead
    workflow_steps = relationship("WorkflowStep", back_populates="context", cascade="all, delete-orphan")

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["principals.tenant_id", "principals.principal_id"],
            ondelete="CASCADE",
        ),
        Index("idx_contexts_tenant", "tenant_id"),
        Index("idx_contexts_principal", "principal_id"),
        Index("idx_contexts_last_activity", "last_activity_at"),
    )


class WorkflowStep(Base, JSONValidatorMixin):
    """Represents an individual step/task in a workflow.

    This serves as a work queue where each step can be queried, updated, and tracked independently.
    Steps represent tool calls, approvals, notifications, etc.
    """

    __tablename__ = "workflow_steps"

    # SQLAlchemy 2.0 style with Mapped[] annotations for proper type inference
    step_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    context_id: Mapped[str] = mapped_column(
        String(100),
        ForeignKey("contexts.context_id", ondelete="CASCADE"),
    )
    step_type: Mapped[str] = mapped_column(String(50))  # tool_call, approval, notification, etc.
    tool_name: Mapped[str | None] = mapped_column(String(100))  # MCP tool name if applicable
    request_data: Mapped[dict | None] = mapped_column(JSONType)  # Original request JSON
    response_data: Mapped[dict | None] = mapped_column(JSONType)  # Response/result JSON
    status: Mapped[str] = mapped_column(
        String(20), default="pending"
    )  # pending, in_progress, completed, failed, requires_approval
    owner: Mapped[str] = mapped_column(String(20))  # principal, publisher, system
    assigned_to: Mapped[str | None] = mapped_column(String(255))  # Specific user/system if assigned
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_message: Mapped[str | None] = mapped_column(Text)
    transaction_details: Mapped[dict | None] = mapped_column(JSONType)  # Actual API calls made to GAM, etc.
    comments: Mapped[list] = mapped_column(JSONType, default=list)  # Array of {user, timestamp, comment} objects

    # Relationships
    context = relationship("Context", back_populates="workflow_steps")
    object_mappings = relationship(
        "ObjectWorkflowMapping",
        back_populates="workflow_step",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        Index("idx_workflow_steps_context", "context_id"),
        Index("idx_workflow_steps_status", "status"),
        Index("idx_workflow_steps_owner", "owner"),
        Index("idx_workflow_steps_assigned", "assigned_to"),
        Index("idx_workflow_steps_created", "created_at"),
    )


class ObjectWorkflowMapping(Base):
    """Maps workflow steps to business objects throughout their lifecycle.

    This allows tracking all CRUD operations and workflow steps for any object
    (media_buy, creative, product, etc.) without tight coupling.

    Example: Query for 'media_buy', '1234' to see every action taken over its lifecycle.
    """

    __tablename__ = "object_workflow_mapping"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    object_type: Mapped[str] = mapped_column(String(50), nullable=False)
    object_id: Mapped[str] = mapped_column(String(100), nullable=False)
    step_id: Mapped[str] = mapped_column(
        String(100),
        ForeignKey("workflow_steps.step_id", ondelete="CASCADE"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    # Relationships
    workflow_step = relationship("WorkflowStep", back_populates="object_mappings")

    __table_args__ = (
        Index("idx_object_workflow_type_id", "object_type", "object_id"),
        Index("idx_object_workflow_step", "step_id"),
        Index("idx_object_workflow_created", "created_at"),
    )


class Strategy(Base, JSONValidatorMixin):
    """Strategy definitions for both production and simulation contexts.

    Strategies define behavior patterns for campaigns and simulations.
    Production strategies control pacing, bidding, and optimization.
    Simulation strategies (prefix 'sim_') enable testing scenarios.
    """

    __tablename__ = "strategies"

    strategy_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    tenant_id: Mapped[str | None] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=True
    )
    principal_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    config: Mapped[dict] = mapped_column(JSONType, nullable=False, default=dict)
    is_simulation: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant", back_populates="strategies", overlaps="strategies,tenant")
    principal = relationship("Principal", back_populates="strategies", overlaps="strategies,tenant")
    states = relationship("StrategyState", back_populates="strategy", cascade="all, delete-orphan")
    media_buys = relationship("MediaBuy", back_populates="strategy")

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"], ["principals.tenant_id", "principals.principal_id"], ondelete="CASCADE"
        ),
        Index("idx_strategies_tenant", "tenant_id"),
        Index("idx_strategies_principal", "tenant_id", "principal_id"),
        Index("idx_strategies_simulation", "is_simulation"),
    )

    @property
    def is_production_strategy(self) -> bool:
        """Check if this is a production (non-simulation) strategy."""
        return not self.is_simulation

    def get_config_value(self, key: str, default=None):
        """Get a configuration value with fallback."""
        return self.config.get(key, default) if self.config else default


class StrategyState(Base, JSONValidatorMixin):
    """Persistent state storage for simulation strategies.

    Stores simulation state like current time, triggered events,
    media buy states, etc. Enables pause/resume of simulations.
    """

    __tablename__ = "strategy_states"

    strategy_id: Mapped[str] = mapped_column(String(255), nullable=False, primary_key=True)
    state_key: Mapped[str] = mapped_column(String(255), nullable=False, primary_key=True)
    state_value: Mapped[dict] = mapped_column(JSONType, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    strategy = relationship("Strategy", back_populates="states")

    __table_args__ = (
        ForeignKeyConstraint(["strategy_id"], ["strategies.strategy_id"], ondelete="CASCADE"),
        Index("idx_strategy_states_id", "strategy_id"),
    )


class PropertyTag(Base, JSONValidatorMixin):
    """Metadata for property tags used in authorized properties.

    Provides human-readable names and descriptions for tags
    referenced in the list_authorized_properties response.
    """

    __tablename__ = "property_tags"

    tag_id: Mapped[str] = mapped_column(String(50), nullable=False, primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(50), nullable=False, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    tenant = relationship("Tenant", backref="property_tags")

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="CASCADE"),
        Index("idx_property_tags_tenant", "tenant_id"),
    )


#: How long a publisher's last successfully fetched adagents.json stays usable.
#: managed-networks.mdx: on a 5xx or timeout "serve the previously cached file for up to 24
#: hours", and "repeated failures MUST NOT extend the cache" -- the window is measured from the
#: most recent SUCCESSFUL fetch (``Publisher.fetched_at``), never from a failed attempt.
PUBLISHER_DOCUMENT_FRESHNESS = timedelta(hours=24)


class Publisher(Base, JSONValidatorMixin):
    """A publisher this tenant sells for, and the last valid adagents.json it served.

    One row per (tenant, publisher). ``adagents`` is the publisher's
    ``https://{domain}/.well-known/adagents.json`` as last fetched successfully; the
    authorized properties (:class:`PublisherProperty`) and the publisher's format catalog
    (:class:`PublisherFormatOption`) are derived from it on every successful fetch
    (``src/services/publisher_ingest.py``) and never written any other way.

    Authorization is not a stored flag. The publisher authorizes this agent while its
    document is fresh (:meth:`is_fresh`) and a derived property is in effect; past the
    window it authorizes nothing, evaluated at read time from ``fetched_at``.
    """

    __tablename__ = "publishers"

    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), primary_key=True
    )
    # Canonical (``src.core.http_utils.canonical_publisher_domain``): the host the document is fetched from.
    domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    display_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The last VALID document; NULL until the first successful fetch.
    adagents: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    catalog_etag: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # The document's own ``last_updated``: a fetched document older than this is refused.
    last_updated: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The last SUCCESSFUL fetch, which the freshness window is measured from.
    fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fetch_attempted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    fetch_status: Mapped[str] = mapped_column(String(20), nullable=False, default="never_fetched")
    fetch_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    properties: Mapped[list["PublisherProperty"]] = relationship(
        back_populates="publisher", cascade="all, delete-orphan", passive_deletes=True, order_by="PublisherProperty.id"
    )
    format_options: Mapped[list["PublisherFormatOption"]] = relationship(
        back_populates="publisher", cascade="all, delete-orphan", passive_deletes=True
    )

    @validates("domain")
    def _require_host(self, _key: str, value: str) -> str:
        """A publisher domain is a hostname, optionally with a port: the host its document is fetched from."""
        if not is_publisher_domain(value):
            raise InvalidDomainNameError()
        return value

    def is_fresh(self, now: datetime) -> bool:
        """Whether the stored document may still be used at *now* (:data:`PUBLISHER_DOCUMENT_FRESHNESS`)."""
        return self.fetched_at is not None and now - self.fetched_at <= PUBLISHER_DOCUMENT_FRESHNESS

    __table_args__ = (
        CheckConstraint(
            "fetch_status IN ('ok', 'not_found', 'invalid', 'unreachable', 'never_fetched')",
            name="ck_publishers_fetch_status",
        ),
        Index("idx_publishers_tenant", "tenant_id"),
    )


class PublisherProperty(Base, JSONValidatorMixin):
    """A property a publisher's adagents.json authorizes this agent for.

    Derived from :attr:`Publisher.adagents` and replaced wholesale on every successful
    fetch. One row per authorizing ``authorized_agents[]`` entry and property, carrying that
    entry's qualifiers: ``effective_from`` / ``effective_until`` decide whether the row is in
    effect (:meth:`in_effect`); ``placement_ids`` and ``countries`` are stored as data.

    ``property_id`` is optional in ``core/property.json``, so a property authorized without
    one is stored without one: it can be sold through an ``all`` or ``by_tag`` selection,
    never through ``by_id``.
    """

    __tablename__ = "publisher_properties"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(50), nullable=False)
    publisher_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    property_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    property_type: Mapped[str] = mapped_column(String(50), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    identifiers: Mapped[list[dict]] = mapped_column(JSONType, nullable=False)
    tags: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    placement_ids: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    countries: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)

    publisher: Mapped[Publisher] = relationship(back_populates="properties")

    def in_effect(self, now: datetime) -> bool:
        """Whether the authorizing entry's ``effective_from`` / ``effective_until`` window holds *now*."""
        return (self.effective_from is None or self.effective_from <= now) and (
            self.effective_until is None or now < self.effective_until
        )

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "publisher_domain"], ["publishers.tenant_id", "publishers.domain"], ondelete="CASCADE"
        ),
        Index("idx_publisher_properties_publisher", "tenant_id", "publisher_domain"),
    )


class PublisherFormatOption(Base, JSONValidatorMixin):
    """One entry of a publisher's adagents.json ``formats[]`` catalog.

    adagents.json ``formats``: the "Publisher-authoritative format catalog"; "Products
    selling this publisher's inventory SHOULD reference these declarations by
    ``format_option_id``", and an entry "without scope applies to all properties in the
    file; with scope, only to the named subset" -- the union of
    ``applies_to_property_ids`` and ``applies_to_property_tags``. ``declaration`` is the
    ``core/product-format-declaration.json`` document the entry carries, without its scope.
    Replaced wholesale on every successful fetch.
    """

    __tablename__ = "publisher_format_options"

    tenant_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    publisher_domain: Mapped[str] = mapped_column(String(255), primary_key=True)
    format_option_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    declaration: Mapped[dict] = mapped_column(JSONType, nullable=False)
    applies_to_property_ids: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    applies_to_property_tags: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)

    publisher: Mapped[Publisher] = relationship(back_populates="format_options")

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "publisher_domain"], ["publishers.tenant_id", "publishers.domain"], ondelete="CASCADE"
        ),
    )


class _PublisherSelectionColumns:
    """The columns of one publisher-property selector, shared by the product and profile tables.

    A selection names its publisher by foreign key (``publishers``), so a publisher the
    tenant does not hold cannot be selected, and deleting a publisher removes the
    selections of it. What the selection SELLS is decided on read against the publisher's
    derived properties (``publisher_property_helpers.authorized_selectors``).
    """

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(50), nullable=False)
    publisher_domain: Mapped[str] = mapped_column(String(255), nullable=False)
    selection_type: Mapped[str] = mapped_column(String(10), nullable=False)
    property_ids: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)
    property_tags: Mapped[list[str] | None] = mapped_column(JSONType, nullable=True)

    @classmethod
    def from_selector(cls, tenant_id: str, selector: Mapping[str, Any]) -> Any:
        """A row for one ``core/publisher-property-selector.json`` document.

        A selector the admin JSON mode stored without ``selection_type`` takes the arm its
        fields name (``ensure_selection_type``).
        """
        from src.core.helpers.publisher_property_helpers import ensure_selection_type

        selector = (ensure_selection_type([dict(selector)]) or [dict(selector)])[0]
        return cls(  # type: ignore[call-arg]
            tenant_id=tenant_id,
            publisher_domain=canonical_publisher_domain(str(selector["publisher_domain"])),
            selection_type=selector["selection_type"],
            property_ids=list(selector["property_ids"]) if selector.get("property_ids") else None,
            property_tags=list(selector["property_tags"]) if selector.get("property_tags") else None,
        )

    @classmethod
    def from_selectors(cls, tenant_id: str, selectors: Iterable[Mapping[str, Any]]) -> list[Any]:
        """One row per selector of *selectors*, in order."""
        return [cls.from_selector(tenant_id, selector) for selector in selectors]

    def as_selector(self) -> dict[str, Any]:
        """This row as the ``core/publisher-property-selector.json`` document it stores."""
        selector: dict[str, Any] = {"publisher_domain": self.publisher_domain}
        if self.selection_type == "by_id":
            selector["property_ids"] = list(self.property_ids or ())
        elif self.selection_type == "by_tag":
            selector["property_tags"] = list(self.property_tags or ())
        selector["selection_type"] = self.selection_type
        return selector


def _selection_table_args(prefix: str, owner: ForeignKeyConstraint) -> tuple:
    return (
        owner,
        ForeignKeyConstraint(
            ["tenant_id", "publisher_domain"], ["publishers.tenant_id", "publishers.domain"], ondelete="CASCADE"
        ),
        CheckConstraint("selection_type IN ('all', 'by_id', 'by_tag')", name=f"ck_{prefix}_selection_type"),
    )


class ProductPublisherSelection(_PublisherSelectionColumns, Base, JSONValidatorMixin):
    """One publisher a product sells, as a selector over that publisher's properties."""

    __tablename__ = "product_publisher_selections"

    product_id: Mapped[str] = mapped_column(String(100), nullable=False)

    __table_args__ = (
        *_selection_table_args(
            "product_publisher_selections",
            ForeignKeyConstraint(
                ["tenant_id", "product_id"], ["products.tenant_id", "products.product_id"], ondelete="CASCADE"
            ),
        ),
        Index("idx_product_publisher_selections_product", "tenant_id", "product_id"),
    )


class InventoryProfilePublisherSelection(_PublisherSelectionColumns, Base, JSONValidatorMixin):
    """One publisher an inventory profile sells, as a selector over that publisher's properties."""

    __tablename__ = "inventory_profile_publisher_selections"

    inventory_profile_id: Mapped[int] = mapped_column(Integer, nullable=False)

    __table_args__ = (
        *_selection_table_args(
            "inventory_profile_publisher_selections",
            ForeignKeyConstraint(["inventory_profile_id"], ["inventory_profiles.id"], ondelete="CASCADE"),
        ),
        Index("idx_inventory_profile_publisher_selections_profile", "inventory_profile_id"),
    )


class PushNotificationConfig(Base, JSONValidatorMixin):
    """Push notification configuration for async operation callbacks.

    Stores buyer-provided webhook URLs where the server should POST
    notifications when task status changes (e.g., submitted → completed).
    Supports multiple authentication methods (bearer, basic, none).
    """

    __tablename__ = "push_notification_configs"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(50), nullable=False)
    principal_id: Mapped[str] = mapped_column(String(50), nullable=False)
    session_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    authentication_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    authentication_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    validation_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    webhook_secret: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # The two values core/push-notification-config.json says the seller MUST echo
    # VERBATIM into every webhook payload built against this registration. Stored
    # because the sender that echoes them runs long after the request that carried
    # them, and the spec forbids recovering operation_id from the URL.
    operation_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    token: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    auth_blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Relationships
    tenant = relationship("Tenant", backref="push_notification_configs", overlaps="principal")
    principal = relationship(
        "Principal",
        back_populates="push_notification_configs",
        overlaps="push_notification_configs,tenant",
        foreign_keys=[tenant_id, principal_id],
    )

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"], ["principals.tenant_id", "principals.principal_id"], ondelete="CASCADE"
        ),
        Index("idx_push_notification_configs_tenant", "tenant_id"),
        Index("idx_push_notification_configs_principal", "tenant_id", "principal_id"),
    )

    def __repr__(self):
        return (
            f"<PushNotificationConfig("
            f"id='{self.id}', "
            f"tenant_id='{self.tenant_id}', "
            f"principal_id='{self.principal_id}', "
            f"session_id='{self.session_id}', "
            f"url='{self.url}', "
            f"authentication_type='{self.authentication_type}', "
            f"authentication_token='***', "
            f"validation_token='***', "
            f"webhook_secret='***', "
            f"is_active={self.is_active}, "
            f"created_at={self.created_at}, "
            f"updated_at={self.updated_at}"
            f")>"
        )


class DeliverySimulationConfig(Base):
    """Server-side delivery seeding for the Mock adapter (#1418).

    Holds a per-(tenant, media_buy) snapshot of the exact wire payload the Mock
    adapter should return from ``get_media_buy_delivery`` — an
    ``AdapterGetMediaBuyDeliveryResponse`` dumped with ``mode="json"``. The live
    server's Mock adapter reads this row FIRST; when absent its existing
    in-memory / fallback behavior is unchanged.

    There is intentionally no FK to ``media_buys``: a row may be seeded before
    the buy exists or for synthetic ids used by the e2e harness.
    """

    __tablename__ = "delivery_simulation_configs"

    tenant_id: Mapped[str] = mapped_column(String(50), primary_key=True)
    media_buy_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    response_payload: Mapped[dict] = mapped_column(JSONType, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    # Relationship (lets factories pass a tenant object; no backref needed).
    tenant = relationship("Tenant")

    # No standalone tenant_id index: the composite PK (tenant_id, media_buy_id)
    # already serves tenant_id-prefix scans (823974a5553e dropped the redundant
    # idx_delivery_sim_tenant).
    __table_args__ = (ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="CASCADE"),)

    def __repr__(self):
        return (
            f"<DeliverySimulationConfig("
            f"tenant_id='{self.tenant_id}', "
            f"media_buy_id='{self.media_buy_id}', "
            f"created_at={self.created_at}, "
            f"updated_at={self.updated_at}"
            f")>"
        )


class WebhookDeliveryRecord(Base):
    """Tracks webhook delivery attempts with retry history.

    Records all webhook POST requests for audit and debugging purposes.
    Enables tracking of delivery success rates, retry patterns, and failures.
    """

    __tablename__ = "webhook_deliveries"

    delivery_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(
        String(50), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    webhook_url: Mapped[str] = mapped_column(String(500), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONType, nullable=False)
    event_type: Mapped[str] = mapped_column(String(100), nullable=False)
    object_id: Mapped[str | None] = mapped_column(String(100), nullable=True)

    # Delivery tracking
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Error tracking
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    response_code: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())

    # Relationships
    tenant = relationship("Tenant")

    __table_args__ = (
        Index("idx_webhook_deliveries_tenant", "tenant_id"),
        Index("idx_webhook_deliveries_status", "status"),
        Index("idx_webhook_deliveries_event_type", "event_type"),
        Index("idx_webhook_deliveries_object_id", "object_id"),
        Index("idx_webhook_deliveries_created", "created_at"),
    )


class WebhookDeliveryLog(Base):
    """Tracks delivery report webhook sends for AdCP compliance.

    Records each delivery_report webhook notification with sequence tracking,
    retry history, and performance metrics. Used to demonstrate compliance
    with buyer webhook notification requirements.
    """

    __tablename__ = "webhook_delivery_log"

    id: Mapped[str] = mapped_column(String, primary_key=True, default=lambda: str(uuid4()))
    tenant_id: Mapped[str] = mapped_column(String, nullable=False)
    principal_id: Mapped[str] = mapped_column(String, nullable=False)
    media_buy_id: Mapped[str] = mapped_column(
        String, ForeignKey("media_buys.media_buy_id", ondelete="CASCADE"), nullable=False
    )
    webhook_url: Mapped[str] = mapped_column(String, nullable=False)
    task_type: Mapped[str] = mapped_column(String, nullable=False)  # "media_buy_delivery"

    # AdCP webhook metadata
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    notification_type: Mapped[str | None] = mapped_column(
        String, nullable=True
    )  # "scheduled", "final", "delayed", "adjusted"

    # Retry tracking
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    status: Mapped[str] = mapped_column(String, nullable=False)  # "success", "failed", "retrying"
    http_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Performance metrics
    payload_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    response_time_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Timestamps
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Relationships
    tenant = relationship("Tenant")
    principal = relationship("Principal", overlaps="tenant")
    media_buy = relationship("MediaBuy")

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"], ["principals.tenant_id", "principals.principal_id"], ondelete="CASCADE"
        ),
        Index("idx_webhook_log_media_buy", "media_buy_id"),
        Index("idx_webhook_log_tenant", "tenant_id"),
        Index("idx_webhook_log_status", "status"),
        Index("idx_webhook_log_created_at", "created_at"),
    )


class SigningKey(Base):
    """An RFC 9421 signing key this tenant owns (#1291 A2, salesagent-z6nr.8).

    Each tenant is a distinct seller identity with its own brand domain, so key
    material is per-tenant. One row binds a unique ``kid`` to BOTH halves of the
    key — the public JWK we publish and the encrypted private half — so the key we
    sign with and the key we publish cannot silently disagree.

    ``private_key_pem_encrypted`` is where the private half lives, and the only
    place it ever lives: the PKCS#8 ``BEGIN ENCRYPTED PRIVATE KEY`` PEM exactly as
    ``adcp.signing.generate_signing_keypair(passphrase=...)`` returned it,
    encrypted under the deployment KEK (``SigningSettings.key_passphrase_env``).
    No envelope format and no encryption code of ours sits between the two — the
    ciphertext IS the PEM. The column is NOT NULL: a row that exists has material,
    so a published key with no signable private half is unrepresentable rather
    than merely unusual. Provisioning refuses outright when no KEK is configured,
    so the column can never hold plaintext.

    ``not_before`` / ``not_after`` are OURS, not the spec's — the published
    ``agent-signing-key`` schema carries only ``revoked_at`` plus JWK members.
    The window governs which key we SIGN with; PUBLICATION is governed by
    ``revoked_at`` plus that schema's grace period. A publisher filtering the
    JWKS by ``not_after`` would un-publish a key while signatures made under it
    are still inside their verification window — the exact gap rotation overlap
    exists to prevent.

    ``not_after IS NULL`` means open-ended (+infinity). The current key is always
    open-ended, so that is the common case, not an edge case.

    N rows per ``(tenant, purpose)`` distinguished by ``kid`` serve BOTH rotation
    overlap and the webhook blast-radius isolation security.mdx describes
    ("isolation comes from the kid"). One mechanism, not two.
    """

    __tablename__ = "signing_keys"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(50), nullable=False)
    kid: Mapped[str] = mapped_column(String(255), nullable=False)
    alg: Mapped[str] = mapped_column(String(50), nullable=False)
    purpose: Mapped[str] = mapped_column(String(50), nullable=False, default=REQUEST_SIGNING)
    public_jwk: Mapped[dict] = mapped_column(JSONType, nullable=False)
    private_key_pem_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    not_before: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    not_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )

    # Relationships
    # passive_deletes=True defers to the database's ON DELETE CASCADE below.
    # Without it, deleting a Tenant through the ORM makes SQLAlchemy load the
    # children and NULL their tenant_id instead — which the NOT NULL column
    # rejects, so an ORM tenant delete fails outright once the tenant owns a key.
    tenant = relationship("Tenant", backref=backref("signing_keys", passive_deletes=True))

    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], ondelete="CASCADE"),
        # security.mdx: "Unique within the JWKS. MUST NOT collide with any other
        # entry's kid regardless of adcp_use." One JWKS is published per tenant.
        UniqueConstraint("tenant_id", "kid", name="uq_signing_keys_tenant_kid"),
        # Both CHECK bodies are TAKEN WHOLE from src.core.signing.algorithms, never
        # composed here (#1521, salesagent-n78j0.3). Asking for the clause rather than
        # for the value-set is what removes the choice of column name, operator and
        # rendering from this call site — the freedom that let this constraint and the
        # one in migration e7a2c40b91d5 be assembled independently. Pinned by
        # tests/unit/test_signing_alg_parity.py.
        CheckConstraint(
            signing_alg_check_clause(),
            name="ck_signing_keys_alg",
        ),
        CheckConstraint(
            signing_purpose_check_clause(),
            name="ck_signing_keys_purpose",
        ),
        Index("idx_signing_keys_tenant_purpose_active", "tenant_id", "purpose", "not_after"),
    )

    def __repr__(self):
        return (
            f"<SigningKey("
            f"id='{self.id}', "
            f"tenant_id='{self.tenant_id}', "
            f"kid='{self.kid}', "
            f"alg='{self.alg}', "
            f"purpose='{self.purpose}', "
            f"not_before={self.not_before}, "
            f"not_after={self.not_after}, "
            f"revoked_at={self.revoked_at}"
            f")>"
        )


class ReplayNonce(Base):
    """One live claim on an RFC 9421 ``(keyid, nonce)`` pair (#1291 A4).

    A replay CACHE, not a permanent nonce ledger: every read filters ``expires_at > now()``,
    so a dead row is indistinguishable from an absent one and the table is safe to sweep at
    any time.

    Schema translated from the DDL the SDK ships at ``adcp/signing/pg/replay_store.sql``,
    table name included, so that file stays a valid reference for this table and a future
    swap to the SDK's ``PgReplayStore`` needs no migration.

    ``Text(collation="C")`` on both identifiers is security, not style: the SDK's SQL header
    records that under some locales ``"Key-A"`` and ``"key-a"`` compare equal, which would
    let an attacker collapse distinct kids or nonces into a single slot and replay against
    it. ``"C"`` is byte-for-byte comparison.

    **No ``tenant_id``, no FK — a decision, not an oversight.** The RFC 9421 signature base
    covers ``@authority`` as a MANDATORY component (AdCP;
    ``test-vectors/request-signing/negative/006-missing-covered-component.json`` is
    literally "Covered components missing @authority"), so a nonce captured against tenant
    A's virtual host cannot verify against tenant B's — cross-tenant replay dies at verifier
    step 10, before this table is ever consulted. The consequence is that the store is
    deployment-wide: it cannot use ``BaseUoW`` (which is ``(tenant_id)``-scoped) and its
    reaper is deployment-wide too.
    """

    __tablename__ = "adcp_replay"

    keyid: Mapped[str] = mapped_column(Text(collation="C"), primary_key=True)
    nonce: Mapped[str] = mapped_column(Text(collation="C"), primary_key=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        # Sweep support (the SDK's index, same name).
        Index("adcp_replay_expires_idx", "expires_at"),
        # at_capacity's predicate. A partial index on now() is impossible (not IMMUTABLE),
        # so the composite carries the whole predicate.
        Index("adcp_replay_keyid_expires_idx", "keyid", "expires_at"),
    )

    def __repr__(self):
        return f"<ReplayNonce(keyid='{self.keyid}', nonce='{self.nonce}', expires_at={self.expires_at})>"
