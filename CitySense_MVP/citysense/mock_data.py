from datetime import datetime, timedelta
from itertools import islice
from math import exp, sin
from random import Random

from .city_data import LOCAL_TZ


def resource_samples(observed_at: datetime) -> list[tuple[str, str, float, str, str]]:
    local = observed_at.astimezone(LOCAL_TZ)
    hour = local.hour + local.minute / 60
    daytime = exp(-((hour - 13) / 4) ** 2)
    evening = exp(-((hour - 19) / 3) ** 2)
    random = Random(observed_at.isoformat())

    def occupancy(baseline: int, peak: float) -> float:
        return round(min(100, max(0, baseline + peak + random.gauss(0, 3))), 1)

    return [
        ("resource_occupancy", "停车场占用率", occupancy(30, 66 * daytime), "%", "榆湾社区停车场"),
        ("charger_occupancy", "充电桩占用率", occupancy(18, 58 * evening), "%", "青杉路充电站"),
        ("waste_fill", "垃圾桶满溢率", occupancy(15, 0.8 * ((hour - 6) % 24) ** 1.42), "%", "云棠广场垃圾投放点"),
        ("lighting_power", "路灯用电功率", round(1.8 + abs(random.gauss(0, 0.12)), 2) if hour < 6 or hour >= 18 else 0, "kW", "榆湾社区路灯组"),
    ]


def environment_samples(observed_at: datetime) -> list[tuple[str, str, float, str, str]]:
    local = observed_at.astimezone(LOCAL_TZ)
    hour = local.hour + local.minute / 60
    people = exp(-((hour - 8) / 2.1) ** 2) + 0.85 * exp(-((hour - 18) / 2.6) ** 2)
    daytime = exp(-((hour - 15) / 5) ** 2)
    return [
        ("noise_level", "近路口环境噪声", round(46 + 21 * people + 8 * daytime + 1.7 * sin(hour * 1.4), 1),
         "分贝", "榆湾路口"),
        ("water_oxygen", "河道溶解氧", round(6.1 + 1.7 * sin((hour - 8) * 0.26) + 0.25 * sin(hour * 1.1), 1),
         "mg/L", "云棠河段"),
    ]


FACILITY_OPEN_HOUR = 8
FACILITY_CLOSE_HOUR = 22
COURSE_PARKING = (("榆湾社区停车场", 48, 0), ("青杉路换乘停车场", 72, 1), ("云棠广场停车场", 100, 2))
COURSE_COURTS = (("榆湾体育馆羽毛球场", 6, 0), ("青杉体育馆乒乓球场", 4, 1))
COURSE_PUBLIC_FACILITIES = (
    ("青杉路充电站", "charging", 16, 0, 24),
    ("榆湾社区图书馆", "library", 64, 9, 20),
    ("云棠社区服务站", "service", 12, 9, 17),
)
COURSE_BUS_DEFAULT_STOP = "榆湾路口站"
COURSE_BUS_ROUTES = (
    ("9010路", 6 * 60, 22 * 60 + 48, 12,
     (("青杉路站", 0), (COURSE_BUS_DEFAULT_STOP, 5), ("云棠广场站", 11))),
    ("9011路", 6 * 60 + 5, 22 * 60 + 50, 15,
     (("榆湾社区站", 0), (COURSE_BUS_DEFAULT_STOP, 4), ("青杉路换乘站", 10))),
)
COURSE_METRO_ROUTES = (
    ("M1线", 6 * 60, 22 * 60 + 56, 8,
     (("青杉路地铁站", 0), ("榆湾地铁站", 3), ("云棠广场地铁站", 7))),
)

COURSE_ASSETS = (
    {"id": "XH-LT-014", "name": "榆湾路口东侧路灯", "kind": "照明设施", "match": ("榆湾路口",)},
    {"id": "XH-RD-021", "name": "榆湾路口北侧人行道", "kind": "道路设施", "match": ("榆湾路口", "榆湾路")},
    {"id": "XH-SN-033", "name": "云棠广场垃圾投放点", "kind": "环境卫生", "match": ("云棠广场",)},
    {"id": "XH-FC-008", "name": "青杉路充电站", "kind": "公共资源", "match": ("青杉路充电站",)},
)
COURSE_ROAD_SCENARIOS = {
    "漕溪路": ("XH-RD-WORK-01", "市政养护施工占用一条车道", "核对受影响方向及施工结束后车流是否恢复。"),
    "青杉路": ("XH-RD-INC-01", "路口临时交通事件，车辆需绕行", "核对事件发生方向、车辆绕行与恢复时间。"),
}
COURSE_TRAFFIC_ROADS = (
    ("漕溪北路", "徐家汇路口至零陵路", 2),
    ("肇嘉浜路", "天平路至宛平南路", 1),
    ("虹桥路", "恭城路至宜山路", 1),
    ("天钥桥路", "辛耕路至南丹东路", 0),
    ("衡山路", "高安路至天平路", 0),
    ("宜山路", "虹桥路至蒲汇塘路", 0),
)


