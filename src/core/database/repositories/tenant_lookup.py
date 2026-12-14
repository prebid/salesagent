"""Cross-tenant lookups on the ``tenants`` table: every one of them.

Deliberately NOT tenant-scoped, unlike ``TenantConfigRepository``: a lookup here
runs BEFORE a ``tenant_id`` is known, which is the question a tenant-scoped
repository cannot express. Same role ``account_lookup`` and ``principal_lookup``
already play for their tables.

TWO QUESTIONS, AND THE DIFFERENCE BETWEEN THEM IS LOAD-BEARING:

* **"Is this unique key already taken, by anyone?"** — ``find_by_subdomain``,
  ``find_by_virtual_host``, ``find_by_id_or_subdomain``, for the handlers that
  create or rename a tenant. Each maps to one of the three unique keys on
  ``tenants`` (``tenants_pkey``, ``tenants_subdomain_key``,
  ``ux_tenants_virtual_host_name`` on ``virtual_host_name``), so a handler recovering from one of those
  constraints via ``resolve_or_write`` re-resolves to the winner through the same
  method its pre-check used. These take NO ``is_active`` filter: an inactive
  tenant still occupies its subdomain in the index, so filtering it out would
  answer "free" for a key that is not.

* **"Which tenant serves this request?"** — the ``*_active_*`` methods, for
  routing. These DO filter ``is_active``, because a deactivated tenant is not
  served. Adding that filter to the first group, or dropping it from this one,
  is a defect in either direction; ``tests/integration/test_tenant_lookup_repository.py``
  grades both halves side by side.

``config_loader``'s four routing functions are thin wrappers over the second
group — they hold the session and the dict serialization, and issue no query of
their own, and so is the admin plane's ``core.get_tenant_from_hostname``.

The scope of that claim, exactly: nothing under ``src/`` answers WHICH TENANT a
request names outside this class. Cross-tenant LISTINGS are a third question: the
operator's tenant list and the tenant management API's list are answered here
(``count_active`` / ``list_active``, ``list_all``), and four are still written as raw
selects (``admin/sync_api.py``, ``admin/domain_access.py``). GH #2263 tracks those, and
the import ban that would make a second lookup unrepresentable.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session, joinedload

from src.core.database.models import MediaBuy, Tenant
from src.core.http_utils import hostname_of


class TenantLookupRepository:
    """Read access to tenants by their unique keys, across all tenants.

    Args:
        session: SQLAlchemy session (caller manages lifecycle).
    """

    def __init__(self, session: Session) -> None:
        self._session = session

    def find_by_subdomain(self, subdomain: str) -> Tenant | None:
        """The tenant holding ``subdomain`` (``tenants_subdomain_key``), if any."""
        return self._session.scalars(select(Tenant).filter_by(subdomain=subdomain)).first()

    def find_by_virtual_host(self, virtual_host: str) -> Tenant | None:
        """The tenant holding ``virtual_host`` (``ux_tenants_virtual_host_name``), if any.

        THE SAME predicate routing uses, which is what makes this a usable pre-check: the
        constraint a create or rename can trip is the functional unique index on the host's
        NAME, so a check that asked a narrower question would report "free" for a name the
        index then refuses. ``host`` and ``host:8443`` are the same name, and only one
        tenant can hold it.

        Case and port are therefore both out of the question here, and
        ``resolve_or_write`` requires exactly this: a pre-check that cannot see every
        collision the write can cause does not help.
        """
        return self._session.scalars(select(Tenant).where(_same_host(virtual_host))).first()

    def find_by_id(self, tenant_id: str) -> Tenant | None:
        """The tenant with this id, active or not.

        For an ADMIN view, which administers a deactivated tenant as readily as an active
        one — the routing sibling below is :meth:`find_active_by_id`, and the difference
        matters: routing must not answer for a tenant a deployment has turned off.
        """
        return self._session.get(Tenant, tenant_id)

    def find_by_ids(self, tenant_ids: Iterable[str]) -> dict[str, Tenant]:
        """The tenants with these ids, active or not, keyed by tenant_id, in ONE query.

        The bulk sibling of :meth:`find_by_id`, for an admin view of many tenants at once.
        An id no tenant holds is absent from the result.
        """
        stmt = select(Tenant).where(Tenant.tenant_id.in_(list(tenant_ids)))
        return {tenant.tenant_id: tenant for tenant in self._session.scalars(stmt).all()}

    def find_by_id_or_subdomain(self, tenant_id: str, subdomain: str) -> Tenant | None:
        """The tenant holding either key — the pair a tenant INSERT can collide on.

        Both branches are needed because the two are minted independently: the admin
        create-tenant form derives ``tenant_id`` from the subdomain, while the
        tenant management API mints a uuid-derived one. So a tenant created
        through the API can hold a subdomain that a tenant_id-only check reports
        as free.
        """
        return self._session.scalars(
            select(Tenant).where(or_(Tenant.tenant_id == tenant_id, Tenant.subdomain == subdomain))
        ).first()

    # ── Routing: which ACTIVE tenant serves this request ────────────────────

    def find_active_by_virtual_host(self, virtual_host: str) -> Tenant | None:
        """The active tenant served at *virtual_host*, if any. A port is ignored."""
        return self._session.scalars(select(Tenant).where(_same_host(virtual_host), Tenant.is_active.is_(True))).first()

    def active_tenant_id_for_virtual_host(self, virtual_host: str) -> str | None:
        """Just the tenant_id served at *virtual_host* — NO row is loaded.

        Identification, not hydration: the boundary resolver needs the id to scope its
        token check, and the row itself is loaded once afterwards by ``TenantContext.load``.
        """
        return self._session.scalars(
            select(Tenant.tenant_id).where(_same_host(virtual_host), Tenant.is_active.is_(True))
        ).first()

    def find_active_by_id(self, tenant_id: str) -> Tenant | None:
        """The active tenant with this id, if any."""
        return self._session.scalars(select(Tenant).filter_by(tenant_id=tenant_id, is_active=True)).first()

    def find_sole_active(self) -> Tenant | None:
        """The one active tenant, when exactly one is active; ``None`` for none or several.

        The single-tenant Admin entry's answer to "which tenant is this deployment" when the
        request's host names none: the database's own tenant, whatever its id (#2260).
        """
        active = self._session.scalars(select(Tenant).filter_by(is_active=True).limit(2)).all()
        return active[0] if len(active) == 1 else None

    # ── First run ───────────────────────────────────────────────────────────

    def any_exists(self) -> bool:
        """Whether the database holds any tenant, active or not: "set up" means it does (#2260)."""
        return self._session.scalars(select(Tenant.tenant_id).limit(1)).first() is not None

    # ── Listings: every tenant, for the operator's views ─────────────────────

    def count_active(self, *, ad_server_selected: bool | None = None, has_activity: bool | None = None) -> int:
        """How many active tenants :meth:`list_active` pages through under the same filters."""
        stmt = select(func.count()).select_from(Tenant).where(*_active_listing(ad_server_selected, has_activity))
        return self._session.scalar(stmt) or 0

    def list_active(
        self, *, limit: int, offset: int, ad_server_selected: bool | None = None, has_activity: bool | None = None
    ) -> list[Tenant]:
        """One page of the active tenants, by name, with ``adapter_config`` loaded.

        *ad_server_selected* keeps the tenants that name an ad server (True) or name none (False);
        *has_activity* keeps the tenants that hold a media buy (True) or hold none (False).
        None keeps every tenant.
        """
        stmt = (
            select(Tenant)
            .options(joinedload(Tenant.adapter_config))
            .where(*_active_listing(ad_server_selected, has_activity))
            .order_by(Tenant.name)
            .limit(limit)
            .offset(offset)
        )
        return list(self._session.scalars(stmt))

    def list_all(self) -> list[Tenant]:
        """Every tenant, active or not, newest first, with ``adapter_config`` loaded."""
        stmt = select(Tenant).options(joinedload(Tenant.adapter_config)).order_by(Tenant.created_at.desc())
        return list(self._session.scalars(stmt))


def _active_listing(ad_server_selected: bool | None, has_activity: bool | None) -> list[ColumnElement[bool]]:
    """The WHERE clauses of :meth:`TenantLookupRepository.list_active` and its count."""
    clauses: list[ColumnElement[bool]] = [Tenant.is_active.is_(True)]
    if ad_server_selected is True:
        clauses += [Tenant.ad_server.is_not(None), Tenant.ad_server != ""]
    elif ad_server_selected is False:
        clauses.append(Tenant.ad_server.is_(None) | (Tenant.ad_server == ""))
    if has_activity is not None:
        # EXISTS rather than a join or a subquery count: one probe per tenant row.
        holds_a_buy = select(MediaBuy.media_buy_id).where(MediaBuy.tenant_id == Tenant.tenant_id).exists()
        clauses.append(holds_a_buy if has_activity else ~holds_a_buy)
    return clauses


def _same_host(requested: str) -> ColumnElement[bool]:
    """Match the tenant whose host names the same NAME as *requested*, port aside.

    A port says how a deployment is reached, not which seller it is: the same tenant answers
    at ``host`` and at ``host:8443``, and which spelling a client sends depends on the port
    its origin uses. ``@T-TENANTID-host-with-port``
    (``tests/bdd/features/local-tenant-identification-routes.feature``) pins that on every
    transport, and the mixed-case readers in
    ``tests/integration/test_virtual_host_integration.py`` pin it per reader.

    At most one row can match, because ``ux_tenants_virtual_host_name`` is UNIQUE on
    ``virtual_host_name`` -- so one name is held by one tenant and this predicate is
    unambiguous.

    Both sides are stdlib: the stored side is written by ``Tenant._fold_virtual_host`` from
    ``urlsplit().hostname``, and the requested side is the same function. A plain-column
    equality, so it uses the index directly.
    """
    return Tenant.virtual_host_name == hostname_of(requested)
