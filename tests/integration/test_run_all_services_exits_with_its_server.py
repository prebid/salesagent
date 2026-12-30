"""The container entrypoint exits when a server it runs exits, with that server's exit code.

``scripts.deploy.run_all_services`` is the process a container runs. A launcher that outlives
its server is a container that stays up serving nothing, which no orchestrator restarts. The
server here exits because its port is taken: uvicorn's ``bind_socket`` exits
``STARTUP_FAILURE`` on a failed bind, and the launcher must end with that code.
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest
from uvicorn.config import STARTUP_FAILURE

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

ROOT = Path(__file__).resolve().parents[2]


def test_the_launcher_exits_with_the_code_of_a_server_that_exits(integration_db):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        inputs = dict(
            os.environ,
            SKIP_NGINX="true",
            SKIP_CRON="true",
            SKIP_MIGRATIONS="true",
            ADCP_SALES_HOST="127.0.0.1",
            ADCP_SALES_PORT=str(taken.getsockname()[1]),
            ADCP_MULTI_TENANT="false",
            ADCP_RUN_BACKGROUND_SCHEDULERS="false",
            PYTHONUNBUFFERED="1",
        )
        # A launcher that keeps running after its server died never returns: the timeout fails.
        launcher = subprocess.run(
            [sys.executable, "-m", "scripts.deploy.run_all_services"],
            env=inputs,
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=120,
        )

    output = launcher.stdout + launcher.stderr
    assert launcher.returncode == STARTUP_FAILURE, output
    assert "Address already in use" in output, output
    assert f"exited with code {STARTUP_FAILURE}; stopping the launcher" in output, output
