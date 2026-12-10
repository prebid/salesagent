"""Seeding and boundary helpers for tests that drive a media-buy approval for real.

An admin approval route calls ``execute_approved_media_buy``, which is the sole
post-adapter writer of the media-buy row. A test that patches that callee has
removed the only writer, so it can no longer assert anything about what the
approval persisted. These helpers use a configured Mock adapter and real seller transactions.

Getting a buy through that callee needs more than a ``MediaBuyFactory`` row — see
``seed_pending_buy`` — and getting a creative through the asset gate needs more
than a ``CreativeFactory`` row — see ``uploadable_creative``. Both are here rather
than in one test module because the workflows, operations and creatives approval
routes all need them.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any


def login_as(client: Any, *, tenant_id: str, email: str = "test@example.com", super_admin: bool = True) -> None:
    """Authenticate an admin test client as a user scoped to ``tenant_id``.

    ``super_admin=False`` is what makes a session tell ``@require_tenant_access()``
    apart from its absence: a super admin is allowed across tenants by design, so a
    refusal test authenticated as one grades nothing.
    """
    with client.session_transaction() as sess:
        sess["authenticated"] = True
        sess["user"] = {"email": email, "is_super_admin": super_admin}
        sess["email"] = email
        sess["tenant_id"] = tenant_id
        sess["test_user"] = email
        sess["test_user_role"] = "super_admin" if super_admin else "tenant_admin"
        sess["test_user_name"] = email
        sess["test_tenant_id"] = tenant_id


def run_approval(
    media_buy_id: str, tenant_id: str, *, approved_by: str = "approver@example.com", approved_at: datetime | None = None
) -> Any:
    """Call the single post-adapter writer the way a route does, and return its result.

    ``execute_approved_media_buy`` returns a typed ``ApprovalResult``; it used to return
    ``tuple[bool, str | None]``, and a caller that unpacks the tuple now raises
    ``TypeError``. One spelling of the call lives here so the three integration modules
    that drive it directly cannot drift on the keyword arguments.
    """
    from src.core.tools.media_buy_create import execute_approved_media_buy

    return execute_approved_media_buy(
        media_buy_id,
        tenant_id,
        approved_by=approved_by,
        approved_at=approved_at or datetime.now(UTC),
    )


def finish_order_approval_workers(env: Any, tenant_id: str, *, cancel: bool) -> list[Any]:
    """Join only this fixture's real approval workers, including on an assertion failure."""
    import threading

    from src.core.database.models import SyncJob
    from src.services.order_approval_service import cancel_order_approval

    jobs = env.query(SyncJob, tenant_id=tenant_id, sync_type="order_approval")
    for job in jobs:
        if cancel:
            cancel_order_approval(job.sync_id)
        for thread in threading.enumerate():
            if thread.name == f"approval-{job.sync_id}":
                thread.join(timeout=30)
                assert not thread.is_alive(), "the owned approval worker did not finish"
    env.get_session().expire_all()
    return env.query(SyncJob, tenant_id=tenant_id, sync_type="order_approval")


def uploadable_creative(creative_factory: Any, **kwargs: Any) -> Any:
    """A creative that survives the asset gate an approval runs before uploading.

    The gate resolves the creative's format spec and then reads its media out of
    ``data["assets"]`` via ``read_creative_to_traffic``. ``CreativeFactory``'s defaults do not get
    through it: the format ``display_300x250`` is a legacy id absent from the
    reference catalog, and the asset is keyed ``banner``, which is neither an
    asset_id any format spec declares nor a member of production's
    ``MEDIA_ASSET_FALLBACK_IDS``. Both extraction priorities miss and the buy fails
    the gate on a seeding artifact rather than on anything under test.

    ``display_300x250_image`` IS in the catalog (served offline — ``ADCP_TESTING``
    is set autouse — so no creative agent is contacted), and it declares exactly the
    two asset_ids seeded here (its required assets, :func:`named_format_assets`), the click
    URL typed ``clickthrough``. ``banner_image`` is also in the fallback allowlist, so the
    extraction succeeds whether or not the spec resolves.
    """
    from tests.factories.creative_asset import LIBRARY_IMAGE_FORMAT, named_format_assets

    kwargs.setdefault("format", LIBRARY_IMAGE_FORMAT)
    kwargs.setdefault("data", {"assets": named_format_assets(LIBRARY_IMAGE_FORMAT, url_type="clickthrough")})
    return creative_factory(**kwargs)


