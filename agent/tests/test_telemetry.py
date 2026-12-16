from common.telemetry import TelemetrySettings
from telemetry import AgentIdentity, setup_agent_telemetry


def test_agent_telemetry_off_without_connection_string():
    settings = TelemetrySettings(connection_string=None, record_content=True)
    assert setup_agent_telemetry(settings, AgentIdentity("weather-agent", "weather", "Weather", "test")) is False
