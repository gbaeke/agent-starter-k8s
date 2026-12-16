import pytest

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


@pytest.mark.parametrize("value", ["false", "no", "1"])
def test_content_is_recorded_only_when_true(monkeypatch, value):
    monkeypatch.setenv("TELEMETRY_RECORD_CONTENT", value)
    assert TelemetrySettings.from_env().record_content is False
