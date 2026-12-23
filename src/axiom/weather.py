"""Open-Meteo geocoding and weather for a named place and local date."""

from __future__ import annotations

import math
import unicodedata
from datetime import UTC, date, datetime, timedelta
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
from fastmcp.exceptions import ToolError

from axiom.web_http import HTTP_TIMEOUT, request_json, text_prefix

_GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
_GEOCODE_ID = "https://geocoding-api.open-meteo.com/v1/get"
_FORECAST = "https://api.open-meteo.com/v1/forecast"
_SOURCE = "https://open-meteo.com/en/docs"
_FORECAST_DAYS = 16
_CURRENT = (
    "temperature_2m",
    "apparent_temperature",
    "relative_humidity_2m",
    "weather_code",
    "wind_speed_10m",
    "precipitation",
)
_DAILY = (
    "temperature_2m_min",
    "temperature_2m_max",
    "weather_code",
    "precipitation_probability_max",
    "precipitation_sum",
    "wind_speed_10m_max",
)
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_RELATIVE_DAYS = {"today": 0, "tomorrow": 1, "day after tomorrow": 2}
_CONDITIONS = {
    0: "Clear",
    1: "Mostly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Heavy drizzle",
    56: "Light freezing drizzle",
    57: "Heavy freezing drizzle",
    61: "Light rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Light snow",
    73: "Moderate snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light rain showers",
    81: "Moderate rain showers",
    82: "Heavy rain showers",
    85: "Light snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorms",
    96: "Thunderstorms with light hail",
    97: "Severe thunderstorms",
    99: "Thunderstorms with heavy hail",
}


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _forecast_date(value: str, today: date) -> date:
    if value in _RELATIVE_DAYS:
        return today + timedelta(days=_RELATIVE_DAYS[value])
    if value in _WEEKDAYS:
        days = (_WEEKDAYS.index(value) - today.weekday()) % 7
        return today + timedelta(days=days)
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value:
            raise ValueError
    except ValueError:
        raise ToolError("Use current, today, tomorrow, a weekday, or YYYY-MM-DD.") from None
    return day


def _number(value) -> bool:
    return type(value) is int or (isinstance(value, float) and math.isfinite(value))


def _place(raw) -> dict | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"].strip():
        return None
    lat, lon, zone = raw.get("latitude"), raw.get("longitude"), raw.get("timezone")
    if not (_number(lat) and -90 <= lat <= 90 and _number(lon) and -180 <= lon <= 180):
        return None
    if not isinstance(zone, str) or not zone or len(zone) > 100:
        return None
    country_code = raw.get("country_code")
    return {
        "location_id": raw["id"] if type(raw.get("id")) is int else None,
        "name": text_prefix(raw["name"], 160),
        "region": text_prefix(raw["admin1"], 160) if isinstance(raw.get("admin1"), str) else None,
        "country": text_prefix(raw["country"], 160)
        if isinstance(raw.get("country"), str)
        else None,
        "country_code": country_code
        if isinstance(country_code, str) and len(country_code) == 2
        else None,
        "latitude": lat,
        "longitude": lon,
        "timezone": zone,
    }


def _name_key(value: str) -> str:
    name = unicodedata.normalize("NFKD", value.casefold())
    name = "".join(char for char in name if not unicodedata.combining(char))
    return "bengaluru" if name == "bangalore" else name


def _places(payload: dict, location: str, country_code: str | None) -> list[dict]:
    items = payload.get("results", [])
    if not isinstance(items, list):
        raise ToolError("Open-Meteo returned an invalid location response.")
    matches = [place for item in items if (place := _place(item))]
    if items and not matches:
        raise ToolError("Open-Meteo returned location data without coordinates or a time zone.")
    if country_code:
        matches = [place for place in matches if place["country_code"] == country_code]
    if not matches:
        raise ToolError("No matching place. Try the city and region, or give the country code.")
    name = _name_key(location.partition(",")[0].strip())
    exact = [place for place in matches if _name_key(place["name"]) == name]
    distinct = {}
    for place in exact or matches:
        identity = place["location_id"] or (place["name"], place["latitude"], place["longitude"])
        distinct.setdefault(identity, place)
    return list(distinct.values())[:5]


