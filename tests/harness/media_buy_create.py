"""MediaBuyCreateEnv — integration test environment for _create_media_buy_impl.

Patches: adapter, slack notifier, context manager, Google's GAM SOAP client. A creative
agent is really dialled: ``PeerCreativeAgentMixin`` points the operator agent at a stand-in on
the worker's peer, which answers previews.
Real: get_db_session, MediaBuyRepository, all validation (all hit real DB).
``GamSellerMixin.sell_through_tenant_adapter`` (``tests/harness/gam.py``) turns the adapter
patch into production's ``get_adapter``, so the tenant's own adapter runs: the real Mock
adapter, or after ``sell_through_gam`` the real ``GoogleAdManager`` adapter over the stand-in
SOAP client.

Requires: integration_db fixture.

"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import MagicMock

from src.adapters.mock_ad_server import MockAdServer, MockConnectionConfig
from src.core.schemas import CreateMediaBuyRequest, Principal
from src.core.schemas._base import CreateMediaBuyResult
from tests.factories.mint import mint
from tests.harness._base import IntegrationEnv, json_safe
from tests.harness._realize import realize_e2e
from tests.harness.admin_client import AdminOperatorMixin
from tests.harness.gam import GAM_CLIENT_PATCH, GamSellerMixin
from tests.harness.peer_agent import PeerCreativeAgentMixin
from tests.harness.publisher_authorization import PublisherAdagentsMixin
from tests.harness.transport import DeliverResult, Transport

if TYPE_CHECKING:
    from src.core.adapter_types import AdServerConnection, Placement, Plan
    from src.core.resolved_identity import ResolvedIdentity
    from src.core.tools.media_buy_create import ApprovalResult
    from tests.harness.transport import TransportResult

# Sentinel for missing-key tests: pass idempotency_key=OMIT_IDEMPOTENCY_KEY to send a
# request with NO key (the schema rejects it as "Field required" — AdCP 3.0.1).
# Deliberately NOT tests.harness.transport.NO_IDENTITY_OVERRIDE — a different
# sentinel for a different field (idempotency_key, not identity); the "one
# sentinel" consolidation is scoped to the
# identity-argument omission disease, not every object()-as-sentinel use in
# tests/harness/.
OMIT_IDEMPOTENCY_KEY: Any = object()

# The sibling sentinel for ``account``, which create-media-buy-request.json also lists in
# /required. A scenario that means to send NO account cannot signal that by omitting the
# kwarg -- omission is what every scenario that simply does not care about accounts also
# looks like, and those get the seeded default. Same shape, same reason, as the key above.
OMIT_ACCOUNT: Any = object()


def _live_ad_server_on_the_live_stack(self: MediaBuyCreateEnv, adapter_type: str) -> None:
    """Realize ``run_ad_server`` on the live e2e stack: the row, and only the row.

    The live server runs with no patches, so the half of the in-process method that
    hands the adapter decision back to production has nothing to undo there — the
    decision was never taken away. The ``adapter_config`` row is written through the
    same factory, against the shared database the live server reads, so the tenant
    this env minted genuinely runs *adapter_type* on both sides.

    Declared rather than left to the in-process branch: without it the in-process
    ``self.mock[...]`` lookup would raise over e2e_rest (there is no mock registry),
    and claiming to have set something in a process that is not the server's is the
    silent lie :func:`realize_e2e` exists to prevent.
    """
    self._write_adapter_config(adapter_type)


def _live_booking_currency(env: MediaBuyCreateEnv, currency: str, *, supported: bool) -> str:
    """Choose from the network whose readback the seller stored during onboarding."""
    network = env._configured_network()
    available = (network.currency_code, *network.secondary_currencies)
    if supported:
        return currency if currency in available else next(iter(network.secondary_currencies), network.currency_code)
    assert currency not in available, f"the network supports {currency}, contrary to this scenario's precondition"
    return currency


def _live_seller_audit_alerts(env: MediaBuyCreateEnv) -> Callable[[], list[dict]]:
    from tests.e2e._webhook_capture import delivery_url_for, register_capture_key

    key, received = register_capture_key()
    env.configure_tenant_field("slack_audit_webhook_url", delivery_url_for(key))
    return lambda: list(received)


def _adapter_operation_receipts(self: MediaBuyCreateEnv, operation: str) -> list[dict[str, Any]]:
    """Read the seller's durable receipts at the configured adapter execution boundary."""
    from src.core.database.repositories.audit_log import AuditLogRepository

    session = self.get_session()
    session.expire_all()
    rows = [
        row
        for row in AuditLogRepository(session, self.tenant_id).find_by_operation(operation)
        if row.operation == f"adapter.{operation}"
    ]
    return [row.details or {} for row in sorted(rows, key=lambda r: r.log_id)]


