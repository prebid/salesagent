"""The mock adapter: a simulated ad server for testing and local development.

The package is the adapter's interface (``AdapterModule``): ``ID``, ``Adapter`` and ``Settings``.
"""

from typing import Final

ID: Final = "mock"

from src.adapters.mock.adapter import Adapter  # noqa: E402
from src.adapters.mock.settings import Settings  # noqa: E402

__all__ = ["ID", "Adapter", "Settings"]
