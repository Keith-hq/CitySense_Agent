from __future__ import annotations

import os
import re
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import BoundedSemaphore, Lock
from time import monotonic, sleep
from urllib.parse import urlencode, urlsplit

from .city_data import LOCAL_TZ, fetch_city_data, weather_description
from .mock_data import COURSE_BUS_DEFAULT_STOP, course_bus_arrivals, course_facility_snapshot, course_trip_options, course_weather_and_air
from .providers import ProviderUnavailable, _get_json


AMAP_API = "https://restapi.amap.com"
XUJIAHUI_CENTER = "121.437,31.194"
XUJIAHUI_RADIUS = 1800
ROAD_STATUS = {"1": "畅通", "2": "通行较慢", "3": "拥堵"}
AMAP_LOCATION = re.compile(r"\d{2,3}\.\d{1,6},\d{2}\.\d{1,6}")
FACILITY_UNITS = {"parking": "个车位", "charging": "个充电位", "library": "个座位", "sports": "个场地", "service": "个名额"}
FACILITY_TOPICS = {
    "parking": ("停车", "车位"),
    "charging": ("充电桩", "充电站", "充电位"),
    "library": ("图书馆", "阅览室", "座位"),
    "sports": ("球场", "场馆", "体育馆", "体育公园", "万体汇", "健身", "游泳", "羽毛球", "乒乓球", "网球", "篮球", "足球", "壁球"),
    "service": ("服务站", "服务点", "服务中心", "办事", "窗口"),
}
FACILITY_NAME_ENDINGS = (
    "停车场", "停车库", "充电站", "充电桩", "图书馆", "阅览室",
    "体育馆", "体育场", "体育公园", "场馆", "球场", "游泳馆", "服务站", "服务中心", "服务点",
    "停车位", "车位", "充电位", "座位", "场地", "窗口",
)
FACILITY_TARGET = re.compile("|".join(FACILITY_NAME_ENDINGS))
FACILITY_QUERY_PREFIX = re.compile(
    r"^(?:(?:请问|帮我查一下|帮我查|查询|查一下|查|想知道|想去|去|在|上海市|上海|徐汇区|徐汇|徐家汇|漕河泾|"
    r"这附近|这里|附近|周边|这边|有哪些|有没有|有什么|是否有|有多少|有几个|还有|还剩|剩余|"
    r"现在|当前|多少|几个|有|哪个|哪些|公共|室内|室外|的)|[：:\s])+"
)
TRANSIT_LINE = re.compile(r"(?<![a-z\d])(?:m\d{1,2}线|\d{1,4}(?:号线|路|线))", re.IGNORECASE)
MAX_FACILITY_AGE = timedelta(minutes=10)
MAX_WEATHER_AGE = timedelta(minutes=45)
MAX_ARRIVAL_AGE = timedelta(minutes=2)


def facility_kinds(question: str) -> set[str]:
    return {kind for kind, terms in FACILITY_TOPICS.items() if any(term in question for term in terms)}


def requested_facility(question: str) -> bool:
    if any(name in question for name in ("徐家汇体育公园", "万体汇")):
        return True
    for part in re.split(r"[，、。；？！,.!?;]|以及|或者|和", question):
        target = FACILITY_TARGET.search(part)
        if not target:
            continue
        name = FACILITY_QUERY_PREFIX.sub("", part[:target.start()]).strip()
        if len(name) >= 2 and name not in {"体育", "羽毛球", "乒乓球", "网球", "篮球", "足球", "壁球", "游泳", "公共体育", "社区"}:
            return True
    return False


def transit_line_code(name: str) -> str:
    return re.sub(r"\s+", "", name).casefold().replace("号线", "线")


def road_name(question: str) -> str | None:
    text = question.strip().rstrip("？?。！!")
    text = re.sub(r"^(?:(?:帮我|请问|查询|查一下|查|上海市|上海|徐汇区|路况)[：:\s]*)+", "", text)
    match = re.fullmatch(
        r"([\u4e00-\u9fff0-9]{1,20}?(?:大道|高架路?|隧道|大桥|路|街))"
        r"(?:\s*(?:的?(?:实时)?路况(?:怎么样|如何)?|(?:现在)?(?:堵(?:车)?吗|拥堵吗|堵不堵)|通行情况))?",
        text,
    )
    return match[1] if match else None


