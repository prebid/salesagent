"""State a setting a test depends on, in typed form, on the object production reads.

No production code reads the environment. ``ruff-environment.toml`` bans ``os.environ``
and ``os.getenv`` under ``src/`` and ``scripts/`` outside the settings loader, so every
knob reaches production as a NAMED FACT on the settings object --
``get_settings().limits.adcp_outbound_backoff_base_seconds``
(``src/core/security/outbound_http.py``), never as a string in the environ.

A test that wrote ``monkeypatch.setenv("ADCP_OUTBOUND_BACKOFF_BASE_SECONDS", "0.001")``
was therefore exercising the LOADER'S STRING PARSING and only reaching the seam as a side
effect of it -- and only when nothing had already built the settings, because
:func:`src.core.config.get_settings` caches. That made the mechanism order-dependent in a
way no call site could see: a fixture that constructed anything reading settings (a
``CreativeAgentRegistry()`` reads one in ``__init__``) froze the defaults, the later
``setenv`` landed nowhere, and the test ran against a posture it had explicitly asked to
change. Two whole test files were failing that way, and a third was passing only because
its own hatch flip did nothing.

So: construct the fact. :func:`inject_limits` writes the typed value onto the settings
object the process reads, which is what the test actually depends on, and says so in the
test rather than in a string a loader has to interpret.

ACCUMULATING, on purpose. Each call replaces only the fields it names, on top of whatever
is already there, so two calls in one test (an open egress hatch, then a fast backoff base)
compose instead of the second one silently reverting the first. That is the whole ordering
hazard the environment route had, removed rather than patched.
"""

from __future__ import annotations

import os
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from unittest.mock import patch

if TYPE_CHECKING:
    from types import TracebackType

    import pytest

    from src.core.config import AuthSettings, DatabaseSettings, IntegrationSettings, LimitSettings, RuntimeSettings

# Where the platform's AI credential comes from. With PYDANTIC_AI_PROVIDER unset the
# platform provider is Google, so GEMINI_API_KEY is the key that counts; the others are
# removed so an ambient provider/model/key from the developer's shell cannot make a
# different vendor the platform's.
PLATFORM_AI_ENV: tuple[str, ...] = (
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "ANTHROPIC_API_KEY",
    "PYDANTIC_AI_PROVIDER",
    "PYDANTIC_AI_MODEL",
)

# The two rows the Admin UI's AI Services form stores in ``tenant.ai_config``
# (``update_ai`` in ``src/admin/blueprints/settings.py``): it always writes ``provider`` and
# ``model``, and adds ``api_key`` only when the seller supplies one. Defined once, so a
# change to what the form stores is a change here and every test grading those rows
# follows it.

#: The seller filled in provider, model and key: a usable configuration of its own.
ADMIN_UI_AI_CONFIG: dict[str, str] = {
    "provider": "anthropic",
    "model": "claude-sonnet-4-20250514",
    "api_key": "sk-ant-tenant",
}

#: The seller left the key field blank; the form says "AI features will be disabled" as it
#: saves this. ``TenantAIConfig.from_tenant`` answers ``UNUSABLE_AI_CONFIG`` for it when
#: the legacy column holds no key.
KEYLESS_AI_CONFIG: dict[str, str] = {"provider": "google", "model": "gemini-2.0-flash"}


def _inject(monkeypatch: pytest.MonkeyPatch, group: str, overrides: dict[str, Any]) -> Any:
    """Replace the named fields of one settings group on the cached settings; return the group."""
    # Compose the app first. src.app calls load_settings() when it is imported, which
    # replaces the settings object, so an injection made before a later first import of it (an
    # env entered after this call, say) would be discarded.
    import src.app  # noqa: F401
    import src.core.config as config_module
    from src.core.config import get_settings

    current = get_settings()
    group_settings = getattr(current, group)
    unknown = set(overrides) - set(type(group_settings).model_fields)
    if unknown:
        raise AttributeError(f"not {type(group_settings).__name__} fields: {sorted(unknown)}")
    # ``model_copy`` rather than a re-validated construction: the value is already typed,
    # and re-running validation here would make this helper's behaviour depend on the
    # constraints of fields the caller did not name.
    updated = group_settings.model_copy(update=overrides)
    monkeypatch.setattr(config_module, "_settings", replace(current, **{group: updated}))
    return updated


