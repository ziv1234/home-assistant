"""dynalite conftest."""

from unittest.mock import Mock

from dynalite_devices_lib.temperature import DynalitePanelTemperatureDevice
import pytest

from .common import create_mock_device

from tests.components.light.conftest import mock_light_profiles  # noqa: F401


@pytest.fixture
def mock_temperature_device() -> Mock:
    """Mock a Dynalite panel temperature device."""
    mock_dev = create_mock_device("sensor", DynalitePanelTemperatureDevice)
    mock_dev.temperature = 21.5
    mock_dev.available = True
    return mock_dev