@dataclass(frozen=True)
class SeededBuy:
    """The rows one approval needs: the ORM objects, plus the ids routes are addressed by."""

    tenant: Any
    principal: Any
    media_buy: Any
    context_id: str
    step_id: str

    @property
    def tenant_id(self) -> str:
        return self.tenant.tenant_id

    @property
    def media_buy_id(self) -> str:
        return self.media_buy.media_buy_id


def pending_media_buy(
    *,
    tenant: Any,
    principal: Any,
    package: dict[str, Any],
    starts_in_days: int,
    flight_days: int,
    **media_buy_fields: Any,
) -> Any:
    """A media-buy row an approval can rebuild its request from, with one requested ``package``.

    The ``raw_request`` revalidates as a ``CreateMediaBuyRequest``, and the row's resolved
    ``start_time``/``end_time`` are the flight the approval books. The caller writes the
    package row.
    """
    from tests.factories import MediaBuyFactory

    start_time = datetime.now(UTC) + timedelta(days=starts_in_days)
    end_time = start_time + timedelta(days=flight_days)
    return MediaBuyFactory(
        tenant=tenant,
        principal=principal,
        start_date=start_time.date(),
        end_date=end_time.date(),
        start_time=start_time,
        end_time=end_time,
        raw_request={
            "brand": {"domain": "testbrand.com"},
            "start_time": start_time.isoformat(),
            "end_time": end_time.isoformat(),
            "idempotency_key": f"approval-{uuid.uuid4().hex[:8]}",
            "packages": [package],
        },
        **media_buy_fields,
    )


def seed_pending_buy(
    *,
    starts_in_days: int,
    status: str = "pending_approval",
    creative_id: str | None = None,
    fail_on_create: bool = False,
) -> SeededBuy:
    """Seed a tenant + product + pending-approval buy + its approval step.

    The buy carries everything ``execute_approved_media_buy`` reconstructs from: a
    ``raw_request`` that revalidates as a ``CreateMediaBuyRequest`` (``MediaBuyFactory``'s
    default omits ``packages[].pricing_option_id``, and the route 500s on that before
    reaching anything under test), a ``MediaPackage`` naming a product that exists, and
    resolved ``start_time``/``end_time`` — which are also what
    ``resolve_flight_window_status`` reads, so ``starts_in_days`` decides the status the
    flight-window rule implies.

    ``status`` seeds the buy's starting state — ``pending_creatives`` for the
    creative-approval route, which unblocks a buy that is already waiting rather than
    approving one from scratch.

    Requires the factories to be bound to a session (the ``factory_session`` fixture).
    """
    from sqlalchemy.orm import object_session

    from src.core.context_manager import ContextManager
    from src.core.database.repositories.product import ProductRepository
    from src.core.tools.media_buy_create import ApprovalOutcome
    from tests.factories import (
        AdapterConfigFactory,
        CreativeAssignmentFactory,
        CreativeFactory,
        MediaPackageFactory,
        PricingOptionFactory,
        PrincipalFactory,
        ProductFactory,
        TenantFactory,
    )

    suffix = uuid.uuid4().hex[:8]

    tenant = TenantFactory(tenant_id=f"t_appr_{suffix}", ad_server="mock")
    principal = PrincipalFactory(tenant=tenant, principal_id=f"p_appr_{suffix}")
    product = ProductFactory(tenant=tenant, product_id=f"prod_appr_{suffix}")
    pricing = PricingOptionFactory(product=product)
    connection = AdapterConfigFactory(
        tenant=tenant, adapter_type="mock", config_json={"test_behavior": {"fail_on_create": fail_on_create}}
    )
    session = object_session(product)
    assert session is not None
    ProductRepository(session, tenant.tenant_id).add_connection(product.product_id, connection.connection_id)
    session.commit()

    media_buy_id = f"mb_appr_{suffix}"
    media_buy = pending_media_buy(
        tenant=tenant,
        principal=principal,
        package={"product_id": product.product_id, "budget": 5000.0, "pricing_option_id": pricing.pricing_option_id},
        starts_in_days=starts_in_days,
        flight_days=30,
        media_buy_id=media_buy_id,
        status=status,
    )
    # The row's budget and package_config (with the pricing_info the approval books from)
    # come from the raw_request package, as production's pending writer writes them.
    package_row = MediaPackageFactory(media_buy=media_buy, package_id=f"pkg_appr_{suffix}", pricing_option=pricing)
    if creative_id is not None:
        creative = uploadable_creative(
            CreativeFactory, tenant=tenant, principal=principal, creative_id=creative_id, status="approved"
        )
        CreativeAssignmentFactory(creative=creative, media_buy=media_buy, package_id=package_row.package_id)

    # The access grant that used to be written here by hand is now MediaBuyFactory's own
    # ``grant_account_access`` post-generation hook: a factory that cannot produce a
    # REACHABLE buy without the caller remembering a second factory is the factory's defect,
    # and three other fixtures were missing exactly this line. The reasoning is recorded on
    # the hook; pass ``grant_account_access=False`` to seed a buy whose principal is locked
    # out of its own account.

    cm = ContextManager()
    context = cm.create_context(tenant_id=tenant.tenant_id, principal_id=principal.principal_id)
    step = cm.create_workflow_step(
        context_id=context.context_id,
        step_type="media_buy_creation",
        owner="publisher",
        status="requires_approval",
        tool_name="create_media_buy",
        request_data={},
        object_mappings=[{"object_type": "media_buy", "object_id": media_buy_id, "action": "create"}],
    )
    if status == "pending_approval":
        reviewed = run_approval(media_buy_id, tenant.tenant_id)
        assert reviewed.outcome is ApprovalOutcome.REVIEW_REQUIRED, reviewed.error
    return SeededBuy(tenant, principal, media_buy, context.context_id, step.step_id)