def _amap_response(path: str, key: str, *, version: str = "v3", **params) -> dict:
    try:
        query = urlencode({**params, "key": key})
        data = _get_json(f"{AMAP_API}/{version}/{path}?{query}", timeout=5)
    except ProviderUnavailable:
        return {}
    return data if str(data.get("status")) == "1" else {}


ROUTE_ENDPOINTS = {"drive": "driving", "walk": "walking", "cycle": "bicycling", "transit": "transit/integrated"}
COURSE_EMISSION_G_PER_KM = {"drive": 180, "transit": 45, "walk": 0, "cycle": 0}


def _route_place(key: str, name: str) -> dict | None:
    params = {"keywords": name, "region": "310000", "city_limit": "true", "page_size": 5}
    data = _amap_response("place/text", key, version="v5", **params)
    if not data:
        sleep(1)
        data = _amap_response("place/text", key, version="v5", **params)
    rows = data.get("pois")
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not str(row.get("adcode", "")).startswith("310"):
            continue
        location = row.get("location")
        title = row.get("name")
        if not isinstance(location, str) or not AMAP_LOCATION.fullmatch(location):
            continue
        if isinstance(title, str) and title:
            return {"name": title, "location": location}
    return None


def _nearby_parking(key: str) -> list[dict]:
    data = _amap_response(
        "place/around", key, version="v5", location=XUJIAHUI_CENTER, radius=XUJIAHUI_RADIUS,
        types="150904", region="310104", page_size=10, sortrule="distance",
    )
    rows = data.get("pois")
    places = []
    locations = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or str(row.get("adcode")) != "310104":
            continue
        name, location, address = (row.get(field) for field in ("name", "location", "address"))
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(location, str) or not AMAP_LOCATION.fullmatch(location) or location in locations:
            continue
        locations.add(location)
        places.append({
            "name": name.strip()[:100], "address": address.strip()[:160] if isinstance(address, str) else "",
            "location": location,
        })
        if len(places) == 5:
            break
    return places


