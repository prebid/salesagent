"""Operator-safe error answers for the admin Flask app.

:func:`register_error_handler` installs the app-wide answer for any exception a
route lets escape, so routes do not catch exceptions to build error responses.
An expected :class:`~src.core.operator_errors.OperatorRefusal` is answered with
its class's ``MESSAGE`` (the factory's refusals of a seller's ad server are answered by their
operator faces, ``seller_refusal``); a :class:`~src.core.operator_errors.RecordedFailure`
with the text it already carries; anything else with the fixed text and log
reference of :func:`src.core.operator_errors.safe_error_message`.
"""

import logging
from collections.abc import Callable, Iterable, Mapping, Sequence

from flask import Flask, flash, g, redirect, render_template, request, url_for
from flask.typing import ResponseReturnValue
from werkzeug.exceptions import HTTPException

from src.admin.csrf import request_origin
from src.admin.utils.helpers import caller_reads_json, json_failure, local_path
from src.core.adapter_factory import TenantNotConfiguredError
from src.core.operator_errors import AdServerNotConfigured, OperatorRefusal, RecordedFailure, safe_error_message

__all__ = ["redisplay_refused_form", "register_error_handler"]

logger = logging.getLogger(__name__)


def _same_site_referrer(referrer: str | None, origin: str, method: str, full_path: str) -> str | None:
    """The page *referrer* names, as a relative path, when it is on *origin* and is not a failed GET of itself.

    *origin* is the request's public ``scheme://host[:port]``; *method* and *full_path* are the
    failed request's. A ``Referer`` on this site is *origin* followed by a path, so nothing is
    parsed: only what follows *origin* is used, so no scheme or host from the header reaches
    ``redirect()``, and it must be a :func:`~src.admin.utils.helpers.local_path`.
    """
    if not referrer or not referrer.lower().startswith(origin + "/"):
        return None
    target = local_path(referrer[len(origin) :])
    if target is None:
        return None
    # Going back to the URL that just failed would loop, unless the request was a form
    # post: a form that posts to its own page (create_tenant) is redisplayed by a GET.
    if method == "GET" and target == full_path.rstrip("?"):
        return None
    return target


def _flash_errors(lines: Iterable[str]) -> None:
    for line in lines:
        flash(line, "error")


def redisplay_refused_form(refusal: OperatorRefusal, render_form: Callable[[], str]) -> ResponseReturnValue:
    """The form *render_form* renders, shown again with *refusal*, and answered with the refusal's ``STATUS``.

    A route that can keep the operator's input by rendering the form again catches the
    refusal for that alone. The page shows the refusal's ``MESSAGE`` and details, and the
    answer carries its class's ``STATUS``, as the error handler's does: a refused form is
    never answered 200. Everything else is the error handler's answer.
    """
    _flash_errors((refusal.MESSAGE, *refusal.details()))
    return render_form(), type(refusal).STATUS


def set_error_page_back_url(url: str) -> None:
    """Name the page the error page links back to, for a route whose failure has no same-site page to return to.

    An OAuth callback is the case: its ``Referer`` is the identity provider, or absent.
    """
    g.error_page_back_url = url


def _answer(
    message: str, status: int, fields: Mapping[str, object], details: Sequence[str] = ()
) -> ResponseReturnValue:
    """*message* as JSON for API and fetch callers; for a browser, a flash on the page it came from.

    With no same-site page to go back to, the browser gets the error page. *fields* are the
    JSON body's keys beside ``success`` and ``error``; *details* are the lines a browser is
    shown beside *message*.
    """
    if caller_reads_json():
        return json_failure(message, status, fields)
    back = _same_site_referrer(request.referrer, request_origin(), request.method, request.full_path)
    if back is None:
        _flash_errors(details)
        back_url = g.get("error_page_back_url")
        return render_template("error.html", error_message=message, back_url=back_url), status
    _flash_errors((message, *details))
    return redirect(back)


def _seller_connection_refusal(e: TenantNotConfiguredError) -> OperatorRefusal:
    """A page that needs the seller's ad server, for a seller whose record the factory refuses.

    The factory's refusal, as the operator's, one per record state (``seller_refusal``). The error
    page links back to the tenant's ad-server settings, where the record can be repaired.
    """
    from src.core.adapter_factory import seller_refusal

    _link_back_to_ad_server_settings((request.view_args or {}).get("tenant_id") or e.tenant_id)
    return seller_refusal(e)


def _link_back_to_ad_server_settings(tenant_id: str | None) -> None:
    """The error page links back to the tenant's ad-server settings, where the operator fixes the ad server.

    Only a browser gets the error page (:func:`_answer`). A JSON caller, such as the sync API,
    gets no link, so none is built: an app serving that API alone has no settings page to
    name.
    """
    if tenant_id and not caller_reads_json():
        g.error_page_back_url = url_for("tenants.tenant_settings", tenant_id=tenant_id, section="adapter")


def handle_unexpected_error(e: Exception) -> ResponseReturnValue:
    """The admin app's answer to any exception a route lets escape.

    ``HTTPException`` (``abort(404)`` and friends) passes through unchanged, except that
    an error status with no response of its own, sent to a caller that reads JSON, is
    answered as JSON with Werkzeug's status name as its text. An :class:`OperatorRefusal`
    is expected, so it is answered with its class's ``STATUS`` and ``MESSAGE``, beside its
    details, and logged at info. A :class:`RecordedFailure` is already logged and worded, so it is
    answered 500 with its ``operator_message`` and not logged again. Anything else is
    logged with its traceback under a reference by :func:`safe_error_message`, and the
    operator gets fixed text plus that reference with 500.
    """
    if isinstance(e, HTTPException):
        if e.response is None and e.code is not None and e.code >= 400 and caller_reads_json():
            return json_failure(e.name, e.code)
        return e
    if isinstance(e, TenantNotConfiguredError):
        e = _seller_connection_refusal(e)
    elif isinstance(e, AdServerNotConfigured):
        # Its message sends the operator to the ad-server settings; the error page links there.
        _link_back_to_ad_server_settings((request.view_args or {}).get("tenant_id"))
    if isinstance(e, OperatorRefusal):
        logger.info("Operator refusal: %s", e)
        return _answer(e.MESSAGE, type(e).STATUS, e.response_fields(), e.details())
    if isinstance(e, RecordedFailure):
        return _answer(e.operator_message, 500, e.response_fields())
    return _answer(safe_error_message(e), 500, {})


def register_error_handler(app: Flask) -> None:
    app.register_error_handler(Exception, handle_unexpected_error)
