import httpx
import pytest
import respx

import weather
from common.errors import InvalidInput, NotFound, Unavailable, UpstreamError

ANTWERP = {"name": "Antwerp", "admin1": "Flanders", "country": "Belgium", "country_code": "BE",
           "latitude": 51.22, "longitude": 4.40}  # fmt: skip
ANTWERP_OHIO = {"name": "Antwerp", "admin1": "Ohio", "country": "United States", "country_code": "US",
                "latitude": 41.18, "longitude": -84.74}  # fmt: skip
FORECAST = {
    "timezone": "Europe/Brussels",
    "current": {"time": "2026-12-03T20:00", "temperature_2m": 6.1, "apparent_temperature": 3.0,
                "relative_humidity_2m": 88, "precipitation": 0.2, "weather_code": 61, "wind_speed_10m": 14.0},
    "daily": {"time": ["2026-12-03", "2026-12-04"], "weather_code": [61, 3], "temperature_2m_max": [7.0, 8.0],
              "temperature_2m_min": [2.0, 3.0], "precipitation_sum": [1.2, 0.0],
              "precipitation_probability_max": [80, 10], "wind_speed_10m_max": [20.0, 15.0]},
}  # fmt: skip


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client


@respx.mock
async def test_get_weather_happy_path(http):
    geo = respx.get(weather.GEOCODE_URL).respond(json={"results": [ANTWERP_OHIO, ANTWERP]})
    respx.get(weather.FORECAST_URL).respond(json=FORECAST)
    result = await weather.get_weather(http, "Antwerp, Belgium", 2)
    assert geo.calls.last.request.url.params["name"] == "Antwerp"
    assert result["location"]["country"] == "Belgium"
    assert result["current"]["summary"] == "light rain"
    assert [d["summary"] for d in result["daily"]] == ["light rain", "overcast"]
    assert result["daily"][0]["precipitation_chance_pct"] == 80


@respx.mock
async def test_unknown_place(http):
    respx.get(weather.GEOCODE_URL).respond(json={})
    with pytest.raises(NotFound, match="couldn't find a place called 'Atlantis'"):
        await weather.get_weather(http, "Atlantis", 1)


@respx.mock
async def test_retries_once_then_unavailable(http):
    route = respx.get(weather.GEOCODE_URL).mock(side_effect=httpx.ConnectTimeout("slow"))
    with pytest.raises(Unavailable, match="did not respond"):
        await weather.get_weather(http, "Ghent", 1)
    assert route.call_count == 2


@respx.mock
async def test_5xx_is_retried(http):
    route = respx.get(weather.GEOCODE_URL).mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json={"results": [ANTWERP]})]
    )
    respx.get(weather.FORECAST_URL).respond(json=FORECAST)
    assert (await weather.get_weather(http, "Antwerp", 1))["location"]["name"] == "Antwerp"
    assert route.call_count == 2


@respx.mock
async def test_4xx_is_upstream_error(http):
    respx.get(weather.GEOCODE_URL).respond(json={"results": [ANTWERP]})
    respx.get(weather.FORECAST_URL).respond(400, json={"error": True, "reason": "bad"})
    with pytest.raises(UpstreamError, match="rejected"):
        await weather.get_weather(http, "Antwerp", 1)


@pytest.mark.parametrize("location", ["", "x", "<script>", "a" * 101, "Paris; DROP TABLE", ", Belgium"])
async def test_rejects_bad_locations(http, location):
    with pytest.raises(InvalidInput):
        await weather.get_weather(http, location, 1)


@pytest.mark.parametrize("days", [0, 8, -1])
async def test_rejects_bad_days(http, days):
    with pytest.raises(InvalidInput, match="Days must be between 1 and 7"):
        await weather.get_weather(http, "Ghent", days)


def test_parse_location_accepts_international_names():
    assert weather.parse_location("  São Paulo,  Brazil ") == ("São Paulo", "Brazil")
    assert weather.parse_location("Saint-Étienne") == ("Saint-Étienne", None)
    assert weather.parse_location("東京") == ("東京", None)


@respx.mock
async def test_uneven_daily_columns_are_an_upstream_error(http):
    respx.get(weather.GEOCODE_URL).respond(json={"results": [ANTWERP]})
    broken = FORECAST | {"daily": FORECAST["daily"] | {"temperature_2m_max": [7.0]}}
    respx.get(weather.FORECAST_URL).respond(json=broken)
    with pytest.raises(UpstreamError):
        await weather.get_weather(http, "Antwerp", 2)


@respx.mock
async def test_a_missing_daily_column_is_none_every_day(http):
    respx.get(weather.GEOCODE_URL).respond(json={"results": [ANTWERP]})
    daily = {k: v for k, v in FORECAST["daily"].items() if k != "precipitation_probability_max"}
    respx.get(weather.FORECAST_URL).respond(json=FORECAST | {"daily": daily})
    result = await weather.get_weather(http, "Antwerp", 2)
    assert [d["precipitation_chance_pct"] for d in result["daily"]] == [None, None]


@respx.mock
async def test_a_reply_that_is_not_json_is_an_upstream_error(http):
    respx.get(weather.GEOCODE_URL).respond(text="<html>maintenance</html>")
    with pytest.raises(UpstreamError):
        await weather.get_weather(http, "Antwerp", 2)