def _route_options(data: dict, mode: str) -> list[dict]:
    route = data.get("route")
    rows = route.get("transits" if mode == "transit" else "paths") if isinstance(route, dict) else None
    options = []
    seen = set()
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        cost = row.get("cost")
        try:
            duration = int(cost["duration"] if isinstance(cost, dict) else row["duration"])
            distance = int(row["distance"])
        except (KeyError, TypeError, ValueError):
            continue
        if duration <= 0 or distance <= 0:
            continue
        steps = []
        if mode == "transit":
            for segment in row.get("segments") or []:
                if not isinstance(segment, dict):
                    continue
                bus = segment.get("bus")
                lines = bus.get("buslines") if isinstance(bus, dict) else None
                if isinstance(lines, list) and lines and isinstance(lines[0], dict) and isinstance(lines[0].get("name"), str):
                    line = lines[0]
                    departure, arrival = (line.get(kind) for kind in ("departure_stop", "arrival_stop"))
                    if isinstance(departure, dict) and isinstance(arrival, dict) and departure.get("name") and arrival.get("name"):
                        steps.append(f"{line['name']} · {departure['name']} → {arrival['name']}")
                    else:
                        steps.append(line["name"])
        else:
            steps = list(dict.fromkeys(
                step["road_name"] for step in row.get("steps") or []
                if isinstance(step, dict) and isinstance(step.get("road_name"), str) and step["road_name"]
            ))[:6]
        signature = (duration, distance, tuple(steps))
        if signature in seen:
            continue
        seen.add(signature)
        options.append({"duration_minutes": (duration + 59) // 60, "distance_meters": distance, "via": steps})
        if len(options) == 3:
            break
    return options


def _traffic_info(key: str, road: str | None) -> dict:
    if road:
        data = _amap_response("traffic/status/road", key, name=road, adcode="310000", level=5, extensions="base")
    else:
        data = _amap_response("traffic/status/circle", key, location=XUJIAHUI_CENTER, radius=XUJIAHUI_RADIUS, level=5, extensions="all")
    traffic = data.get("trafficinfo")
    return traffic if isinstance(traffic, dict) else {}


def _traffic_summary(traffic: dict, road: str | None, checked_at: datetime) -> tuple[list[str], bool]:
    evaluation = traffic.get("evaluation")
    status = ROAD_STATUS.get(str(evaluation.get("status"))) if isinstance(evaluation, dict) else None
    if road:
        if not status:
            return [f"{road}暂时查不到实时路况。"], False
        return [f"上海 · {road} · {status} · {checked_at:%H:%M} 查询"], True
    road_states = {}
    roads = traffic.get("roads")
    for row in roads if isinstance(roads, list) else []:
        if not isinstance(row, dict):
            continue
        name, state = row.get("name"), str(row.get("status"))
        if isinstance(name, str) and name.strip() and state in ROAD_STATUS:
            road_states[name] = max(state, road_states.get(name, "1"))
    if not status and not road_states:
        return ["徐家汇周边的实时路况暂未更新。"], False
    heading = f"徐家汇周边路况 · {checked_at:%H:%M} 查询"
    if status:
        heading += f" · 整体{status}"
    lines = [heading]
    for name, state in sorted(road_states.items(), key=lambda row: row[1], reverse=True)[:8]:
        lines.append(f"{name} · 有路段{ROAD_STATUS[state]}")
    return lines, True


def _weather_reading(key: str, now: datetime) -> dict | None:
    data = _amap_response("weather/weatherInfo", key, city="310104", extensions="base")
    lives = data.get("lives")
    if not isinstance(lives, list):
        return None
    for row in lives:
        if not isinstance(row, dict) or str(row.get("adcode")) != "310104":
            continue
        try:
            published_at = datetime.fromisoformat(row["reporttime"]).replace(tzinfo=LOCAL_TZ)
            temperature = float(row["temperature"])
        except (ValueError, TypeError, KeyError):
            continue
        condition = row.get("weather")
        if (-timedelta(minutes=2) <= now - published_at <= MAX_WEATHER_AGE
                and -100 <= temperature <= 70 and isinstance(condition, str) and condition.strip()):
            return {"temperature": temperature, "description": condition, "observed_at": published_at.isoformat()}
    return None


def _feed_time(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return instant.astimezone(LOCAL_TZ) if instant.tzinfo else None
    except (ValueError, OverflowError):
        return None


def _feed_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and bool(parts.hostname) and not (parts.username or parts.password)
    except ValueError:
        return False


def _facility_readings(data: dict, now: datetime) -> list[dict]:
    rows = data.get("facilities")
    if not isinstance(rows, list):
        raise ProviderUnavailable("missing facilities list")
    latest = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("district") != "徐汇区":
            continue
        name, kind, available = row.get("name"), row.get("kind"), row.get("available")
        if not isinstance(name, str) or not name.strip() or len(name) > 100:
            continue
        if not isinstance(kind, str) or kind not in FACILITY_UNITS or type(available) is not int or available < 0:
            continue
        reported_at = _feed_time(row.get("updated_at"))
        if not reported_at or not -timedelta(minutes=1) <= now - reported_at <= MAX_FACILITY_AGE:
            continue
        name = name.strip()
        entry = {"name": name, "kind": kind, "available": available, "updated_at": reported_at}
        if type(row.get("is_open")) is bool:
            entry["is_open"] = row["is_open"]
        hours = row.get("opening_hours")
        if isinstance(hours, str) and 1 <= len(hours) <= 48:
            entry["opening_hours"] = hours
        start = end = None
        if "slot_start" in row or "slot_end" in row:
            start, end = _feed_time(row.get("slot_start")), _feed_time(row.get("slot_end"))
            if kind != "sports" or not start or not end or not now <= start < end <= now + timedelta(days=2):
                continue
            entry.update(slot_start=start, slot_end=end)
        key = (kind, name, start, end)
        previous = latest.get(key)
        if not previous or previous["updated_at"] <= entry["updated_at"]:
            latest[key] = entry
    return list(latest.values())


def _arrival_readings(data: dict, now: datetime) -> list[dict]:
    rows = data.get("arrivals")
    if not isinstance(rows, list):
        raise ProviderUnavailable("missing arrivals list")
    latest = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("district") != "徐汇区":
            continue
        labels = [row.get(key) for key in ("line", "stop", "direction")]
        if not all(isinstance(label, str) and 1 <= len(label.strip()) <= 80 for label in labels):
            continue
        observed = _feed_time(row.get("updated_at"))
        arrival = _feed_time(row.get("arrival_at"))
        if not observed or not arrival or not -timedelta(seconds=15) <= now - observed <= MAX_ARRIVAL_AGE:
            continue
        if not now <= arrival <= now + timedelta(hours=1) or arrival < observed:
            continue
        line, stop, direction = (label.strip() for label in labels)
        key = (line, stop, direction, arrival)
        if key not in latest or latest[key]["updated_at"] < observed:
            latest[key] = {"line": line, "stop": stop, "direction": direction, "arrival_at": arrival, "updated_at": observed}
    return list(latest.values())


class LiveCityServices:
    def __init__(self):
        self.amap_key = os.environ.get("CITYSENSE_AMAP_KEY", "").strip()
        self.facility_url = os.environ.get("CITYSENSE_FACILITY_FEED_URL", "").strip()
        self.facility_token = os.environ.get("CITYSENSE_FACILITY_FEED_TOKEN", "").strip()
        self.transit_url = os.environ.get("CITYSENSE_TRANSIT_FEED_URL", "").strip()
        self.transit_token = os.environ.get("CITYSENSE_TRANSIT_FEED_TOKEN", "").strip()
        self._traffic_lock = Lock()
        self._weather_lock = Lock()
        self._model_weather_lock = Lock()
        self._facility_lock = Lock()
        self._transit_lock = Lock()
        self._parking_lock = Lock()
        self._route_slots = BoundedSemaphore(2)
        self._road_cache = OrderedDict()
        self._weather_cache = (0.0, None)
        self._model_weather_cache = (0.0, None, {})
        self._parking_cache = (0.0, [])
        self._facilities = []
        self._next_facility_fetch = 0.0
        self._transit_cache = (0.0, [])

    def trip(self, origin: str, destination: str, mode: str, *, service_stub: bool = False) -> dict:
        if self.amap_key:
            if not self._route_slots.acquire(blocking=False):
                return {"status": "busy", "message": "路线查询正在处理其他请求，请稍后再试。"}
            try:
                result = self._request_trip(origin, destination, mode)
            finally:
                self._route_slots.release()
        else:
            result = {"status": "unavailable", "message": "暂未收到地图路线服务。"}
        if service_stub and result["status"] in {"unavailable", "location_unavailable"}:
            options = course_trip_options(origin, destination, mode)
            if options:
                result = {
                    "status": "ok", "source": "CitySense", "origin": origin, "destination": destination,
                    "checked_at": datetime.now(LOCAL_TZ).isoformat(), "options": options, "simulated": True,
                }
        if service_stub and result["status"] == "ok":
            factor = COURSE_EMISSION_G_PER_KM[mode]
            for option in result["options"]:
                option["emissions_g_estimate"] = round(option["distance_meters"] * factor / 1000)
        return result

    def _request_trip(self, origin: str, destination: str, mode: str) -> dict:
        with ThreadPoolExecutor(max_workers=2) as workers:
            places = list(workers.map(lambda name: _route_place(self.amap_key, name), (origin, destination)))
        if not all(places):
            return {"status": "location_unavailable", "message": "至少一个地点暂时无法匹配。可试试填写上海的地铁站或公共场馆全名。"}
        start, end = places
        if start["location"] == end["location"]:
            return {"status": "same_location", "message": "两个名称匹配到了同一地点，请核对起点和终点。"}
        params = {"origin": start["location"], "destination": end["location"], "show_fields": "cost"}
        if mode == "transit":
            params.update(city1="021", city2="021", AlternativeRoute=3)
        data = _amap_response(f"direction/{ROUTE_ENDPOINTS[mode]}", self.amap_key, version="v5", **params)
        options = _route_options(data, mode)
        return {
            "status": "ok" if options else "unavailable",
            "message": "" if options else "高德暂未返回这种方式的可用路线，可更换出行方式。",
            "source": "高德地图",
            "origin": start["name"],
            "destination": end["name"],
            "checked_at": datetime.now(LOCAL_TZ).isoformat(),
            "options": options,
        }

    def traffic_observation(self) -> dict | None:
        if not self.amap_key:
            return None
        with self._traffic_lock:
            traffic = _traffic_info(self.amap_key, None)
            now = datetime.now(LOCAL_TZ)
            self._road_cache[None] = (monotonic() + 120, _traffic_summary(traffic, None, now))
        rows = traffic.get("roads")
        states = [
            str(row["status"]) for row in rows
            if isinstance(row, dict) and str(row.get("status")) in ROAD_STATUS
        ] if isinstance(rows, list) else []
        if not states:
            return None
        return {"value": round(sum(state != "1" for state in states) * 100 / len(states), 1),
                "observed_at": now.astimezone(timezone.utc).isoformat(timespec="seconds")}

    def traffic_lines(self, question: str) -> tuple[list[str], bool]:
        if not self.amap_key:
            return ["市民端暂未收到实时路况，可到地图上查看。"], False
        road = road_name(question)
        with self._traffic_lock:
            expires, lines = self._road_cache.get(road, (0, None))
            if expires <= monotonic():
                data = _traffic_info(self.amap_key, road)
                lines = _traffic_summary(data, road, datetime.now(LOCAL_TZ))
                self._road_cache[road] = (monotonic() + 120, lines)
            self._road_cache.move_to_end(road)
            if len(self._road_cache) > 128:
                self._road_cache.popitem(last=False)
            return lines

    def current_weather(self) -> dict | None:
        if not self.amap_key:
            return None
        with self._weather_lock:
            expires, weather = self._weather_cache
            if expires <= monotonic():
                weather = _weather_reading(self.amap_key, datetime.now(LOCAL_TZ))
                self._weather_cache = (monotonic() + 120, weather)
            if weather and datetime.now(LOCAL_TZ) - datetime.fromisoformat(weather["observed_at"]) <= MAX_WEATHER_AGE:
                return weather
            return None

    def citizen_weather(self, *, model_enabled: bool, course_mode: bool,
                        include_current: bool = True, include_forecast: bool = True) -> dict:
        weather = self.current_weather() if include_current else None
        forecast = None
        if model_enabled and (include_forecast or (include_current and weather is None)):
            with self._model_weather_lock:
                expires, fetched_at, data = self._model_weather_cache
                if expires <= monotonic():
                    try:
                        data = fetch_city_data(include_air=False)
                    except ProviderUnavailable:
                        data = {}
                    fetched_at = datetime.now(LOCAL_TZ)
                    self._model_weather_cache = (monotonic() + (60 if data else 15), fetched_at, data)
            now = datetime.now(LOCAL_TZ)
            if include_current and weather is None:
                observed_at = _feed_time(data.get("weather_observed_at"))
                temperature = data.get("temperature_2m")
                description = weather_description(data.get("weather_code"))
                if (observed_at and -timedelta(minutes=2) <= now - observed_at <= MAX_WEATHER_AGE
                        and temperature is not None and description != "未知天气代码"):
                    weather = {"temperature": temperature, "description": description,
                               "observed_at": observed_at.isoformat(), "estimated": True}
            if include_forecast and data.get("forecast"):
                forecast = {**data["forecast"], "fetched_at": fetched_at.isoformat(), "current": True}
        if course_mode and ((include_current and weather is None) or (include_forecast and forecast is None)):
            example = course_weather_and_air(datetime.now(LOCAL_TZ))
            if include_current and weather is None:
                weather = example["weather"]
            if include_forecast and forecast is None:
                forecast = example["forecast"]
        return {"weather": weather, "forecast": forecast}

    def parking_places(self) -> list[dict]:
        if not self.amap_key:
            return []
        with self._parking_lock:
            expires, places = self._parking_cache
            if expires <= monotonic():
                places = _nearby_parking(self.amap_key)
                self._parking_cache = (monotonic() + (300 if places else 30), places)
            return places

    def _transit_readings(self) -> list[dict]:
        if not _feed_url(self.transit_url):
            return []
        with self._transit_lock:
            expires, rows = self._transit_cache
            if monotonic() >= expires:
                try:
                    data = _get_json(self.transit_url, timeout=5, bearer_token=self.transit_token)
                    rows = _arrival_readings(data, datetime.now(LOCAL_TZ))
                except ProviderUnavailable:
                    rows = []
                self._transit_cache = (monotonic() + 20, rows)
            return rows

    def transit_lines(self, question: str, *, simulated: bool = False) -> list[str]:
        metro = "地铁" in question or bool(re.search(r"\bm\d{1,2}线", question, re.IGNORECASE))
        if metro and not simulated:
            return []
        readings = [] if simulated else self._transit_readings()
        now = datetime.now(LOCAL_TZ)
        rows = course_bus_arrivals(now, metro=metro) if simulated else [
            row for row in readings if now <= row["arrival_at"] and now - row["updated_at"] <= MAX_ARRIVAL_AGE
        ]
        query = re.sub(r"\s+", "", question)
        route = TRANSIT_LINE.search(query)
        if route:
            rows = [row for row in rows if transit_line_code(route[0]) == transit_line_code(row["line"])]
        if not rows:
            return []
        stop_query = query
        direction_query = re.search(r"(?:开往|往|去往)([^，。？！\s]+?)(?:方向|[，。？！]|到站|还有|多久|几分钟|几点|$)", query)
        directions = set()
        if direction_query:
            target = direction_query[1].removesuffix("站")
            directions = {row["direction"] for row in rows
                          if row["direction"].removeprefix("开往").removesuffix("方向").removesuffix("站") == target}
            if not directions:
                return []
            stop_query = query.replace(direction_query[0], "", 1)
            rows = [row for row in rows if row["direction"] in directions]
        stops = [row for row in rows if row["stop"] in stop_query]
        if stops:
            rows = stops
        else:
            if route:
                stop_query = stop_query.replace(route[0], "", 1)
            subject = re.sub(
                r"请问|想查|查一下|查询|查|徐汇区|上海市|上海|徐家汇附近|附近|周边|怎么|实时|预计|计划|"
                r"公交站|地铁站|巴士站|公交|地铁|巴士|车站|到站|几站|什么时候|下一班|还有几分钟|几分钟|多久|几点|"
                r"还有|到|情况|有哪些|有没有|哪些|最新|现在|刚刚|帮我|想知道|吗|呢|的|在|车|[\W_]",
                "", stop_query,
            )
            if subject:
                return []
            if simulated:
                default_stop = "榆湾地铁站" if metro else COURSE_BUS_DEFAULT_STOP
                rows = [row for row in rows if row["stop"] == default_stop]
        rows = sorted(rows, key=lambda row: row["arrival_at"])[:5]
        if simulated:
            lines = []
            for row in rows:
                arrival = row["arrival_at"]
                arrival_label = arrival.strftime("%H:%M") if arrival.date() == now.date() else arrival.strftime("明日 %H:%M")
                lines.append(f"{row['line']} · {row['stop']} · {row['direction']} · 计划 {arrival_label} 到站")
            return lines
        return [
            f"{row['line']} · {row['stop']} · {row['direction']} · 预计 {row['arrival_at']:%H:%M} 到站 · {row['updated_at']:%H:%M} 更新"
            for row in rows
        ]

    def _fresh_facilities(self) -> list[dict]:
        if not _feed_url(self.facility_url):
            return []
        with self._facility_lock:
            if monotonic() >= self._next_facility_fetch:
                try:
                    data = _get_json(self.facility_url, timeout=6, bearer_token=self.facility_token)
                    self._facilities = _facility_readings(data, datetime.now(timezone.utc))
                except ProviderUnavailable:
                    self._facilities = []
                self._next_facility_fetch = monotonic() + 60
            now = datetime.now(timezone.utc)
            return [row for row in self._facilities if now - row["updated_at"] <= MAX_FACILITY_AGE
                    and ("slot_start" not in row or row["slot_start"] >= now)]

    def facility_lines(
        self, question: str, *, simulated: bool = False, exclude: set[str] | None = None,
    ) -> tuple[list[str], set[str]]:
        now = datetime.now(LOCAL_TZ)
        rows = _facility_readings(course_facility_snapshot(now), now) if simulated else self._fresh_facilities()
        kinds = facility_kinds(question)
        rows = [row for row in rows if not kinds or row["kind"] in kinds]
        if exclude:
            rows = [row for row in rows if ("sports_booking" if "slot_start" in row else row["kind"]) not in exclude]
        matches = [row for row in rows if row["name"] in question]
        if matches or requested_facility(question):
            rows = matches
        if not rows:
            return [], set()
        lines = ["车位和场馆查询" if simulated else "徐汇区已接入设施"]
        coverage = set()
        booking_query = any(term in question for term in ("预约", "订场", "可订"))
        ordered = sorted(rows, key=lambda row: (
            ("slot_start" in row) != booking_query, row.get("slot_start", now), -row["available"], row["name"],
        ))
        for row in ordered[:5]:
            quantity = f"还有 {row['available']} {FACILITY_UNITS[row['kind']]}" if row["available"] else "暂无空位"
            if "slot_start" in row:
                quantity = f"{row['slot_start']:%m-%d %H:%M} 至 {row['slot_end']:%H:%M} · {quantity}"
                coverage.add("sports_booking")
            else:
                coverage.add(row["kind"])
                if row.get("is_open") is False:
                    quantity = "当前未开放"
                if row.get("opening_hours"):
                    quantity += f" · {row['opening_hours']}"
            lines.append(f"{row['name']} · {quantity} · {row['updated_at']:%H:%M} 更新")
        return lines, coverage
