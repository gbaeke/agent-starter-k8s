import pytest

from common.settings import ConfigError
from common.telemetry import TelemetrySettings, setup_telemetry


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("APPLICATIONINSIGHTS_CONNECTION_STRING", raising=False)
    monkeypatch.delenv("TELEMETRY_RECORD_CONTENT", raising=False)


def test_off_without_connection_string():
    settings = TelemetrySettings.from_env()
    assert settings == TelemetrySettings(connection_string=None, record_content=False)
    assert setup_telemetry("weather-test", "test", settings) is False


def test_reads_connection_string_and_content_flag(monkeypatch):
    monkeypatch.setenv("APPLICATIONINSIGHTS_CONNECTION_STRING", "InstrumentationKey=abc")
    monkeypatch.setenv("TELEMETRY_RECORD_CONTENT", "TRUE")
    assert TelemetrySettings.from_env() == TelemetrySettings("InstrumentationKey=abc", record_content=True)


def test_content_is_not_recorded_when_false(monkeypatch):
    monkeypatch.setenv("TELEMETRY_RECORD_CONTENT", "false")
    assert TelemetrySettings.from_env().record_content is False


@pytest.mark.parametrize("value", ["no", "1"])
def test_content_flag_rejects_anything_but_true_or_false(monkeypatch, value):
    monkeypatch.setenv("TELEMETRY_RECORD_CONTENT", value)
    with pytest.raises(ConfigError):
        TelemetrySettings.from_env()
