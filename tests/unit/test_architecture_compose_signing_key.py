"""Guard: no compose file an operator starts from sets a session signing key (#2293).

``FLASK_SECRET_KEY`` signs the Admin UI's session cookie, and ``is_super_admin`` trusts what
a signed session says for ``SUPER_ADMIN_RECHECK_SECONDS``. A key written into a compose file
is public, so a stack started from that file accepts a cookie anybody can sign. Left unset,
each process generates its own (``RuntimeSettings.flask_secret_key``); an operator who wants
sessions to survive a restart sets the variable in ``.env``, which the services read through
``env_file``.

The e2e stacks are the exception, and the only one: a test on the other side of HTTP states
its session by signing a cookie (``tests/helpers/admin_session.py``), so those stacks pin the
key the helpers sign with. The second test keeps the two from drifting apart.

Every compose file is read: the ones at the repository root and the deployment ones under
``deploy/``. The YAML is read in-process, as ``test_architecture_healthcheck_start_period.py`` reads it,
so the guard runs where the docker CLI is absent.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import yaml

from tests.helpers.admin_session import TEST_FLASK_SECRET_KEY
from tests.unit._architecture_helpers import repo_root

#: The stacks tests sign session cookies for. Every other compose file is an operator's.
E2E_COMPOSE = frozenset({"docker-compose.e2e.yml", "docker-compose.e2e.ports.yml"})

SIGNING_KEY = "FLASK_SECRET_KEY"


def _compose_files() -> list[Path]:
    """Every compose file in the repository: the ones at its root, and the deployment ones under ``deploy/``."""
    root = repo_root()
    return sorted([*root.glob("docker-compose*.yml"), *root.glob("deploy/**/compose*.yml")])


def _service_environments() -> Iterator[tuple[Path, str, dict[str, str]]]:
    """Each service of each compose file, with its ``environment`` as a dict."""
    for path in _compose_files():
        services = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("services") or {}
        for name, service in services.items():
            environment = (service or {}).get("environment") or {}
            if isinstance(environment, list):
                environment = dict(str(entry).partition("=")[::2] for entry in environment)
            yield path, name, {str(key): str(value) for key, value in environment.items()}


def test_compose_files_are_found() -> None:
    """The scan reads the operator's files and the e2e stack, so neither test below passes on nothing."""
    scanned = {path.relative_to(repo_root()).as_posix() for path, _, _ in _service_environments()}
    assert {
        "docker-compose.yml",
        "docker-compose.multi-tenant.yml",
        "docker-compose.e2e.yml",
        "deploy/vm/compose.yml",
    } <= scanned


def test_no_operator_compose_file_sets_a_signing_key() -> None:
    """An operator's compose file leaves the key to ``.env`` or to the per-process random default."""
    offenders = {
        (path.relative_to(repo_root()).as_posix(), service)
        for path, service, environment in _service_environments()
        if path.name not in E2E_COMPOSE and SIGNING_KEY in environment
    }
    assert offenders == set(), (
        f"{sorted(offenders)} set {SIGNING_KEY} in a compose file an operator starts from. Remove the "
        f"line: env_file passes an operator's own value from .env, and without one the app generates a key."
    )


def test_the_e2e_stack_signs_with_the_key_the_test_helpers_sign_with() -> None:
    """The e2e stack's key is the one ``sign_session`` falls back to, or a stated cookie would not verify."""
    values = {
        environment[SIGNING_KEY]
        for path, _, environment in _service_environments()
        if path.name == "docker-compose.e2e.yml" and SIGNING_KEY in environment
    }
    assert values, f"docker-compose.e2e.yml sets no {SIGNING_KEY}"
    assert all(TEST_FLASK_SECRET_KEY in value for value in values), values