def course_traffic_snapshot(now: datetime) -> dict:
    local = now.astimezone(LOCAL_TZ)
    quarter = local.minute // 15
    observed = local.replace(minute=quarter * 15, second=0, microsecond=0)
    peak = int(7 <= local.hour < 10 or 16 <= local.hour < 20)
    quiet = int(local.hour < 6 or local.hour >= 23)
    states = ("畅通", "通行较慢", "拥堵")
    roads = []
    for index, (name, segment, baseline) in enumerate(COURSE_TRAFFIC_ROADS):
        variation = (local.hour + quarter + index) % 3 - 1
        level = min(2, max(0, baseline + peak - quiet + variation))
        roads.append({"name": name, "segment": segment, "level": level, "status": states[level]})
    return {"observed_at": observed.isoformat(), "roads": roads}


def course_weather_and_air(now: datetime) -> dict:
    local_hour = now.astimezone(LOCAL_TZ).replace(minute=0, second=0, microsecond=0)
    today = local_hour.date()
    # Use the same hourly readings for the forecast list and the daily ranges.
    base = (5, 7, 11, 16, 21, 25, 28, 29, 25, 20, 14, 8)[today.month - 1]
    days, upcoming = [], []
    for offset in range(3):
        day_start = local_hour.replace(hour=0) + timedelta(days=offset)
        shift = (day_start.toordinal() % 3) - 1
        rain_hour = 15 + (day_start.toordinal() % 4)
        hours = []
        for hour in range(24):
            valid_at = day_start + timedelta(hours=hour)
            temperature = round(base + shift + 4 * sin((hour - 8) * 0.262))
            rain_probability = 60 if abs(hour - rain_hour) <= 1 else 15
            hours.append({"valid_at": valid_at.isoformat(), "temperature_2m": temperature,
                          "precipitation_probability": rain_probability,
                          "weather_description": "短时小雨" if rain_probability == 60 else "多云"})
        upcoming.extend(row for row in hours if datetime.fromisoformat(row["valid_at"]) >= local_hour)
        days.append({"date": day_start.date().isoformat(), "weather_description": "多云转短时小雨",
                     "temperature_2m_min": min(row["temperature_2m"] for row in hours),
                     "temperature_2m_max": max(row["temperature_2m"] for row in hours),
                     "precipitation_probability_max": max(row["precipitation_probability"] for row in hours)})
    current = upcoming[0]
    observed_at = local_hour.isoformat()
    return {
        "weather": {"observed_at": observed_at, "temperature": current["temperature_2m"],
                    "description": current["weather_description"], "simulated": True},
        "air": {"observed_at": observed_at, "aqi_category": "优" if current["precipitation_probability"] == 60 else "良",
                "source_status": "ONLINE", "current": True, "simulated": True},
        "forecast": {"hourly": upcoming[:6], "daily": days, "current": True, "simulated": True},
    }


COURSE_TRIP_CORRIDORS = {
    ("徐家汇地铁站", "上海体育场"): (
        (("漕溪北路", "天钥桥路"), (1740, 2250, 1550, 1640),
         ((121.4364, 31.1936), (121.4387, 31.1880), (121.4428, 31.1859))),
        (("零陵路", "天钥桥路"), (2220, 2360, 1970, 1990),
         ((121.4364, 31.1936), (121.4442, 31.1902), (121.4428, 31.1859))),
    ),
}
COURSE_TRIP_MODES = ("drive", "transit", "walk", "cycle")
COURSE_TRIP_SPEEDS = (290, 215, 76, 180)
COURSE_TRIP_WAIT = (2, 5, 0, 0)


def course_trip_options(origin: str, destination: str, mode: str) -> list[dict]:
    corridors = COURSE_TRIP_CORRIDORS.get((origin, destination))
    reverse = corridors is None
    if reverse:
        corridors = COURSE_TRIP_CORRIDORS.get((destination, origin), ())
    index = COURSE_TRIP_MODES.index(mode)
    options = []
    for roads, lengths, shape in corridors:
        distance = lengths[index]
        speed = COURSE_TRIP_SPEEDS[index]
        options.append({
            "duration_minutes": (distance + speed - 1) // speed + COURSE_TRIP_WAIT[index],
            "distance_meters": distance,
            "via": list(roads[::-1] if reverse else roads),
            "geometry": [list(point) for point in (shape[::-1] if reverse else shape)],
        })
    return options


