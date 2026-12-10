"""Constructing a live vendor client requires its connection settings."""

from unittest.mock import Mock

import pytest

from src.adapters.kevel import Kevel
from src.adapters.triton_digital import TritonDigital
from src.core.exceptions import AdCPConfigurationError


@pytest.fixture
def mock_principal():
    return Mock(principal_id="principal_123", name="test_principal")


def test_kevel_without_a_network_id_refuses_to_be_built(mock_principal):
    """No network id, no Kevel adapter: there is no offline mode to fall back to."""
    mock_principal.get_adapter_id = Mock(return_value="123")

    with pytest.raises(AdCPConfigurationError) as exc:
        Kevel(
            config={"api_key": "test_key", "base_url": "https://api.kevel.com"},
            principal=mock_principal,
            tenant_id="tenant_123",
        )

    assert exc.value.field == "network_id"


def test_triton_without_an_auth_token_refuses_to_be_built(mock_principal):
    """No auth token, no Triton adapter: there is no offline mode to fall back to."""
    mock_principal.get_adapter_id = Mock(return_value="123")

    with pytest.raises(AdCPConfigurationError) as exc:
        TritonDigital(
            config={"api_key": "test_key", "base_url": "https://api.tritondigital.com"},
            principal=mock_principal,
            tenant_id="tenant_123",
        )

    assert exc.value.field == "auth_token"
