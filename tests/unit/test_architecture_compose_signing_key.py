"""Guard: no compose file an operator starts from sets a session signing key (#2293).

``FLASK_SECRET_KEY`` signs the Admin UI's session cookie, and ``is_super_admin`` trusts what
a signed session says for ``SUPER_ADMIN_RECHECK_SECONDS``. A key written into a compose file
is public, so a stack started from that file accepts a cookie anybody can sign. Left unset,
each process generates its own (``RuntimeSettings.flask_secret_key``); an operator who wants
sessions to survive a restart sets the variable in ``.env``, which the services read through
``env_file``.

The e2e stack is the exception, and the only one: a test on the other side of HTTP states
its session by signing a cookie (``tests/helpers/admin_session.py``), so that stack's servers
pin the key the helpers sign with, as a literal the environment cannot replace. ``PINS`` names
each service that does, with the exact value, and the tree is compared with it by equality:
a key an operator's file gains, a key the e2e stack loses, and a pinned value that differs
from the helpers' constant each fail the same test.

Every tracked ``*.yml`` or ``*.yaml`` file whose name contains ``compose`` is read, wherever
it is in the repository. The YAML is read in-process, as
``test_architecture_healthcheck_start_period.py`` reads it, so the guard runs where the docker
CLI is absent.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.helpers.admin_session import TEST_FLASK_SECRET_KEY
from tests.unit._architecture_helpers import (
    compose_service_environment,
    iter_git_tracked_files,
    load_yaml,
    rel,
    repo_root,
)

pytestmark = pytest.mark.arch_guard

SIGNING_KEY = "FLASK_SECRET_KEY"

#: Every (compose file, service) that sets the key, with the value it sets. Nothing else may.
#: The value is the helpers' constant itself, with no interpolation: the server and the suite
#: read different environments, so a default either could override would let the two differ.
PINS = {
    ("docker-compose.e2e.yml", "adcp-server"): TEST_FLASK_SECRET_KEY,
    ("docker-compose.e2e.yml", "adcp-server-storyboard"): TEST_FLASK_SECRET_KEY,
}


def _compose_files() -> list[Path]:
    """Every tracked YAML file in the repository whose name contains ``compose``."""
    return sorted(
        path
        for path in iter_git_tracked_files(repo_root())
        if path.suffix in {".yml", ".yaml"} and "compose" in path.name
    )


def signing_key_pins(compose: dict) -> dict[str, str]:
    """Each service of a parsed compose document that sets the key, with the value it sets."""
    environments = {name: compose_service_environment(compose, name) for name in compose.get("services") or {}}
    return {name: environment[SIGNING_KEY] for name, environment in environments.items() if SIGNING_KEY in environment}


def test_compose_files_are_found() -> None:
    """The scan reads the operator's files, so the equality below does not pass on files it never opened."""
    assert {
        "docker-compose.yml",
        "docker-compose.multi-tenant.yml",
        "docker-compose.e2e.yml",
        "docker-compose.e2e.ports.yml",
        "deploy/vm/compose.yml",
    } <= {rel(path) for path in _compose_files()}


def test_the_key_is_set_only_where_pinned() -> None:
    """An operator's file sets no key, and each e2e service pins the one the test helpers sign with."""
    found = {
        (rel(path), service): value
        for path in _compose_files()
        for service, value in signing_key_pins(load_yaml(path)).items()
    }
    assert found == PINS, (
        f"{SIGNING_KEY} is set by {sorted(found)}; PINS allows {sorted(PINS)} with the test helpers' key. "
        f"Remove the line from an operator's file: env_file passes their own value from .env, and without "
        f"one the app generates a key."
    )