def _inject_create_failure_on_the_live_stack(self: MediaBuyCreateEnv, error: Exception, **behavior: Any) -> None:
    """Realize ``fail_adapter_create`` on the live stack: the ``test_behavior`` row.

    The live server runs the real ``MockAdServer``, which reads injected faults from
    ``AdapterConfig.config_json["test_behavior"]``. *error* is the in-process carrier and has
    no meaning in another process; *behavior* names the same fault in the adapter's knobs.
    """
    from tests.factories.core import set_adapter_test_behavior

    set_adapter_test_behavior(self, self.tenant_id, fail_on_create=True, manual_approval_required=False, **behavior)


def _uploaded_assets(assignments: list[dict[str, Any]], line_items: dict[str, list[str]]) -> list[dict[str, Any]]:
    """Represent the submitted creative once with its per-package delivery terms."""
    assets: dict[str, dict[str, Any]] = {}
    for assignment in assignments:
        creative = assignment["creative"]
        package = assignment["package_id"]
        asset = assets.setdefault(
            creative["creative_id"],
            {
                "creative_id": creative["creative_id"],
                "creative": creative,
                "click_url": creative.get("clickthrough_url"),
                "package_assignments": [],
            },
        )
        for line_id in line_items[package]:
            asset["package_assignments"].append(
                {
                    "package_id": package,
                    "weight": assignment["weight"],
                    "platform_line_item_id": line_id,
                    "creative": creative,
                }
            )
    return list(assets.values())


def _restore_creative_ids(req: CreateMediaBuyRequest, flat: dict[str, Any]) -> None:
    """Re-inject creative_ids stripped by model_dump(exclude=True).

    PackageRequest.creative_ids is an internal field with exclude=True,
    so model_dump drops it. Transport wrappers (A2A, MCP, REST) need it
    in the flat dict so the re-parsed request preserves creative assignments.
    """
    if not req.packages:
        return
    flat_pkgs = flat.get("packages")
    if not flat_pkgs:
        return
    for i, pkg in enumerate(req.packages):
        cids = getattr(pkg, "creative_ids", None)
        if cids and i < len(flat_pkgs):
            flat_pkgs[i]["creative_ids"] = cids


