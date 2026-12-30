"""The mock adapter: a simulated ad server for testing and local development.

The package exposes ``ID`` and ``Adapter``.
"""

from typing import Final

ID: Final = "mock"

from src.adapters.mock.adapter import Adapter  # noqa: E402

__all__ = ["ID", "Adapter"]
