"""One admin client on either transport, shared by every admin harness env.

The admin UI is reached two ways: a Flask test client against :func:`admin_test_app` in
this process, or a ``requests.Session`` against a live server. How the request is sent,
how the admin session is stated, and how the response is read differ by transport and by
nothing else, so they live here once. An env names its routes and reads its rows;
:class:`AdminClient` sends the request and :class:`AdminResponse` is what comes back.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from tests.helpers.admin_session import (
    admin_session_payload,
    admin_test_app,
    drop_stated_session_cookie,
    state_flask_session,
    state_http_session,
)

#: Where the in-process Flask client sends its requests.
_IN_PROCESS_ORIGIN = "https://localhost"

#: What a current browser sends on a page load and on a form submit. The admin app answers
#: a caller that sends neither ``Sec-Fetch-Mode: navigate`` nor an ``Accept`` preferring HTML
#: with JSON (``caller_reads_json``), so a request that stands for a browser must say so.
BROWSER_PAGE_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Sec-Fetch-Mode": "navigate",
}

#: What a client that is not a browser sends: no ``Accept``, ``Origin`` or ``Sec-Fetch-*``
#: header (``requests`` would add ``Accept: */*`` itself). The admin app answers it with JSON.
NO_BROWSER_HEADERS: dict[str, str | None] = {"Accept": None}


class _CaseInsensitiveHeaders(dict):
    """Header mapping that looks up regardless of case, on either transport.

    HTTP header names are case-insensitive (RFC 9110 §5.1), and the two
    transports genuinely differ: werkzeug hands back canonical ``Location``,
    while the live server emits lowercase ``location`` (ASGI normalizes header
    names). Both source objects model that correctly — werkzeug ``Headers`` and
    requests ``CaseInsensitiveDict`` — but ``dict(response.headers)`` threw the
    property away, so ``headers.get("Location")`` silently returned "" over real
    HTTP and every redirect assertion read as "no redirect happened".
    Six BR-ADMIN-ACCOUNTS scenarios failed on this the first
    time they ran over the wire.
    """

    def __init__(self, headers: Any) -> None:
        super().__init__({str(k).lower(): v for k, v in dict(headers).items()})

    def get(self, key: str, default: Any = None) -> Any:
        return super().get(key.lower(), default)

    def __getitem__(self, key: str) -> Any:
        return super().__getitem__(key.lower())

    def __contains__(self, key: object) -> bool:
        return super().__contains__(str(key).lower())


class AdminResponse:
    """Unified response wrapper for Flask test_client and requests.Session.

    Normalizes the response interface so step definitions don't need to
    know which transport is active.
    """

    def __init__(self, status_code: int, data: bytes, headers: Any, json_data: Any = None) -> None:
        self.status_code = status_code
        self._data = data
        self.headers = _CaseInsensitiveHeaders(headers)
        self._json_data = json_data

    @property
    def data(self) -> bytes:
        return self._data

    def get_json(self) -> Any:
        if self._json_data is not None:
            return self._json_data
        return json.loads(self._data)

    def flashes(self) -> list[tuple[str, str]]:
        """``(category, message)`` per flash ``base.html`` rendered into this page, in order.

        :meth:`AdminClient.submit` follows the redirect, so a flash arrives rendered into the
        page the browser lands on rather than waiting in the session.
        """
        alerts = BeautifulSoup(self._data, "html.parser").select(".flash-messages > .alert")
        return [
            (
                next(css.removeprefix("alert-") for css in alert["class"] if css.startswith("alert-")),
                alert.find(string=True, recursive=False).strip(),
            )
            for alert in alerts
        ]

    @classmethod
    def from_flask(cls, response: Any) -> AdminResponse:
        """Wrap a Flask/werkzeug test response."""
        return cls(
            status_code=response.status_code,
            data=response.data,
            headers=dict(response.headers),
        )

    @classmethod
    def from_requests(cls, response: Any) -> AdminResponse:
        """Wrap a requests.Response."""
        return cls(
            status_code=response.status_code,
            data=response.content,
            headers=dict(response.headers),
            json_data=response.json()
            if response.headers.get("content-type", "").startswith("application/json")
            else None,
        )


class AdminClient:
    """An admin's client on one transport: a Flask test client, or an HTTP session.

    *base_url* picks the transport, and the caller supplies it: ``None`` drives
    :func:`admin_test_app` in this process, a URL drives the live server there. The
    in-process app is composed here, on construction, so a deployment fact a Given patched
    onto the settings before the first request is the one the app serves under.

    Redirects are never followed on either transport: a step reads the redirect itself.
    """

    def __init__(self, base_url: str | None = None) -> None:
        self._base_url = base_url
        self._flask_client: Any = None
        self._http: Any = None
        if base_url is None:
            self._flask_client = admin_test_app().test_client().__enter__()
        else:
            import requests

            self._http = requests.Session()

    @property
    def origin(self) -> str:
        """The scheme and host requests are sent to, as a browser's ``Referer`` names a page."""
        return self._base_url or _IN_PROCESS_ORIGIN

    def authenticate(self, tenant_id: str) -> None:
        """State a super-admin session for *tenant_id*."""
        self.state_session(admin_session_payload(tenant_id))

    def state_session(self, payload: Mapping[str, object]) -> None:
        """State *payload* as the session, replacing whatever the client held, through this transport's writer."""
        if self._flask_client is not None:
            state_flask_session(self._flask_client, payload)
        else:
            state_http_session(self._http, payload)

    def clear_auth(self) -> None:
        """Drop the admin session, so the next request arrives anonymous."""
        if self._flask_client is not None:
            with self._flask_client.session_transaction() as session:
                session.clear()
        else:
            import requests

            self._http.close()
            self._http = requests.Session()

    def request(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str | None] | None = None,
    ) -> AdminResponse:
        """Send *method* to *path* (``/tenant/...``) with a form body or a JSON body.

        With no *headers* and no JSON body the request is a browser's (a page load or a form
        post) and carries :data:`BROWSER_PAGE_HEADERS`. A header given as ``None`` is not sent
        at all, on either transport (``requests`` otherwise sends ``Accept: */*`` itself).
        """
        if headers is None and json is None:
            headers = dict(BROWSER_PAGE_HEADERS)
        if self._flask_client is not None:
            sent = {name: value for name, value in (headers or {}).items() if value is not None}
            # Over https, because a production app marks its session cookie Secure.
            response = self._flask_client.open(
                path, method=method.upper(), data=data, json=json, headers=sent, base_url=_IN_PROCESS_ORIGIN
            )
            return AdminResponse.from_flask(response)
        response = self._http.request(
            method, f"{self._base_url}{path}", data=data, json=json, headers=headers, allow_redirects=False, timeout=60
        )
        if "session" in response.cookies:
            drop_stated_session_cookie(self._http)
        return AdminResponse.from_requests(response)

    def get_landing_page(self, host: str) -> AdminResponse:
        """GET the root page as a visitor at *host* does: the public landing page of the tenant declaring it.

        The landing page is the AdCP server's root route, not an admin page, so in process it is
        served by the server's own app, and over e2e by the live server at this client's origin;
        on both, the ``Host`` names the tenant.
        """
        if self._flask_client is not None:
            from starlette.testclient import TestClient

            from src.app import app

            served = TestClient(app).get("/", headers={"Host": host}, follow_redirects=False)
            return AdminResponse(served.status_code, served.content, served.headers)
        response = self._http.get(f"{self._base_url}/", headers={"Host": host}, allow_redirects=False, timeout=60)
        return AdminResponse.from_requests(response)

    def submit(
        self,
        path: str,
        data: dict[str, Any],
        *,
        from_page: str | None = None,
        browser_headers: dict[str, str | None] | None = None,
    ) -> AdminResponse:
        """POST the form *data* to *path* as a browser does, and GET the page its redirect names, flash included.

        *from_page* is the page the form is on, sent as the browser's ``Referer``: the page an
        answer goes back to. A value that starts with ``/`` is a path on this server; anything
        else is sent as given. Without it the request names no page to go back to. A form that answers
        without a redirect (it re-rendered with an error) is returned as is. *browser_headers*
        say how the browser asks for a page, :data:`BROWSER_PAGE_HEADERS` by default.
        """
        headers: dict[str, str | None] = dict(BROWSER_PAGE_HEADERS if browser_headers is None else browser_headers)
        if from_page is not None:
            headers["Referer"] = f"{self.origin}{from_page}" if from_page.startswith("/") else from_page
        return self.follow(self.request("post", path, data=data, headers=headers))

    def follow(self, response: AdminResponse) -> AdminResponse:
        """Follow the form response's redirect, retaining its flash message."""
        location = response.headers.get("location")
        if not location:
            return response
        target = urlsplit(location)
        return self.request("get", target.path + (f"?{target.query}" if target.query else ""))

    def close(self) -> None:
        if self._flask_client is not None:
            self._flask_client.__exit__(None, None, None)
            self._flask_client = None
        if self._http is not None:
            self._http.close()
            self._http = None