def _court_availability(slot: datetime, minute: int, capacity: int, offset: int) -> int:
    hour = slot.hour + slot.minute / 60
    evening = exp(-((hour - 19) / 2.5) ** 2)
    weekend = 0.24 if slot.weekday() >= 5 else 0
    occupancy = 0.22 + 0.49 * evening + weekend + 0.13 * sin(minute / 3 + hour + offset)
    return max(0, min(capacity, round(capacity * (1 - occupancy))))


def course_facility_snapshot(now: datetime) -> dict:
    local = now.astimezone(LOCAL_TZ)
    updated = local.replace(second=0, microsecond=0)
    hour = local.hour + local.minute / 60
    minute = int(updated.timestamp()) // 60
    is_weekend = local.weekday() >= 5
    morning = exp(-((hour - 8.5) / 2.5) ** 2)
    midday = exp(-((hour - 14) / 4) ** 2)
    evening = exp(-((hour - 19) / 2.8) ** 2)
    parking_demand = (0.34 * morning + 0.18 * evening, 0.56 * morning + 0.14 * midday,
                      (0.6 if is_weekend else 0.39) * midday + 0.37 * evening)
    fields = {"district": "徐汇区", "updated_at": updated.isoformat()}
    facilities = []
    for name, capacity, index in COURSE_PARKING:
        occupancy = 0.27 + parking_demand[index] + 0.09 * sin(minute / 4 + index)
        available = max(0, min(capacity, round(capacity * (1 - occupancy))))
        facilities.append({**fields, "name": name, "kind": "parking", "available": available})
    for offset, (name, kind, capacity, opens, closes) in enumerate(COURSE_PUBLIC_FACILITIES):
        is_open = opens <= hour < closes
        demand = 0.24 + 0.47 * exp(-((hour - (18 if kind == "charging" else 14)) / 3.8) ** 2)
        available = max(0, min(capacity, round(capacity * (1 - demand - 0.09 * sin(minute / 5 + offset)))))
        facilities.append({
            **fields, "name": name, "kind": kind, "available": available if is_open else 0,
            "is_open": is_open, "opening_hours": "全天开放" if closes == 24 else f"{opens:02d}:00–{closes:02d}:00",
        })

    current_slot = local.replace(minute=(local.minute // 30) * 30, second=0, microsecond=0)
    for name, capacity, offset in COURSE_COURTS:
        venue = {**fields, "name": name, "kind": "sports"}
        if FACILITY_OPEN_HOUR <= local.hour < FACILITY_CLOSE_HOUR:
            facilities.append({**venue, "available": _court_availability(current_slot, minute, capacity, offset)})
        start = max(current_slot + timedelta(minutes=30), local.replace(
            hour=FACILITY_OPEN_HOUR, minute=0, second=0, microsecond=0,
        ))
        for _ in range(3):
            if start.hour >= FACILITY_CLOSE_HOUR:
                start = start.replace(hour=FACILITY_OPEN_HOUR, minute=0) + timedelta(days=1)
            end = start + timedelta(minutes=30)
            facilities.append({
                **venue, "available": _court_availability(start, minute, capacity, offset),
                "slot_start": start.isoformat(), "slot_end": end.isoformat(),
            })
            start = end
    return {"facilities": facilities}


def course_bus_arrivals(now: datetime, *, metro: bool = False) -> list[dict]:
    """Return the next three scheduled arrivals at each stop and direction."""
    local = now.astimezone(LOCAL_TZ)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
    arrivals = []
    for line, first, last, interval, route in (COURSE_METRO_ROUTES if metro else COURSE_BUS_ROUTES):
        reverse = tuple((stop, route[-1][1] - minute) for stop, minute in reversed(route))
        for stops, offset in ((route, 0), (reverse, 3)):
            direction = f"开往{stops[-1][0]}"
            for stop, travel_minutes in stops:
                minutes = offset + travel_minutes
                times = (
                    midnight + timedelta(days=day, minutes=departure + minutes)
                    for day in (0, 1)
                    for departure in range(first, last + 1, interval)
                )
                upcoming = (arrival for arrival in times if arrival >= local)
                arrivals.extend(
                    {"line": line, "stop": stop, "direction": direction, "arrival_at": arrival}
                    for arrival in islice(upcoming, 3)
                )
    return arrivals