class MediaBuyCreateEnv(
    GamSellerMixin, PublisherAdagentsMixin, AdminOperatorMixin, PeerCreativeAgentMixin, IntegrationEnv
):
    """Integration test environment for _create_media_buy_impl.

    Mocks external services (adapter, audit, slack, context manager).
    Everything else is real: DB, repositories, validation, schema processing —
    including the egress seam's ingest verdict on webhook URLs, which is why
    the env carries ``set_egress_hatches`` (the @egress ingest-twin scenarios
    pin the hatch posture the refusal is graded under), and the dial to a
    tenant-configured creative agent when a package's format_id names one, which
    is why it carries ``serve_peer_catalog``. A publisher's adagents.json is served and
    ingested through the operator's routes (``PublisherAdagentsMixin``), so a buy can be
    graded against what a publisher's file says.
    """

    EXTERNAL_PATCHES = {
        "adapter": "src.core.tools.media_buy_create.get_adapter",
        "slack": "src.core.tools.media_buy_create.get_slack_notifier",
        "context_mgr": "src.core.tools.media_buy_create.get_context_manager",
        "format_spec": "src.core.tools._creative_trafficking._get_format_spec_sync",
        **GAM_CLIENT_PATCH,
    }
    REST_ENDPOINT = "/api/v1/media-buys"

    def __init__(self, **kwargs: Any) -> None:
        # Unique, hyphen-safe tenant/principal IDs per instance: avoids
        # cross-test collisions under xdist, and keeps the derived
        # subdomain ("pub-<tenant_id>") a valid DNS label.
        suffix = uuid.uuid4().hex[:10]
        kwargs.setdefault("tenant_id", mint(f"mbcreate{suffix}"))
        kwargs.setdefault("principal_id", mint(f"agent{suffix}"))
        super().__init__(**kwargs)
        # The buy-level deadline the fake ad server reports on every order it creates.
        # None is what a real ad server that sets no deadline answers; see
        # ``report_creative_deadline``.
        self._reported_creative_deadline: datetime | None = None

    def setup_media_buy_data(self) -> tuple:
        """Create the full dependency chain needed for create_media_buy.

        Creates: tenant (with auto CurrencyLimit USD), principal,
        PropertyTag ("all_inventory"), Product with PricingOption, and one
        publisher whose stored adagents.json authorizes the tenant.

        Returns (tenant, principal, product, pricing_option).
        """

        # These fixtures book automatically unless the scenario requests seller review.
        tenant, principal = self.setup_default_data(human_review_required=False)
        # And the ACCOUNT, with this principal's access to it. Both
        # create-media-buy-request.json and update-media-buy-request.json list ``account``
        # in /required, and the boundary RESOLVES the reference now rather than accepting
        # and dropping it -- so a scenario using this chain and sending the default account
        # got PERMISSION_DENIED out of resolve_account before reaching what it grades.
        # Here and not in setup_default_data: seeding an account for EVERY tenant made
        # UC-011's account-listing scenarios wrong ("0 accounts visible" saw one).
        self.setup_default_account()
        product, pricing_option = self.setup_product_chain(tenant)
        return tenant, principal, product, pricing_option

    def setup_default_data(self, **tenant_kwargs: Any) -> tuple[Any, Any]:
        """The base seed, plus the rows the create_media_buy setup-checklist gate grades.

        Here rather than in ``setup_media_buy_data``, because that is not the path the callers
        share: BDD reaches this env through it, the integration suite calls
        ``setup_default_data`` and ``setup_product_chain`` directly. Here rather than in the
        base, because ``validate_setup_complete`` has one production caller -- seeding an
        authorizing publisher for every tenant would break UC-013's property counts the way
        seeding an account for every tenant broke UC-011's.

        Everything is CREATE-ONLY. ``call_impl`` re-enters this method (through
        ``setup_default_account``), so an assignment on every call silently reverts whatever a
        test set up: flipping ``auth_setup_mode`` to make a tenant incomplete was undone
        between the flip and the dispatch. The factories are no help either -- neither checks
        for an existing row, and ``tenant_auth_configs`` is UNIQUE on ``tenant_id``.
        """
        from sqlalchemy import select

        from src.core.database.models import Publisher, Tenant, TenantAuthConfig
        from tests.factories import TenantAuthConfigFactory
        from tests.factories.publisher import authorize_publishers

        creating = self._session.scalars(select(Tenant).filter_by(tenant_id=self._tenant_id)).first() is None
        tenant, principal = super().setup_default_data(**tenant_kwargs)

        if self._session.scalars(select(Publisher).filter_by(tenant_id=tenant.tenant_id)).first() is None:
            authorize_publishers(tenant, "setup-publisher.psatest.com")
        if self._session.scalars(select(TenantAuthConfig).filter_by(tenant_id=tenant.tenant_id)).first() is None:
            TenantAuthConfigFactory(tenant=tenant, oidc_enabled=True)
        if creating:
            # The column's server_default is "true", which leaves sso_configuration incomplete.
            tenant.auth_setup_mode = False

        self._commit_factory_data()
        return tenant, principal

    def setup_product_chain(
        self,
        tenant: Any,
        *,
        product_id: str = "prod_1",
        currency: str = "USD",
        connection_id: str | None = None,
        with_pricing: bool = True,
        format_ids: list[dict[str, str]] | None = None,
        delivery_type: str = "non_guaranteed",
        pricing_options: Sequence[Mapping[str, Any]] = ({},),
    ) -> tuple:
        """Seed a real PropertyTag ("all_inventory") + Product + PricingOption row set.

        The "all_inventory" tag is created once per env (idempotent across repeated
        calls). *pricing_options* holds one mapping of ``PricingOptionFactory`` fields per
        option, over a fixed CPM option in *currency*; the default is that one option.
        Returns ``(product, pricing_option)``, the product's first option; ``pricing_option``
        is ``None`` when ``with_pricing=False``.
        """
        from tests.factories.core import PropertyTagFactory
        from tests.factories.product import bind_booking_products, priced_product

        if not getattr(self, "_seeded_all_inventory_tag", False):
            PropertyTagFactory(tenant=tenant, tag_id="all_inventory", name="All Inventory")
            self._seeded_all_inventory_tag = True

        if format_ids is None:
            # An id the PINNED CAPTURE actually serves. A creative referenced from a package
            # must satisfy two conditions at once -- its claimed id resolves against the
            # capture, AND its claimed identity equals this arm, which ``_legacy_lane``
            # compares whole -- and with the arm pinned to the synthetic ``display_300x250``
            # those were unsatisfiable together: the only id equal to the arm was the one the
            # agent does not serve. Measured against
            # tests/fixtures/creative_formats/reference_formats.json:
            # ``display_300x250`` is ABSENT, ``display_300x250_image`` is PRESENT. This is
            # also already ProductFactory's own default, for the reason written at
            # tests/factories/product.py.
            format_ids = [{"agent_url": "https://creative.adcontextprotocol.org", "id": "display_300x250_image"}]

        product, options = priced_product(
            tenant,
            product_id=product_id,
            delivery_type=delivery_type,
            format_ids=format_ids,
            pricing_options=[
                {"pricing_model": "cpm", "currency": currency, "is_fixed": True, **terms}
                for terms in (pricing_options if with_pricing else ())
            ],
        )
        bind_booking_products(self.get_session(), tenant.tenant_id, products=[product], connection_id=connection_id)
        self._commit_factory_data()
        return product, options[0] if options else None

    def _persist_product_format_ids(self, product_id: str, format_ids: list[dict[str, str]]) -> None:
        """Change the real catalog row every transport reads, the live server included."""
        from src.core.database.models import Product

        product = self._session.get(Product, (self._tenant_id, product_id))
        assert product is not None, f"Product {product_id} was not seeded"
        product.format_ids = format_ids
        self._commit_factory_data()

    @realize_e2e(_persist_product_format_ids)
    def set_product_format_ids(self, product_id: str, format_ids: list[dict[str, str]]) -> None:
        """Declare *format_ids* as the product's legacy formats, in-process and on the live server alike."""
        self._persist_product_format_ids(product_id, format_ids)

    def _build_mock_context_manager(self, tool_name: str) -> MagicMock:
        """Mock context manager that delegates create_context / create_workflow_step /
        link_workflow_to_object to the REAL one.

        Persisting real Context / WorkflowStep / ObjectWorkflowMapping rows lets both
        the manual-approval path and the auto-approve path satisfy the FK constraints
        that _send_push_notifications relies on to deliver webhooks.
        """
        from src.core.context_manager import get_context_manager

        real = get_context_manager()
        mgr = MagicMock()

        def _create_context(*_args: Any, **kwargs: Any):
            return real.create_context(
                tenant_id=kwargs.get("tenant_id", self._tenant_id),
                principal_id=kwargs.get("principal_id", self._principal_id),
            )

        def _get_or_create_context(*_args: Any, **kwargs: Any):
            # The update path (media_buy_update.py:263) resolves its context via
            # get_or_create_context, not create_context. Delegate to the real one so
            # persistent_ctx.context_id is a real value the workflow_step INSERT can
            # persist (a MagicMock context_id fails psycopg2 with "can't adapt").
            return real.get_or_create_context(
                tenant_id=kwargs.get("tenant_id", self._tenant_id),
                principal_id=kwargs.get("principal_id", self._principal_id),
                context_id=kwargs.get("context_id"),
                is_async=kwargs.get("is_async", True),
            )

        def _create_workflow_step(*_args: Any, **kwargs: Any):
            kwargs.setdefault("step_type", "media_buy_creation")
            kwargs.setdefault("owner", "system")
            kwargs.setdefault("tool_name", tool_name)
            return real.create_workflow_step(**kwargs)

        def _link_workflow_to_object(*_args: Any, **kwargs: Any):
            return real.link_workflow_to_object(**kwargs)

        mgr.create_context.side_effect = _create_context
        mgr.get_context.return_value = None
        mgr.get_or_create_context.side_effect = _get_or_create_context
        mgr.create_workflow_step.side_effect = _create_workflow_step
        mgr.link_workflow_to_object.side_effect = _link_workflow_to_object
        mgr.update_workflow_step.return_value = None
        mgr.add_message.return_value = None
        return mgr

    def seed_success(
        self,
        idempotency_key: str,
        *,
        payload_hash: str,
        media_buy_id: str = "mb_seeded",
    ) -> None:
        """Persist a cached create_media_buy SUCCESS for this env's principal.

        Writes a real ``IdempotencyAttempt`` row via a real ``MediaBuyUoW`` so the
        production replay lookup (``find_by_key``) serves it VERBATIM on the next
        call carrying the same ``idempotency_key``. ``payload_hash`` must be the
        canonical hash of the request the test will retry (compute it with
        ``canonical_request_hash``) for a replay; pass a non-matching hash to
        exercise the ``IDEMPOTENCY_CONFLICT`` path. The stored envelope is the
        structured ``{status, response}`` shape production caches — errors are
        never cached.
        """
        from tests.helpers import make_active_cached_success, seed_cached_success

        self._commit_factory_data()
        seed_cached_success(
            self._tenant_id,
            self._principal_id,
            idempotency_key,
            response_model=make_active_cached_success(media_buy_id),
            payload_hash=payload_hash,
        )

    def media_buys_awaiting_approval(self) -> list[Any]:
        """The media buys of this env's tenant whose status is ``pending_approval``.

        Read on the env's own session, so no unit of work commits and closes beside it.
        """
        from src.core.database.models import PersistedMediaBuyStatus
        from src.core.database.repositories.media_buy import MediaBuyRepository

        return MediaBuyRepository(self.get_session(), self._tenant_id).list_by_statuses(
            [PersistedMediaBuyStatus.PENDING_APPROVAL]
        )

    def submit_reviewed_flight(self, transport: Transport, request: dict[str, Any], days_ago: int) -> TransportResult:
        """Create the original pending review at its submission instant, before GAM is contacted."""
        from datetime import UTC
        from unittest.mock import patch

        from freezegun.api import FakeDatetime

        if not days_ago:
            return self.call_via(transport, **request)
        age = timedelta(days=days_ago)
        historical = dict(request)
        for field in ("start_time", "end_time"):
            historical[field] = mint(datetime.fromisoformat(request[field]) - age).isoformat()
        # The external server cannot travel four days back. Arrange the historical
        # review on the same database through the actual in-process protocol. The
        # buyer polls that buy on its scenario transport before the real approval.
        protocol = Transport(transport.value.removeprefix("e2e_"))
        # Only the seller validates the request against the historical instant.
        # FakeDatetime also recognizes the real datetime the buyer's DTO carries.
        with (
            patch("src.core.tools.media_buy_create.datetime", FakeDatetime),
            patch.object(FakeDatetime, "now", return_value=datetime.now(UTC) - age),
        ):
            return self.call_via(protocol, **historical)

    def approve_pending_media_buy(self) -> ApprovalResult:
        """Approve the one pending buy through the normal seller service at the current time."""
        from tests.helpers.media_buy_approval import run_approval

        pending = self.media_buys_awaiting_approval()
        if len(pending) != 1:
            raise RuntimeError(f"expected exactly one media buy awaiting approval; found {len(pending)}")
        return run_approval(pending[0].media_buy_id, self._tenant_id)

    def _configure_mocks(self) -> None:
        """Set up happy-path defaults for external mocks."""
        simulator = MockAdServer(
            config={},
            principal=Principal(principal_id=self._principal_id, name=self._principal_id, platform_mappings={}),
            tenant_id=self._tenant_id,
            order_name_template=None,
            tenant_ai_config=None,
        )

        def execute(plan: Plan) -> Placement:
            placement = simulator.execute(plan)
            if self._reported_creative_deadline is not None:
                return placement.model_copy(update={"creative_deadline": self._reported_creative_deadline})
            return placement

        adapter = MagicMock(wraps=simulator)
        adapter.capabilities = simulator.capabilities
        adapter._original_create_side_effect = execute
        adapter.execute.side_effect = execute

        def bind(identity: ResolvedIdentity, connection: AdServerConnection):
            from src.core.helpers.adapter_helpers import get_adapter

            if hasattr(simulator, "connection_id") and simulator.connection_id != connection.connection_id:
                return get_adapter(identity, connection)
            if isinstance(connection.config, MockConnectionConfig):
                # Approval must hash the same configured plan the buyer's server reviewed.
                adapter.plan.side_effect = get_adapter(identity, connection).plan
            simulator.connection_id = connection.connection_id
            simulator.advertiser_id = (
                identity.account.account_id
                if identity.in_sandbox and identity.account
                else identity.principal.get_adapter_id(connection.adapter_key)
            )
            return adapter

        self.mock["adapter"].return_value = adapter
        self.mock["adapter"].side_effect = bind

        # The audit logger is NOT patched: it is our own code, and the audit trail it writes
        # (the audit_logs table) is what the audit scenarios grade on every transport --
        # the live e2e_rest server writes the same rows.

        # Slack notifier: no-op
        mock_slack = MagicMock()
        mock_slack.notify_media_buy_event.return_value = None
        self.mock["slack"].return_value = mock_slack

        # Context manager: mock returning objects with .context_id / .step_id.
        # The replay and adapter-rejection paths return before a WorkflowStep is
        # linked to a media buy, so no real ObjectWorkflowMapping FK row is needed.
        self.mock["context_mgr"].return_value = self._build_mock_context_manager(tool_name="create_media_buy")

        self._configure_gam_client()

        # Setup checklist: pass by default

        # Format spec: mock _get_format_spec_sync to avoid asyncio.run() inside a running
        # event loop. Resolution itself is NOT faked -- it reads the same pinned capture the
        # live server reads under ADCP_TESTING, so in-process and e2e agree about which
        # format ids exist. Tests for format mismatch (ext-p) override via
        # mock["format_spec"].side_effect.
        #
        # THERE IS NO PER-ID STUB DICT, and that is the point. A one-entry dict consulted
        # BEFORE the capture used to sit here, keyed ``display_300x250`` -- a synthetic id
        # the agent does not serve, made resolvable in process and only in process. It was
        # the single counterexample to the two sentences this comment used to end with
        # ("in-process and e2e format resolution agree by construction. Synthetic ids stay
        # unresolvable (None), matching the server"), and it is why three transports
        # answered one way and e2e_rest the other. Re-adding a stub re-creates that
        # blindness; a scenario needing a format the capture lacks wants its own finding
        # filed, not a stand-in.
        def _format_spec_side_effect(agent_url: str, format_id: str, *, provenance: Any = None) -> Any:
            from tests.factories.format import reference_format

            # None when unresolvable, exactly as the live server answers for an id it does not serve.
            return reference_format(format_id)

        self.mock["format_spec"].side_effect = _format_spec_side_effect

    def _ensure_required_request_fields(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """Default the two fields create-media-buy-request.json lists in /required.

        ``idempotency_key`` gets a fresh spec-shaped key per call — unique because a reused
        key would replay the original response (or raise IDEMPOTENCY_CONFLICT) instead of
        creating a new buy. Pass ``OMIT_IDEMPOTENCY_KEY`` to send none.

        ``account`` gets the tenant's SEEDED account, not a literal: the create wrappers
        resolve the reference at the transport boundary, so a fabricated id would come back
        as ACCOUNT_NOT_FOUND and every scenario that is not about accounts would fail on
        account resolution instead of reaching what it grades. A scenario that IS about
        accounts sets its own ``account``, and one that means to send none passes
        ``OMIT_ACCOUNT``. Was a free ``_ensure_idempotency_key`` function; it needs ``self``
        now because seeding the account needs the env's session.
        """
        if kwargs.get("idempotency_key") is OMIT_IDEMPOTENCY_KEY:
            kwargs.pop("idempotency_key")
        else:
            kwargs.setdefault("idempotency_key", mint(f"test-key-{uuid.uuid4().hex}"))

        if kwargs.get("account") is OMIT_ACCOUNT:
            kwargs.pop("account")
        elif kwargs.get("account") is None:
            kwargs["account"] = {"account_id": self._default_account_id()}
        else:
            # An account was NAMED -- by a step, or by create_test_media_buy_request_dict,
            # which writes the literal DEFAULT_TEST_ACCOUNT_ID. Present is not the same as
            # resolvable: the transport boundary looks the reference up, so the row still
            # has to exist or the dispatch answers ACCOUNT_NOT_FOUND instead of whatever the
            # test is about. Seeding only the suite's own default is what keeps a test that
            # names a MISSING account still missing it.
            self._seed_named_account_ref(kwargs["account"])
        return kwargs

    @realize_e2e(_live_booking_currency)
    def booking_currency(self, currency: str, *, supported: bool) -> str:
        """Configure the stand-in GAM network and its seller-side currency settings."""
        secondary = [currency] if supported else []
        self._configure_gam_client(primary_currency="USD", secondary_currencies=secondary)
        tenant, _ = self.setup_default_data()
        tenant.adapter_config.gam_network_currency = "USD"
        tenant.adapter_config.gam_secondary_currencies = secondary
        self._commit_factory_data()
        return currency

    @realize_e2e(_live_seller_audit_alerts)
    def observe_seller_audit_alerts(self) -> Callable[[], list[dict]]:
        """Return the Slack payloads delivered to a receiver reserved for this tenant."""
        from tests.helpers.tls_material import start_tls_origin

        receiver = start_tls_origin(self._guard, "seller audit alert receiver")
        self.configure_tenant_field("slack_audit_webhook_url", receiver.base_url)
        return lambda: [request.json() for request in receiver.requests]

    def uploaded_adapter_assets(self) -> list[dict[str, Any]]:
        """The assignments actually passed to each connection's creative executor."""
        return [
            asset
            for details in _adapter_operation_receipts(self, "execute_creatives")
            for asset in _uploaded_assets(details["assignments"], details["line_items"])
        ]

    def creative_manager_assets(self) -> list[dict[str, Any]]:
        """Approval and immediate booking use the same creative executor."""
        return self.uploaded_adapter_assets()

    def adapter_mocks(self) -> list[MagicMock]:
        """Every ad-server adapter this env patches, one entry per production ``get_adapter``.

        The one list a Given configuring the adapter and a Then reading what it received
        both walk, so a module that gains its own patched ``get_adapter`` is added here once
        and both sides see it. This env patches the create module's; a subclass that patches
        another module's overrides this and appends its own.
        """
        return [self.mock["adapter"].return_value]

    def report_creative_deadline(self, deadline: datetime) -> None:
        """Make the ad server report *deadline* as the creative_deadline of every order it creates.

        ``AdapterCreateResult.creative_deadline`` is the buy-level deadline an adapter hands
        back from ``create_media_buy``, and the create tool persists it on the
        ``media_buys.creative_deadline`` column on both approval paths. The ad server is a
        system this repo does not own, so its answer is the one thing a scenario may fake.

        WHO READS IT: the adapter mock in THIS process. That is every create on the
        in-process transports, and on every transport the manual-approval execution the
        operator step runs (``run_approval`` calls ``execute_approved_media_buy`` here,
        with the env's adapter patch in force). A create that reaches the ad server inside
        the e2e_rest container is served by ``MockAdServer``, which reports no deadline, so
        a scenario reading this value off an AUTO-approved create on e2e_rest would need a
        live-stack realization this method does not have.
        """
        self._reported_creative_deadline = deadline

    def adapter_create_calls(self) -> int:
        """Count calls that reached the configured booking executor, including refusals."""
        return len(_adapter_operation_receipts(self, "execute"))

    @realize_e2e(_inject_create_failure_on_the_live_stack)
    def fail_adapter_create(self, error: Exception, **behavior: Any) -> None:
        """Make the ad server refuse ``create_media_buy`` with *error*.

        *behavior* is the same fault spelled in ``MockAdServer``'s ``test_behavior`` knobs,
        which is how the live stack's real adapter is told to raise it.
        """
        self.mock["adapter"].return_value.execute.side_effect = error

    @realize_e2e(_live_ad_server_on_the_live_stack)
    def run_ad_server(self, adapter_type: str) -> None:
        """Give the tenant a REAL ad-server configuration of *adapter_type*.

        Two halves, and the second is the reason this is not just a factory call.

        1. The ``adapter_config`` row, so ``resolve_tenant_adapter_type`` answers
           *adapter_type* instead of the ``tenant.ad_server`` default. For
           ``google_ad_manager`` a network code goes with it: without one,
           selection refuses at its own ``network_code is required`` check and the
           scenario would grade a half-configured tenant rather than a reachable
           ad server. No credential is seeded, and that is the point — the one
           thing a deployment with no GAM credential can honestly do with a live
           GAM selection is refuse it:
           ``GoogleAdManager.__init__`` raises
           ``AdCPConfigurationError(field="authentication")``
           (google_ad_manager.py:176) before it builds a client manager, so the
           refusal reaches the wire as CONFIGURATION_ERROR and costs no network
           call at all.

        2. The fake adapter STOPS answering. ``EXTERNAL_PATCHES`` replaces
           ``media_buy_create.get_adapter`` wholesale, so by default no scenario in
           this env can see which adapter production would have chosen — the
           decision is the thing being faked. Pointing the patched name's
           ``side_effect`` at the real :func:`get_adapter` hands the decision back
           to production while leaving the patch in place for the rest of the env.
           A scenario that says the tenant runs google_ad_manager and is then
           served by a MagicMock is not running that ad server, so the two halves
           have to move together.

        The e2e branch does only half 1: the live server patches nothing, so the
        decision is already production's there.
        """
        from src.core.helpers.adapter_helpers import get_adapter

        self._write_adapter_config(adapter_type)
        self.mock["adapter"].side_effect = get_adapter

    def get_currency_limit(self, currency: str) -> Any:
        """The tenant's ``CurrencyLimit`` row for ``currency``. Raises when there is none.

        The row the create path reads for the tenant's minimum package budget and daily
        cap, so a Given that changes either edits this row rather than adding one.
        """
        from sqlalchemy import select

        from src.core.database.models import CurrencyLimit

        stmt = select(CurrencyLimit).filter_by(tenant_id=self._tenant_id, currency_code=currency)
        return self.get_session().scalars(stmt).one()

    def _write_adapter_config(self, adapter_type: str) -> None:
        """The ``adapter_config`` row naming *adapter_type*, committed."""
        from tests.factories import AdapterConfigFactory

        tenant, _principal = self.setup_default_data()
        AdapterConfigFactory(
            tenant=tenant,
            adapter_type=adapter_type,
            # Only read on the GAM branch; harmless on the others, and spelling it
            # unconditionally keeps one call site rather than a per-adapter kwargs dict.
            gam_network_code="123456789",
        )
        self._commit_factory_data()

    def _default_account_id(self) -> str:
        """The seeded account's id, or a literal when there is no DB bound.

        A contract test building a body outside ``with env:`` has nothing to seed against
        and nothing that will resolve the reference, so a literal gives the body its
        required SHAPE, which is all such a caller is asking for.
        """
        if self._session is None:
            return "acct_unbound"
        return self.setup_default_account().account_id

    def call_impl(self, **kwargs: Any) -> CreateMediaBuyResult:
        """Dispatch create_media_buy at the shared boundary, with a real DB.

        IMPL means "the production path minus the wire", and for this tool that path starts
        at ``invoke_tool``: nothing calls ``_create_media_buy_impl`` in process, so its only
        real callers are transports and they all enter here. Account resolution and the
        idempotency probe therefore run, exactly as they do for a buyer.

        Contrast ``CreativeSyncEnv.call_impl``, which stays a direct implementation call
        because production genuinely has an in-process caller there -- this tool's own inline
        creative upload.
        """
        from src.core.resolved_identity import TransportProtocol
        from src.core.tools._boundary import invoke_tool

        self._commit_factory_data()
        credential = kwargs.pop("credential", self.credential())

        # Build request from kwargs if not provided directly
        req = kwargs.pop("req", None)
        if req is None:
            req = CreateMediaBuyRequest(**self._ensure_required_request_fields(kwargs))
        else:
            self._seed_named_account(req)

        return asyncio.run(invoke_tool("create_media_buy", req, credential, TransportProtocol.MCP))

    def _flatten_request(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """Convert a ``req=`` kwarg into the flat parameter dict the wrappers take.

        MCP/A2A wrappers accept individual create_media_buy parameters, not a
        request model. Drops fields the wrappers don't declare and re-injects
        ``creative_ids`` (stripped by ``exclude=True`` on model_dump).
        """
        req = kwargs.pop("req", None)
        if req is not None:
            self._seed_named_account(req)
        if req is None:
            # NOT json_safe'd: the MCP/A2A wrappers take TYPED parameters, so a raw bag
            # goes to them as-is. Only the REST body needs JSON, and build_rest_body
            # normalizes there.
            return self._ensure_required_request_fields(kwargs)
        flat = req.model_dump(mode="json", exclude_none=True)
        # Keep ``account``: the create_media_buy wrappers declare it and resolve it
        # at the transport boundary (998ad1be2). Stripping it here regresses
        # account-not-found scenarios to a successful create.
        _restore_creative_ids(req, flat)
        flat.update(kwargs)
        return flat

    def deliver_a2a(self, **kwargs: Any) -> DeliverResult:
        """Dispatch create_media_buy through the real A2A ``on_message_send`` pipeline.

        Delegates to the base ``_run_a2a_handler`` (drives ``on_message_send`` →
        skill routing → ``serve`` → ``to_wire`` → Task/Artifact DataPart, strips
        the A2A-envelope protocol fields, unwraps A2AError), reconstructing the
        ``CreateMediaBuyResult`` via ``parse_rest_response`` — the
        success|error union needs the ``media_buy_id`` discriminator plus the
        top-level ``status``, which a plain Pydantic class can't recover.
        """
        return self._run_a2a_handler(
            "create_media_buy", lambda **data: self.parse_rest_response(data), **self._flatten_request(kwargs)
        )

    def deliver_mcp(self, **kwargs: Any) -> DeliverResult:
        """Dispatch create_media_buy through the real FastMCP ``Client`` pipeline.

        Delegates to the base ``_run_mcp_client`` (in-memory FastMCP transport →
        middleware → TypeAdapter → MCP wrapper → ``_impl``, with the real
        token→DB→identity auth chain and its patch-called guard), reconstructing
        the ``CreateMediaBuyResult`` from the flattened ``structured_content`` via
        ``parse_rest_response`` for the success|error union discrimination.
        """
        return self._run_mcp_client(
            "create_media_buy", lambda **data: self.parse_rest_response(data), **self._flatten_request(kwargs)
        )

    def build_rest_body(self, **kwargs: Any) -> dict[str, Any]:
        """Build REST request body from kwargs."""
        req = kwargs.pop("req", None)
        if req is not None:
            self._seed_named_account(req)
            body = req.model_dump(mode="json", exclude_none=True)
            # Preserve creative_ids — exclude=True strips them from model_dump
            _restore_creative_ids(req, body)
            return body
        # The RAW path: normalize to JSON. A step dispatching a raw bag (so a
        # schema-invalid payload actually reaches the transport) may hand us typed objects
        # it built for setup; a REST body cannot carry them.
        return json_safe(self._ensure_required_request_fields(kwargs))

    def parse_rest_response(self, data: dict[str, Any]) -> CreateMediaBuyResult:
        """Rebuild a create_media_buy wire body as the branch the buyer received.

        ``CreateMediaBuyResult.revive`` is the same discrimination production runs when it
        reads a cached idempotency replay out of the store, so a test asserting on the
        reconstructed branch is asserting on production's own resolution rather than on a
        copy of it that can disagree.
        """
        return cast("CreateMediaBuyResult", CreateMediaBuyResult.revive(data))


class RealFormatResolverMediaBuyCreateEnv(MediaBuyCreateEnv):
    """``MediaBuyCreateEnv`` with the format-spec fetch left UNPATCHED.

    ``MediaBuyCreateEnv`` mocks ``_get_format_spec_sync`` so ordinary
    create_media_buy tests never resolve a format over the network. This variant
    drops exactly that one patch and changes nothing else, so the pre-adapter
    creative validation runs the real ``format_resolver`` → ``CreativeAgentRegistry``
    → egress-seam chain — which is the point: a refusal whose wire envelope is
    under test has to be produced by production code, including the ``field``
    the production call site chooses for it.

    TRAP: because the mock is gone, ``self.mock["format_spec"]`` does not exist
    after ``__enter__`` — the stand-in below is deleted as soon as the happy-path
    wiring has finished with it. A test that wants to INJECT a format-spec result
    or error wants plain ``MediaBuyCreateEnv``, not this class.
    """

    EXTERNAL_PATCHES = {
        name: target for name, target in MediaBuyCreateEnv.EXTERNAL_PATCHES.items() if name != "format_spec"
    }

    def _configure_mocks(self) -> None:
        # The happy-path wiring pokes ``self.mock["format_spec"]``. A throwaway
        # stand-in keeps those lines harmless without forking the rest of the
        # wiring, which this env does want.
        self.mock["format_spec"] = MagicMock()
        try:
            super()._configure_mocks()
        finally:
            del self.mock["format_spec"]
