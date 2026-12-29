"""MediaBuyCreateUpdateListEnv — one env for all three producers of a buy's revision.

AdCP 3.1.1 names the buy's ``revision`` as interchangeable across producers:
``dist/schemas/3.1.1/media-buy/update-media-buy-request.json`` says of ``revision``
"Obtain from get_media_buys or the most recent create/update response", and
``update-media-buy-response.json`` defines the response's own ``revision`` as
"Revision number after this update". Grading that agreement needs create, update
and get_media_buys in ONE environment, on ONE identity, against ONE row — which is
exactly what this composite provides.

No routing logic of its own: ``MediaBuyCreateListEnv`` already routes
``req=GetMediaBuysRequest`` to the list dispatch, and ``MediaBuyDualEnv`` already
routes ``req=UpdateMediaBuyRequest`` to the update dispatch and falls through to
create. Inheriting both linearizes to list -> update -> create, so a third copy of
either discriminator would be duplication (CLAUDE.md DRY invariant).

REST needs no routing logic here either, for the same reason: ``MediaBuyCreateListEnv``
switches the endpoint, body builder and response parser for the list branch, and
``MediaBuyDualEnv`` does the same for the update branch. The MRO below linearizes them in
that order, so all three verbs reach their own route — which they must, now that
``_NO_REST_UC_TAG_PREFIXES`` is empty and every UC-019 scenario is parametrized on
rest and e2e_rest.

GH #1941
"""

from __future__ import annotations

from tests.harness._mixins import LocalOriginMixin
from tests.harness._realize import realize_e2e
from tests.harness.media_buy_create_list import MediaBuyCreateListEnv
from tests.harness.media_buy_dual import MediaBuyDualEnv


class MediaBuyCreateUpdateListEnv(MediaBuyCreateListEnv, MediaBuyDualEnv):
    """create_media_buy + update_media_buy + get_media_buys on one identity.

    MRO: ``MediaBuyCreateListEnv`` -> ``MediaBuyListDispatchMixin`` ->
    ``MediaBuyDualEnv`` -> ``MediaBuyCreateEnv``. Each ``call_*`` checks its own
    discriminator and delegates upward, so a ``GetMediaBuysRequest`` reaches the
    list dispatch, an ``UpdateMediaBuyRequest`` reaches the update dispatch, and
    anything else reaches create. The update-module patches come from
    ``MediaBuyDualEnv.__enter__``; get_media_buys needs none (pure DB read).
    """


def _trigger_report_on_the_live_stack(env: AdServerFactoryWebhookEnv, media_buy_id: str) -> None:
    """``trigger_scheduled_delivery_report`` on e2e: the live server's scheduler sends the report.

    The same rows as in process, on the database the live server reads, and the production
    route driven over HTTP (``trigger_delivery_webhook_via_admin``). The report reaches the
    compose stack's capture service, which ``delivered_requests`` reads.
    """
    from tests.e2e._signing_e2e import trigger_delivery_webhook_via_admin

    env._report_on(media_buy_id)
    trigger_delivery_webhook_via_admin(env.e2e_config.base_url, tenant_id=env.tenant_id, media_buy_id=media_buy_id)


class AdServerFactoryWebhookEnv(LocalOriginMixin, MediaBuyCreateUpdateListEnv):
    """The factory's buy env with a webhook endpoint: the scheduled delivery report of a buy.

    The local origin (in process) or the capture service (e2e) receives the report, read
    through ``delivered_requests``. Only the scenario that reads a scheduled report runs here
    (route ``ad_server_factory_webhook``), so no other buy scenario starts an origin or opens
    the private-egress hatch the origin needs.
    """

    @realize_e2e(_trigger_report_on_the_live_stack)
    def trigger_scheduled_delivery_report(self, media_buy_id: str) -> None:
        """The seller's scheduler sends *media_buy_id*'s delivery report to this env's endpoint.

        Drives the production route ``/tenant/<id>/media-buy/<id>/trigger-delivery-webhook``
        through the in-process admin client; the route runs
        ``DeliveryWebhookScheduler.trigger_report_for_media_buy_by_id``.
        """
        self._report_on(media_buy_id)
        self.admin_request(self.tenant_id, "POST", f"media-buy/{media_buy_id}/trigger-delivery-webhook")

    def _report_on(self, media_buy_id: str) -> None:
        """The buy is one the scheduler reports on, with a reporting webhook to this env's endpoint.

        The webhook UC-004 seeds (``_seed_media_buy_for_delivery``, ``_attach_reporting_webhook``):
        a serving status, and the reporting webhook a real create writes, addressed to this env's
        endpoint. The scheduler's read selects active and completed buys and refines the status by
        the flight dates, so a buy created for a flight that starts tomorrow is moved to a flight
        that started yesterday: a buy the scheduler reports on is one already serving.
        """
        from datetime import UTC, datetime, timedelta

        from tests.harness._mixins import _attach_reporting_webhook, _seed_media_buy_for_delivery

        media_buy = _seed_media_buy_for_delivery(self, media_buy_id)
        started = datetime.now(UTC) - timedelta(days=1)
        media_buy.start_date = started.date()
        media_buy.start_time = started
        self._commit_factory_data()
        _attach_reporting_webhook(self, media_buy)