def guarded_admin_client(
    guard: Callable[[str, Callable[[], None]], None], base_url: str | None, tenant_id: str | None
) -> AdminClient:
    """An :class:`AdminClient`, optionally authenticated for *tenant_id*, closed by *guard*.

    An env opens it on its first admin request, after every Given, so the in-process app is
    composed under the deployment a Given chose.
    """
    client = AdminClient(base_url)
    guard("admin_client", client.close)
    if tenant_id is not None:
        client.authenticate(tenant_id)
    return client


def request_product_deletion(client: AdminClient, tenant_id: str, product_id: str) -> AdminResponse:
    """The seller asks the Admin UI's product delete route to delete *product_id* of *tenant_id*, on *client*.

    Returns the route's answer: a product a media buy books is refused (``ProductBooked``). The
    products page's fetch sends a JSON content type, so the app answers a refusal as JSON.
    """
    return client.request(
        "DELETE", f"/tenant/{tenant_id}/products/{product_id}/delete", headers={"Content-Type": "application/json"}
    )


def request_product_archival(client: AdminClient, tenant_id: str, product_id: str) -> AdminResponse:
    """The seller archives *product_id* of *tenant_id* through the Admin UI's archive route, on *client*.

    The products page's fetch sends a JSON content type, as for :func:`request_product_deletion`.
    """
    return client.request(
        "POST", f"/tenant/{tenant_id}/products/{product_id}/archive", headers={"Content-Type": "application/json"}
    )


