"""A real, isolated installation for the local first-run contract (#2260).

The startup probe runs the deployment entrypoint and its uvicorn child, without
substituting either startup function. Even e2e scenarios get their own database:
the stack's shared, explicitly seeded CI database must never be emptied.
"""

from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import redirect_stdout
from typing import Any

import httpx
import psycopg2
from psycopg2 import sql
from sqlalchemy import make_url, select

from scripts.run_server import LISTENING
from src.core.schemas.account import ListAccountsResponse
from tests.harness._base import IntegrationEnv
from tests.harness._mixins import AccountListDispatchMixin
from tests.harness.transport import E2EConfig
from tests.helpers.credentials import credential_headers


def _written(log: Any) -> str:
    """What the deployment has written to *log* so far.

    Read at an offset, never through a seek: the child writes through the same open file, so a
    seek would move the offset its next write lands at.
    """
    return os.pread(log.fileno(), os.fstat(log.fileno()).st_size, 0).decode(errors="replace")


class FirstRunEnv(AccountListDispatchMixin, IntegrationEnv):
    """No implicit tenant, principal, adapter, or external collaborator substitutes."""

    MCP_TOOL = A2A_SKILL = "list_accounts"
    RESPONSE_MODEL = ListAccountsResponse
    REST_ENDPOINT = AccountListDispatchMixin.LIST_REST_ENDPOINT
    EXTERNAL_PATCHES: dict[str, str] = {}

    def _enter_pre(self) -> None:
        from src.core import config
        from tests.helpers.postgres_admin import drop_database
        from tests.utils.database_helpers import production_db_pointed_at

        source = make_url(self._database_url or config.get_settings().database.database_url)
        database = f"first_run_{uuid.uuid4().hex}"
        admin = psycopg2.connect(source.set(database="postgres").render_as_string(hide_password=False))
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(database), sql.Identifier(source.username))
            )
        self._guard("first_run_database", lambda: drop_database(admin, database))
        self._database_url = source.set(database=database).render_as_string(hide_password=False)

        # These are deployment inputs, read by the real composition roots in both
        # processes. Restore the process-wide settings object when the env closes.
        old_settings = config.get_settings()
        inputs = {
            "ADCP_MULTI_TENANT": "false",
            "ADCP_AGENT_URL": "https://first-run.adcp.test",
            "ADCP_RUN_BACKGROUND_SCHEDULERS": "false",
            "OAUTH_CLIENT_ID": "",
            "OAUTH_CLIENT_SECRET": "",
            "GOOGLE_CLIENT_ID": "",
            "GOOGLE_CLIENT_SECRET": "",
        }
        previous = {key: os.environ.get(key) for key in inputs}
        os.environ.update(inputs)

        def restore_inputs() -> None:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            config._settings = old_settings

        self._guard("first_run_settings", restore_inputs)
        scope = production_db_pointed_at(self._database_url)
        scope.__enter__()
        self._guard("first_run_db_scope", lambda: scope.__exit__(None, None, None))
        config.load_settings()
        self._server_url: str | None = None
        self.demo_output = ""
        self.demo_exit_code: int | None = None
        self.demo_token: str | None = None

    def _seed_identity(self) -> None:
        """An empty installation is the subject: suppress the harness's e2e auto-seed."""
        return None

    def migrate(self) -> None:
        from scripts.ops.migrate import run_migrations

        run_migrations(exit_on_error=False)

    def seed_existing_tenant(self) -> None:
        from tests.factories import TenantFactory

        TenantFactory(tenant_id="acme", name="Acme Publisher", virtual_host="acme.adcp.test")
        self._commit_factory_data()

    def start(self, *, skip_migrations: bool) -> None:
        if self._server_url is not None:
            return
        # Port 0: the server binds a port the system picks and prints it (``LISTENING``), so no
        # other process can take the port between the choice and the bind.
        inputs = dict(os.environ, SKIP_NGINX="true", SKIP_CRON="true", ADCP_SALES_PORT="0", PYTHONUNBUFFERED="1")
        if skip_migrations:
            inputs["SKIP_MIGRATIONS"] = "true"
        else:
            inputs.pop("SKIP_MIGRATIONS", None)
        log = tempfile.TemporaryFile(mode="w+")
        self._guard("first_run_startup_log", log.close)
        proc = subprocess.Popen(
            [sys.executable, "-m", "scripts.deploy.run_all_services"], env=inputs, stdout=log, stderr=log
        )

        def stop() -> None:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)

        self._guard("first_run_server", stop)
        origin: str | None = None
        deadline = time.monotonic() + 180
        with httpx.Client(trust_env=False, timeout=1) as client:
            while time.monotonic() < deadline and proc.poll() is None:
                if origin is None:
                    reported = re.search(rf"{re.escape(LISTENING)}(\d+)", _written(log))
                    if reported is None:
                        time.sleep(0.2)
                        continue
                    origin = f"http://127.0.0.1:{reported.group(1)}"
                try:
                    if client.get(f"{origin}/health").status_code == 200:
                        self._server_url = origin
                        if self.is_e2e:
                            self.e2e_config = E2EConfig(base_url=origin, postgres_url=self._database_url)
                        return
                except httpx.TransportError:
                    pass
                time.sleep(0.2)
        raise AssertionError(f"The deployment did not become healthy (exit {proc.poll()}):\n{_written(log)}")

    def run_demo(self) -> None:
        from scripts.setup.demo_tenant import main

        self.before_demo = self.snapshot()
        output = io.StringIO()
        with redirect_stdout(output):
            self.demo_exit_code = main(["--virtual-host", "demo.adcp.test"])
        self.demo_output = output.getvalue()
        tokens = set(re.findall(r"\btok_[A-Za-z0-9_-]+", self.demo_output))
        assert len(tokens) <= 1, "The command printed more than one credential"
        self.demo_token = next(iter(tokens), None)
        if self.demo_token and self.is_e2e:
            self.start(skip_migrations=True)

    def demo_credential(self) -> dict[str, str]:
        assert self.demo_token is not None, self.demo_output
        return credential_headers(token=self.demo_token, tenant="demo")

    def tenant_ids(self) -> list[str]:
        from src.core.database.models import Tenant

        assert self._session is not None
        self._session.expire_all()
        return list(self._session.scalars(select(Tenant.tenant_id).order_by(Tenant.tenant_id)))

    def snapshot(self) -> dict[str, list[dict[str, Any]]]:
        """Read every application table, so 'writes nothing' includes credentials/catalogue."""
        from src.core.database.models import Base

        assert self._session is not None
        return {
            table.name: sorted((dict(row) for row in self._session.execute(select(table)).mappings()), key=repr)
            for table in Base.metadata.sorted_tables
        }

    def admin_page(self, path: str) -> httpx.Response:
        headers = {**credential_headers(host="unclaimed.adcp.test"), "Accept": "text/html"}
        if not self.is_e2e:
            from starlette.testclient import TestClient

            from src.app import app
            from tests.helpers.app_state import preserved_global_app_state

            with preserved_global_app_state(), TestClient(app, follow_redirects=False) as client:
                return client.get(path, headers=headers)
        self.start(skip_migrations=True)
        assert self._server_url is not None
        # This host deliberately identifies no tenant: grade the sole-tenant fallback.
        with httpx.Client(trust_env=False, follow_redirects=False) as client:
            return client.get(
                self._server_url + path,
                headers=headers,
                timeout=30,
            )

    def call_impl(self, **kwargs: Any) -> ListAccountsResponse:
        return self._call_list_impl(**kwargs)

    def parse_rest_response(self, data: dict[str, Any]) -> ListAccountsResponse:
        return self._parse_list_rest_response(data)
