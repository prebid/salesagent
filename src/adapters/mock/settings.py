"""The mock adapter's settings: what a seller configures for the simulating ad server."""

from src.adapters.base import BaseConnectionConfig


class Settings(BaseConnectionConfig):
    """The mock adapter's settings.

    Adds nothing to the base: ``manual_approval_required`` is the whole of the mock
    adapter's connection configuration. It once carried ``dry_run``, which the
    adapter stopped reading when the testing-hook channel went away (a1b79d22d);
    the field and the adapter-config column behind it are gone.
    """