class AdminOperatorMixin:
    """The seller's operator, for an ``IntegrationEnv`` whose scenario includes an admin action.

    One :class:`AdminClient` on the env's OWN transport: in this process when the env has no
    ``e2e_config``, over HTTP to that live server when it has one. So an AdCP scenario whose
    Given is an operator action (authoring a product, syncing a publisher) runs that action
    against the same deployment its When then dispatches to, on every transport.

    The client is opened on the first request, after every earlier Given: the in-process
    app is composed under the settings those Givens chose. Factory rows are committed first,
    because the admin request reads them in its own session.
    """

    _admin: AdminClient | None = None
    _admin_in_process: AdminClient | None = None
    _admin_auth_cleared: bool = False

    def admin_client(self, tenant_id: str, *, in_process: bool = False) -> AdminClient:
        """The operator's client for *tenant_id*, opened on first use, after factory rows commit.

        *in_process* is :meth:`admin_request`'s: a client on the admin app in this process,
        whatever the env's transport. Either client keeps the sign-out state (:meth:`clear_auth`).
        """
        self._commit_factory_data()  # type: ignore[attr-defined]
        auth_tenant = None if self._admin_auth_cleared else tenant_id
        if in_process:
            if self._admin_in_process is None:
                self._admin_in_process = guarded_admin_client(self._guard, None, auth_tenant)  # type: ignore[attr-defined]
            return self._admin_in_process
        if self._admin is None:
            e2e_config = self.e2e_config  # type: ignore[attr-defined]
            base_url = e2e_config.base_url if e2e_config is not None else None
            self._admin = guarded_admin_client(self._guard, base_url, auth_tenant)  # type: ignore[attr-defined]
        return self._admin

    def authenticate(self, tenant_id: str) -> None:
        """Authenticate again after an explicit sign-out or tenant change."""
        self._admin_auth_cleared = True
        self.admin_client(tenant_id).authenticate(tenant_id)
        self._admin_auth_cleared = False

    def clear_auth(self) -> None:
        """Clear the existing operator credentials without replacing the client."""
        self._admin_auth_cleared = True
        for client in (self._admin, self._admin_in_process):
            if client is not None:
                client.clear_auth()

    def admin_request(
        self,
        tenant_id: str,
        method: str,
        path: str,
        *,
        data: dict[str, str] | None = None,
        json: dict[str, Any] | None = None,
        headers: dict[str, str | None] | None = None,
        in_process: bool = False,
    ) -> AdminResponse:
        """One request on the operator's client to *tenant_id*'s admin route at *path*.

        The body and *headers* are as :meth:`AdminClient.request` takes them. The client is the
        super admin's unless the env stated another caller's session on it.

        *in_process* runs the route on the admin app in THIS process on every transport,
        e2e_rest included, with the env's patches in force and production's engine on the
        deployment's database. It exists for an operator action whose effect the scenario reads
        at the env's in-process ad-server stand-in: the seller's approval of a creative pushes
        it to a live buy (``GamSellerMixin.approve_creative_as_seller``), and the
        @T-UC-002-local-creative-kind-*-retroactive-push scenarios read that push off the
        stand-in's creative manager. On e2e_rest the live server's ``mock.Adapter`` takes no
        creatives onto its orders, so the same route sent there would push nothing to read.
        """
        return self.admin_client(tenant_id, in_process=in_process).request(
            method, f"/tenant/{tenant_id}/{path}", data=data, json=json, headers=headers
        )

    def request_product_deletion(self, product_id: str) -> AdminResponse:
        """The seller asks the Admin UI's product delete route to delete *product_id* (:func:`request_product_deletion`)."""
        tenant_id = self.tenant_id  # type: ignore[attr-defined]
        return request_product_deletion(self.admin_client(tenant_id), tenant_id, product_id)

    def archive_product(self, product_id: str) -> None:
        """The seller archives *product_id* through the Admin UI (:func:`request_product_archival`)."""
        tenant_id = self.tenant_id  # type: ignore[attr-defined]
        response = request_product_archival(self.admin_client(tenant_id), tenant_id, product_id)
        assert response.status_code == 200, (
            f"archiving {product_id!r} answered {response.status_code}: {response.data!r}"
        )
