"""Weather lookup with Open-Meteo (free, no API key): geocode a place, then fetch its forecast.

Pure logic with an injected httpx client, so tests mock the HTTP layer and the
MCP server stays a thin wrapper.
"""

import re
from dataclasses import asdict, dataclass

import httpx

from common.errors import InvalidInput, NotFound, Unavailable, UpstreamError
from common.validation import bounded_int, clean_text

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
TIMEOUT = httpx.Timeout(5.0, connect=3.0)
MAX_LOCATION_CHARS = 100
MAX_DAYS = 7
GEOCODE_CANDIDATES = 10
UNREADABLE = "The weather service sent a reply I couldn't read. Please try again in a minute."

# Letters in any script, digits, spaces and the punctuation place names use.
_LOCATION_CHARS = re.compile(r"^[\w\s,.'’()\-]+$")

CURRENT_FIELDS = "temperature_2m,apparent_temperature,relative_humidity_2m,precipitation,weather_code,wind_speed_10m"
DAILY_FIELDS = (
    "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
    "precipitation_probability_max,wind_speed_10m_max"
)

# WMO weather interpretation codes, as used by Open-Meteo.
WMO_CODES = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "freezing fog",
    51: "light drizzle", 53: "drizzle", 55: "dense drizzle", 56: "light freezing drizzle", 57: "freezing drizzle",
    61: "light rain", 63: "rain", 65: "heavy rain", 66: "light freezing rain", 67: "freezing rain",
    71: "light snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light rain showers",
    81: "rain showers", 82: "violent rain showers", 85: "light snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with light hail", 99: "thunderstorm with heavy hail",
}  # fmt: skip


@dataclass(frozen=True)
class Place:
    name: str
    region: str | None
    country: str | None
    latitude: float
    longitude: float


def describe_code(code: int | None) -> str:
    return WMO_CODES.get(code, "unknown") if code is not None else "unknown"


def parse_location(value: object) -> tuple[str, str | None]:
    """Validate the user's location and split it into a name and an optional qualifier ("Paris, Texas")."""
    text = clean_text(value, field="Location", max_len=MAX_LOCATION_CHARS, min_len=2, multiline=False)
    if not _LOCATION_CHARS.match(text):
        raise InvalidInput("Location may only contain letters, digits, spaces and , . ' ( ) -")
    name, _, qualifier = (part.strip() for part in text.partition(","))
    if len(name) < 2:
        raise InvalidInput("Location needs a place name of at least 2 characters.")
    return name, qualifier or None


async def get_json(http: httpx.AsyncClient, url: str, params: dict) -> dict:
    """GET with one retry on transport errors and 5xx (the call is idempotent)."""
    for attempt in (1, 2):
        try:
            response = await http.get(url, params=params, timeout=TIMEOUT)
        except httpx.TransportError as exc:
            if attempt == 2:
                raise Unavailable("The weather service did not respond. Please try again in a minute.") from exc
            continue
        if response.status_code < 500 or attempt == 2:
            return _json_or_raise(response)
    raise AssertionError("unreachable")  # pragma: no cover


def _json_or_raise(response: httpx.Response) -> dict:
    if response.status_code >= 500:
        raise Unavailable("The weather service is having problems. Please try again in a minute.")
    if response.status_code >= 400:
        raise UpstreamError("The weather service rejected the request.", detail=response.text[:200])
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise UpstreamError(UNREADABLE, detail=response.text[:200])
    return data


def pick_place(results: list[dict], qualifier: str | None) -> dict | None:
    """The first result whose country or region starts with the qualifier, else the first result."""
    if qualifier:
        q = qualifier.lower()
        for result in results:
            fields = (result.get(k) or "" for k in ("country", "country_code", "admin1", "admin2"))
            if any(f.lower().startswith(q) for f in fields):
                return result
    return results[0] if results else None


async def geocode(http: httpx.AsyncClient, location: str) -> Place:
    name, qualifier = parse_location(location)
    params = {"name": name, "count": GEOCODE_CANDIDATES, "language": "en", "format": "json"}
    found = pick_place((await get_json(http, GEOCODE_URL, params)).get("results") or [], qualifier)
    if found is None:
        raise NotFound(f"I couldn't find a place called '{name}'. Check the spelling or add the country.")
    return Place(found["name"], found.get("admin1"), found.get("country"), found["latitude"], found["longitude"])


_DAILY_COLUMNS = {
    "code": "weather_code", "max_c": "temperature_2m_max", "min_c": "temperature_2m_min",
    "precipitation_mm": "precipitation_sum", "precipitation_chance_pct": "precipitation_probability_max",
    "wind_max_kmh": "wind_speed_10m_max",
}  # fmt: skip


def _daily_rows(daily: dict) -> list[dict]:
    """One row per day. A missing column is None on every day; a column of another length is an unusable reply."""
    dates = daily.get("time") or []
    columns = {out: daily.get(src) or [None] * len(dates) for out, src in _DAILY_COLUMNS.items()}
    if not isinstance(dates, list) or any(not isinstance(c, list) or len(c) != len(dates) for c in columns.values()):
        raise UpstreamError(UNREADABLE, detail="daily columns of different lengths")
    codes = columns.pop("code")
    return [
        {"date": day, "summary": describe_code(codes[i])} | {out: column[i] for out, column in columns.items()}
        for i, day in enumerate(dates)
    ]


async def get_weather(http: httpx.AsyncClient, location: str, days: int) -> dict:
    """Current conditions plus a daily forecast for `days` days (1-7), in metric units."""
    days = bounded_int(days, field="Days", lo=1, hi=MAX_DAYS)
    place = await geocode(http, location)
    params = {
        "latitude": place.latitude, "longitude": place.longitude, "current": CURRENT_FIELDS,
        "daily": DAILY_FIELDS, "forecast_days": days, "timezone": "auto",
    }  # fmt: skip
    data = await get_json(http, FORECAST_URL, params)
    current = data.get("current") or {}
    return {
        "location": asdict(place) | {"timezone": data.get("timezone")},
        "current": {
            "time": current.get("time"),
            "summary": describe_code(current.get("weather_code")),
            "temperature_c": current.get("temperature_2m"),
            "feels_like_c": current.get("apparent_temperature"),
            "humidity_pct": current.get("relative_humidity_2m"),
            "precipitation_mm": current.get("precipitation"),
            "wind_kmh": current.get("wind_speed_10m"),
        },
        "daily": _daily_rows(data.get("daily") or {}),
        "source": "Open-Meteo.com",
    }
