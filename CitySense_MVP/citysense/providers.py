from __future__ import annotations

import json
import math
from datetime import datetime
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


class ProviderUnavailable(Exception):
    pass


def _get_json(url: str, timeout: float = 8, *, bearer_token: str = "") -> dict:
    request = Request(url, headers={"User-Agent": "CitySense-MVP/1.0", "Accept": "application/json"})
    if bearer_token:
        request.add_unredirected_header("Authorization", f"Bearer {bearer_token}")
    try:
        with urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError) as exc:
        raise ProviderUnavailable(str(exc)) from exc
    if not isinstance(data, dict):
        raise ProviderUnavailable("Expected a JSON object from the provider")
    return data


def fetch_open_meteo() -> dict:
    """Fetch Shanghai AQI and weather; callers decide how to mark fallback data."""
    params = {
        "latitude": 31.2304,
        "longitude": 121.4737,
        "current": "european_aqi,pm2_5",
        "timezone": "Asia/Shanghai",
    }
    air = _get_json("https://air-quality-api.open-meteo.com/v1/air-quality?" + urlencode(params))
    weather_params = {
        "latitude": 31.2304,
        "longitude": 121.4737,
        "current": "temperature_2m,wind_speed_10m,weather_code",
        "timezone": "Asia/Shanghai",
    }
    weather = _get_json("https://api.open-meteo.com/v1/forecast?" + urlencode(weather_params))
    air_current = air.get("current") or {}
    weather_current = weather.get("current") or {}
    def optional_float(value):
        number = float(value) if value is not None else None
        return number if number is None or math.isfinite(number) else None

    aqi = optional_float(air_current.get("european_aqi"))
    if aqi is None:
        raise ProviderUnavailable("AQI value missing in provider response")

    observed_at = air_current.get("time") or weather_current.get("time")
    if observed_at:
        parsed_time = datetime.fromisoformat(observed_at)
        if parsed_time.tzinfo is None:
            parsed_time = parsed_time.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        observed_at = parsed_time.isoformat()

    return {
        "live": True,
        "observed_at": observed_at,
        "european_aqi": aqi,
        "pm2_5": optional_float(air_current.get("pm2_5")),
        "temperature_2m": optional_float(weather_current.get("temperature_2m")),
        "wind_speed_10m": optional_float(weather_current.get("wind_speed_10m")),
        "weather_code": optional_float(weather_current.get("weather_code")),
    }


def fallback_observations() -> dict:
    return {
        "live": False,
        "european_aqi": 86.0,
        "pm2_5": 28.4,
        "temperature_2m": 21.4,
        "wind_speed_10m": 2.6,
        "weather_code": 2.0,
    }