@contextmanager
def booking_controller_env(*, auto_create: bool, package_count: int = 1, forecast_pending: bool = True):
    """A seller on a real review path with a stateful external GAM network."""
    from src.core.database.models import AdapterConfig
    from tests.factories.account import DEFAULT_TEST_ACCOUNT_ID
    from tests.factories.request import CreateMediaBuyRequestFactory, PackageRequestFactory
    from tests.harness.media_buy_create_update_list import MediaBuyTransactionEnv
    from tests.helpers.tls_material import start_tls_origin

    with MediaBuyTransactionEnv(auto_create_media_buys=auto_create) as env:
        tenant, _principal = env.setup_default_data(human_review_required=False)
        env.setup_default_account()
        products = [
            env.setup_product_chain(tenant, product_id=f"product_{index}", delivery_type="guaranteed")
            for index in range(package_count)
        ]
        env.sell_through_gam(advertiser_id="123", products=[product for product, _ in products])
        # GAM onboarding replaces the original Mock adapter configuration.
        # State the approval policy on the actual adapter the controller builds.
        env.get_one(AdapterConfig, tenant_id=tenant.tenant_id).gam_manual_approval_required = not auto_create
        env._configure_gam_client(
            order_approval_faults=["ForecastingError.NO_FORECAST_YET"] if forecast_pending else []
        )
        receiver = start_tls_origin(env._guard, "bookkeeping controller Slack receiver")
        tenant.slack_webhook_url = receiver.base_url
        env.get_session().commit()
        tenant_id = tenant.tenant_id
        env._guard("controller approval workers", lambda: finish_order_approval_workers(env, tenant_id, cancel=True))
        payload = CreateMediaBuyRequestFactory.payload(
            account={"account_id": DEFAULT_TEST_ACCOUNT_ID},
            packages=[
                PackageRequestFactory.payload(
                    product_id=product.product_id, pricing_option_id=pricing.pricing_option_id, budget=5000.0
                )
                for product, pricing in products
            ],
        )
        yield env, tenant_id, receiver, payload
