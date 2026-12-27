from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .providers import ProviderUnavailable, _get_json

LOCAL_TZ = timezone(timedelta(hours=8))
LOCATION = '上海 · 徐汇区（徐家汇附近网格）'
SHANGHAI_AIR_URL = 'https://link.sthj.sh.gov.cn/aqi/subarea/subarea.jsp'
AIR_FIELDS = ('european_aqi', 'pm2_5', 'pm10', 'nitrogen_dioxide', 'ozone', 'sulphur_dioxide', 'carbon_monoxide')
WEATHER_FIELDS = ('temperature_2m', 'relative_humidity_2m', 'apparent_temperature', 'precipitation', 'rain', 'showers', 'snowfall', 'weather_code', 'cloud_cover', 'surface_pressure', 'wind_speed_10m', 'wind_direction_10m', 'wind_gusts_10m')
HOURLY_FIELDS = ('temperature_2m', 'precipitation_probability', 'precipitation', 'weather_code', 'wind_speed_10m')
DAILY_FIELDS = ('weather_code', 'temperature_2m_max', 'temperature_2m_min', 'precipitation_sum', 'precipitation_probability_max')


def china_aqi_category(value: int) -> str:
    if not 0 <= value <= 500:
        raise ValueError('invalid Shanghai air quality index')
    for limit, label in ((50, '优'), (100, '良'), (150, '轻度污染'), (200, '中度污染'), (300, '重度污染')):
        if value <= limit:
            return label
    return '严重污染'


def parse_shanghai_air(page: str, now: datetime) -> dict:
    for title in re.findall(r'data-original-title="([^"]*)"', page):
        fields = re.sub(r'<[^>]+>', ' ', unescape(title))
        match = re.search(
            r'徐汇区\s+(\d{1,2})月(\d{1,2})日\s+(\d{2}):(\d{2})\s+'
            r'实时指数\s+质量评价\s+首要污染物\s+(\d{1,3})\s+(优|良|[轻中重]度污染|严重污染)(?=\s|$)',
            fields,
        )
        if match is None:
            continue
        month, day, hour, minute, value = map(int, match.groups()[:5])
        if china_aqi_category(value) != match[6]:
            raise ValueError('Shanghai air quality category does not match the published index')
        latest_allowed = now.astimezone(LOCAL_TZ) + timedelta(minutes=5)
        year = latest_allowed.year - int(month > latest_allowed.month)
        observed = datetime(year, month, day, hour, minute, tzinfo=LOCAL_TZ)
        if observed > latest_allowed or latest_allowed - observed > timedelta(days=1):
            raise ValueError('invalid Shanghai air quality report time')
        return {'china_aqi': value, 'shanghai_air_observed_at': observed.isoformat()}
    raise ValueError('Shanghai Xuhui air quality report is missing')


def fetch_shanghai_air() -> dict:
    request = Request(SHANGHAI_AIR_URL, headers={'User-Agent': 'Mozilla/5.0', 'Accept': 'text/html'})
    with urlopen(request, timeout=6) as response:
        page = response.read().decode('utf-8')
    return parse_shanghai_air(page, datetime.now(LOCAL_TZ))


def european_aqi_description(value: float) -> str:
    # https://open-meteo.com/en/docs/air-quality-api#european-air-quality-index
    bands = ((20, '良好'), (40, '尚可'), (60, '一般'), (80, '较差'), (100, '很差'))
    return next((label for upper, label in bands if value <= upper), '极差')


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
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return (parsed if parsed.tzinfo else parsed.replace(tzinfo=LOCAL_TZ)).isoformat()
    except (TypeError, ValueError):
        return None


def _forecast(weather):
    now = datetime.now(timezone.utc)
    today = now.astimezone(LOCAL_TZ).date().isoformat()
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
        if any(row[field] is not None for field in HOURLY_FIELDS):
            result.append(row)
    daily = weather.get('daily') or {}
    days = []
    for index, date in enumerate((daily.get('time') or [])[:3]):
        if not isinstance(date, str) or date < today:
            continue
        row = {'date': date}
        for field in DAILY_FIELDS:
            values = daily.get(field) or []
            row[field] = _number(values[index]) if index < len(values) else None
        row['weather_description'] = weather_description(row['weather_code']) if row['weather_code'] is not None else None
        if any(row[field] is not None for field in DAILY_FIELDS):
            days.append(row)
    return {'hourly': result, 'daily': days} if result or days else None


def fetch_city_data(include_air: bool = True, include_weather: bool = True, include_shanghai_air: bool = False) -> dict:
    params = {'latitude': 31.1883, 'longitude': 121.4365, 'timezone': 'Asia/Shanghai'}
    result = {'live': False, 'air_live': False, 'weather_live': False, 'shanghai_air_live': False}
    if include_shanghai_air:
        try:
            result.update(fetch_shanghai_air(), shanghai_air_live=True)
        except (OSError, ValueError):
            pass
    if include_air:
        try:
            air = _get_json('https://air-quality-api.open-meteo.com/v1/air-quality?' + urlencode({**params, 'current': ','.join(AIR_FIELDS)}))
            current = air.get('current')
            if not isinstance(current, dict):
                raise ProviderUnavailable('invalid air-quality response')
            if _number(current.get('european_aqi')) is None or not _timestamp(current.get('time')):
                raise ProviderUnavailable('missing AQI or time')
            result.update({field: _number(current.get(field)) for field in AIR_FIELDS})
            result.update(air_live=True, air_observed_at=_timestamp(current.get('time')), air_interval_seconds=_number(current.get('interval')))
        except (ProviderUnavailable, TypeError, ValueError):
            pass
    if include_weather:
        try:
            weather_params = {**params, 'current': ','.join(WEATHER_FIELDS), 'hourly': ','.join(HOURLY_FIELDS),
                              'daily': ','.join(DAILY_FIELDS), 'forecast_days': 3, 'wind_speed_unit': 'ms'}
            weather = _get_json('https://api.open-meteo.com/v1/forecast?' + urlencode(weather_params))
            forecast = _forecast(weather)
            current = weather.get('current')
            if not isinstance(current, dict):
                current = {}
            observed_at = _timestamp(current.get('time'))
            values = {field: _number(current.get(field)) for field in WEATHER_FIELDS}
            if observed_at and any(value is not None for value in values.values()):
                result.update(values, weather_live=True, weather_observed_at=observed_at,
                              weather_interval_seconds=_number(current.get('interval')))
            if forecast:
                result['forecast'] = forecast
        except (ProviderUnavailable, TypeError, ValueError):
            pass
    result['live'] = result['air_live'] or result['weather_live'] or result['shanghai_air_live'] or bool(result.get('forecast'))
    if not result['live']:
        raise ProviderUnavailable('空气和天气数据源均不可用')
    return result