def inject_limits(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> LimitSettings:
    """Put ``overrides`` on the cached settings' :class:`LimitSettings` and return it.

    Args:
        monkeypatch: the test's monkeypatch, so the previous settings object is restored
            at teardown and nothing leaks to the next test.
        overrides: settings-field names with the values to inject, TYPED --
            ``adcp_outbound_backoff_base_seconds=0.001``, not ``"0.001"``. A name that is
            not a field is refused here rather than being ignored.

    Returns:
        The injected ``LimitSettings``, for a caller that wants to read a shipped default
        off it without a second import.
    """
    return _inject(monkeypatch, "limits", overrides)


def inject_runtime(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> RuntimeSettings:
    """Put ``overrides`` on the cached settings' :class:`RuntimeSettings` and return it.

    Same contract as :func:`inject_limits`: typed values, unknown names refused,
    accumulating, restored at teardown -- e.g. ``sales_agent_domain="agent.example.com"``.
    """
    return _inject(monkeypatch, "runtime", overrides)


def inject_integrations(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> IntegrationSettings:
    """Put ``overrides`` on the cached settings' :class:`IntegrationSettings` and return it.

    Same contract as :func:`inject_limits` -- e.g. ``logfire_token="pylf_v1_us_platform"``.
    """
    return _inject(monkeypatch, "integrations", overrides)


def inject_database(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> DatabaseSettings:
    """Put ``overrides`` on the cached settings' :class:`DatabaseSettings` and return it.

    Same contract as :func:`inject_limits` -- e.g. ``database_url=...`` for a database that is down.
    """
    return _inject(monkeypatch, "database", overrides)


def inject_auth(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> AuthSettings:
    """Put ``overrides`` on the cached settings' :class:`AuthSettings` and return it.

    Same contract as :func:`inject_limits` -- e.g. ``gam_oauth_client_id=...`` for a deployment
    with a GAM OAuth client.
    """
    return _inject(monkeypatch, "auth", overrides)


class PlatformAICredential:
    """The platform's AI credential, stated for the length of a test: none, or one Gemini key.

    ``tests/conftest.py`` sets ``GEMINI_API_KEY`` for every test, and
    ``AIServiceFactory.build`` falls back to the platform key, so a test about the
    SELLER's own configuration has to remove it or every tenant looks AI-enabled.

    Pinned in the ENVIRONMENT, unlike :func:`inject_limits`: a composition root rebuilds
    the settings from the environment whenever it starts (the REST leg imports
    ``src.app``, which calls ``load_settings()``), so a value put only on the settings
    object is undone by the first REST dispatch. The settings are reloaded on every
    change and again after the environment is restored.

    A harness env calls :meth:`start` and registers :meth:`stop` with its guard; a test
    uses it as a context manager.
    """

    def __init__(self, gemini_api_key: str | None = None) -> None:
        """``gemini_api_key`` is the platform key :meth:`start` states; ``None`` is none."""
        self._environ = patch.dict(os.environ)
        self._gemini_api_key = gemini_api_key

    def start(self) -> None:
        self._environ.start()
        self.set(self._gemini_api_key)

    def set(self, gemini_api_key: str | None) -> None:
        """Replace the platform credential: ``None`` removes it."""
        from src.core.config import load_settings

        for var in PLATFORM_AI_ENV:
            os.environ.pop(var, None)
        if gemini_api_key is not None:
            os.environ["GEMINI_API_KEY"] = gemini_api_key
        load_settings()

    def stop(self) -> None:
        from src.core.config import load_settings

        self._environ.stop()
        load_settings()

    def __enter__(self) -> PlatformAICredential:
        self.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()