def _reading(payload: dict, zone: ZoneInfo, day: date | None) -> tuple[dict, dict]:
    kind = "daily" if day else "current"
    data, units = payload.get(kind), payload.get(f"{kind}_units")
    if not isinstance(data, dict) or not isinstance(units, dict):
        raise ToolError("Open-Meteo did not return the requested weather data and units.")

    if day:
        days = data.get("time")
        if not isinstance(days, list) or day.isoformat() not in days:
            raise ToolError("Open-Meteo returned no forecast for the requested date.")
        index = days.index(day.isoformat())
        result = {"date": day.isoformat()}
        values = {
            field: series[index]
            for field in _DAILY
            if isinstance(series := data.get(field), list) and index < len(series)
        }
        required = ("temperature_2m_min", "temperature_2m_max")
    else:
        stamp = data.get("time")
        try:
            if type(stamp) is not int:
                raise ValueError
            local_time = datetime.fromtimestamp(stamp, zone).isoformat(timespec="seconds")
        except (ValueError, OverflowError, OSError):
            raise ToolError(
                "Open-Meteo returned an invalid current conditions timestamp."
            ) from None
        result = {"local_time": local_time}
        values = {field: data.get(field) for field in _CURRENT}
        required = ("temperature_2m",)

    measurements = {}
    reading_units = {}
    for field, value in values.items():
        unit = units.get(field)
        if _number(value) and isinstance(unit, str) and 0 < len(unit) <= 32:
            measurements[field] = value
            reading_units[field] = unit
    if not all(field in measurements for field in required):
        raise ToolError("Open-Meteo returned incomplete temperatures or units.")
    result.update(measurements)
    if condition := _CONDITIONS.get(measurements.get("weather_code")):
        result["condition"] = condition
    return result, reading_units


async def get_weather(
    location: str,
    when: str,
    country_code: str | None,
    units: Literal["metric", "imperial"],
    location_id: int | None,
) -> dict:
    location = " ".join(location.split())
    when = " ".join(when.lower().split())
    country_code = country_code.upper() if country_code else None
    async with aiohttp.ClientSession(timeout=HTTP_TIMEOUT) as session:
        if location_id is None:
            if len(location) < 2:
                raise ToolError("Provide a city or place name.")
            name, separator, qualifier = location.partition(",")
            if _name_key(name.strip()) == "bengaluru":
                location = "Bengaluru" + separator + qualifier
            lookup = {"name": location, "count": 10, "language": "en"}
            if country_code:
                lookup["countryCode"] = country_code
            geocoding = await request_json(session, "Open-Meteo", "GET", _GEOCODE, params=lookup)
            places = _places(geocoding, location, country_code)
            if len(places) > 1:
                return {"provider": "open-meteo", "query": location, "candidates": places}
            place = places[0]
        else:
            geocoding = await request_json(
                session,
                "Open-Meteo",
                "GET",
                _GEOCODE_ID,
                params={"id": location_id, "language": "en"},
            )
            place = _place(geocoding)
            if place is None or place["location_id"] != location_id:
                raise ToolError("Open-Meteo did not resolve the selected location ID.")
            if country_code and place["country_code"] != country_code:
                raise ToolError("The selected location ID is in a different country.")

        try:
            zone = ZoneInfo(place["timezone"])
        except (ValueError, ZoneInfoNotFoundError):
            raise ToolError(
                "Open-Meteo returned an unrecognized time zone for the place."
            ) from None
        local_today = _utc_now().astimezone(zone).date()
        day = None if when in {"current", "now"} else _forecast_date(when, local_today)
        parameters = {
            "latitude": place["latitude"],
            "longitude": place["longitude"],
            "timezone": zone.key,
        }
        if units == "imperial":
            parameters.update(
                temperature_unit="fahrenheit", wind_speed_unit="mph", precipitation_unit="inch"
            )
        if day is None:
            parameters.update(current=",".join(_CURRENT), timeformat="unixtime")
        else:
            if not 0 <= (day - local_today).days < _FORECAST_DAYS:
                raise ToolError("Choose a forecast date between today and the next 15 local days.")
            parameters.update(
                daily=",".join(_DAILY), start_date=day.isoformat(), end_date=day.isoformat()
            )
        forecast = await request_json(session, "Open-Meteo", "GET", _FORECAST, params=parameters)

    reading, reading_units = _reading(forecast, zone, day)
    return {
        "provider": "open-meteo",
        "source_url": _SOURCE,
        "retrieved_at": _utc_now().isoformat(timespec="seconds"),
        "location": place,
        "kind": "daily_forecast" if day else "modeled_current_conditions",
        "weather": reading,
        "units": reading_units,
    }
