from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from .providers import ProviderUnavailable, _get_json

LOCAL_TZ = timezone(timedelta(hours=8))
LOCATION = '上海 · 徐汇区（徐家汇附近网格）'
AIR_FIELDS = ('european_aqi', 'pm2_5', 'pm10', 'nitrogen_dioxide', 'ozone', 'sulphur_dioxide', 'carbon_monoxide')
WEATHER_FIELDS = ('temperature_2m', 'relative_humidity_2m', 'apparent_temperature', 'precipitation', 'rain', 'showers', 'snowfall', 'weather_code', 'cloud_cover', 'surface_pressure', 'wind_speed_10m', 'wind_direction_10m', 'wind_gusts_10m')
HOURLY_FIELDS = ('temperature_2m', 'precipitation_probability', 'precipitation', 'weather_code', 'wind_speed_10m')
DAILY_FIELDS = ('weather_code', 'temperature_2m_max', 'temperature_2m_min', 'precipitation_sum', 'precipitation_probability_max')


def weather_description(value):
    names = {
        0: '晴', 1: '大致晴朗', 2: '局部多云', 3: '阴', 45: '雾', 48: '雾凇',
        51: '小毛毛雨', 53: '中毛毛雨', 55: '大毛毛雨', 56: '小冻毛毛雨', 57: '大冻毛毛雨',
        61: '小雨', 63: '中雨', 65: '大雨', 66: '小冻雨', 67: '大冻雨',
        71: '小雪', 73: '中雪', 75: '大雪', 77: '雪粒', 80: '小阵雨', 81: '中阵雨',
        82: '强阵雨', 85: '小阵雪', 86: '大阵雪', 95: '雷暴', 96: '雷暴伴小冰雹', 99: '雷暴伴大冰雹',
    }
    try:
        numeric = float(value)
        return names.get(int(numeric), '未知天气代码') if math.isfinite(numeric) and numeric.is_integer() else '未知天气代码'
    except (TypeError, ValueError):
        return '未知天气代码'


def _number(value):
    try:
        number = float(value) if value is not None else None
        return number if number is None or math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _timestamp(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=LOCAL_TZ)).isoformat()
    except (TypeError, ValueError):
        return None


def _forecast(weather):
    now = datetime.now(timezone.utc)
    hourly = weather.get('hourly') or {}
    result = []
    for index, value in enumerate(hourly.get('time') or []):
        stamp = _timestamp(value)
        if not stamp:
            continue
        valid = datetime.fromisoformat(stamp).astimezone(timezone.utc)
        if valid < now - timedelta(hours=1) or valid > now + timedelta(hours=24):
            continue
        row = {'valid_at': stamp}
        for field in HOURLY_FIELDS:
            values = hourly.get(field) or []
            row[field] = _number(values[index]) if index < len(values) else None
        row['weather_description'] = weather_description(row['weather_code']) if row['weather_code'] is not None else None
        result.append(row)
    daily = weather.get('daily') or {}
    days = []
    for index, date in enumerate((daily.get('time') or [])[:3]):
        row = {'date': date}
        for field in DAILY_FIELDS:
            values = daily.get(field) or []
            row[field] = _number(values[index]) if index < len(values) else None
        row['weather_description'] = weather_description(row['weather_code']) if row['weather_code'] is not None else None
        days.append(row)
    return {'hourly': result, 'daily': days} if result or days else None


def fetch_city_data() -> dict:
    params = {'latitude': 31.1883, 'longitude': 121.4365, 'timezone': 'Asia/Shanghai'}
    result = {'live': False, 'air_live': False, 'weather_live': False}
    try:
        air = _get_json('https://air-quality-api.open-meteo.com/v1/air-quality?' + urlencode({**params, 'current': ','.join(AIR_FIELDS)}))
        current = air.get('current') or {}
        if _number(current.get('european_aqi')) is None or not _timestamp(current.get('time')):
            raise ProviderUnavailable('missing AQI or time')
        result.update({field: _number(current.get(field)) for field in AIR_FIELDS})
        result.update(air_live=True, air_observed_at=_timestamp(current.get('time')), air_interval_seconds=_number(current.get('interval')))
    except (ProviderUnavailable, TypeError, ValueError):
        pass
    try:
        weather_params = {**params, 'current': ','.join(WEATHER_FIELDS), 'hourly': ','.join(HOURLY_FIELDS),
                          'daily': ','.join(DAILY_FIELDS), 'forecast_days': 3, 'wind_speed_unit': 'ms'}
        weather = _get_json('https://api.open-meteo.com/v1/forecast?' + urlencode(weather_params))
        current = weather.get('current') or {}
        if not current or not _timestamp(current.get('time')):
            raise ProviderUnavailable('missing current weather')
        result.update({field: _number(current.get(field)) for field in WEATHER_FIELDS})
        result.update(weather_live=True, weather_observed_at=_timestamp(current.get('time')), weather_interval_seconds=_number(current.get('interval')), forecast=_forecast(weather))
    except (ProviderUnavailable, TypeError, ValueError):
        pass
    result['live'] = result['air_live'] or result['weather_live']
    if not result['live']:
        raise ProviderUnavailable('空气和天气数据源均不可用')
    return result
