from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re

from .city_data import AIR_FIELDS, LOCAL_TZ, WEATHER_FIELDS
from .live_services import FACILITY_TOPICS, LiveCityServices, facility_kinds, requested_facility, road_name
from .mock_data import course_traffic_snapshot, course_weather_and_air, environment_samples, resource_samples


QUERY_TOPICS = (
    ("空气质量", ("空气", "污染", "雾霾", "aqi", "pm2.5", "pm10", "臭氧"), AIR_FIELDS),
    ("天气", ("天气", "预报", "气温", "温度", "降水", "湿度", "风", "雨", "雪", "晴", "几度", "多少度", "带伞"), WEATHER_FIELDS),
    ("交通", ("交通", "路况", "拥堵", "堵车", "路上堵"), ("congestion_index",)),
    ("公共资源", ("资源", "设施", "占用", "容量", *(term for terms in FACILITY_TOPICS.values() for term in terms)), ("resource_occupancy",)),
)

FORECAST_TERMS = ("预报", "未来", "今天", "明天", "后天", "小时", "会下", "概率")
FORECAST_ONLY_TERMS = ("未来", "明天", "后天", "会下", "概率", "带伞")
RAIN_QUESTIONS = ("会下雨", "会不会下雨", "带伞", "降水概率", "下雨概率")
PRECIPITATION_METRICS = {"precipitation", "rain", "showers", "snowfall"}
PUBLIC_FACILITY_LINKS = ("parking", "charging")
SPORTS_HOURS = {
    "羽毛球": "万体汇羽毛球馆  08:00–22:30",
    "乒乓球": "万体汇乒乓球馆  08:00–22:00",
    "网球": "万体汇室内网球馆  08:00–22:00",
    "壁球": "万体汇壁球场  08:00–22:00",
    "篮球": "室外篮球公园  08:30–22:00",
    "游泳": "上海游泳馆  9 月至次年 6 月平日 12:00–21:00，周末和节假日 09:00–21:00。7–8 月 09:00–22:00。",
}
SUMMARY_METRICS = {
    "空气质量": ("european_aqi", "pm2_5"),
    "天气": ("weather_code", "temperature_2m"),
}
METRIC_TERMS = {
    "european_aqi": ("aqi", "空气质量指数"),
    "pm2_5": ("pm2.5",),
    "pm10": ("pm10",),
    "nitrogen_dioxide": ("二氧化氮",),
    "ozone": ("臭氧",),
    "sulphur_dioxide": ("二氧化硫",),
    "carbon_monoxide": ("一氧化碳",),
    "temperature_2m": ("气温", "温度", "几度", "多少度"),
    "apparent_temperature": ("体感",),
    "relative_humidity_2m": ("湿度",),
    "precipitation": ("降水量",),
    "rain": ("降雨量",),
    "showers": ("阵雨量",),
    "snowfall": ("降雪量",),
    "wind_speed_10m": ("风速", "大风"),
    "wind_direction_10m": ("风向",),
    "wind_gusts_10m": ("阵风",),
    "cloud_cover": ("云量",),
    "surface_pressure": ("气压",),
}


def _observation_line(item: dict) -> str:
    value = item.get("description") or f"{item['value']:g} {item['unit']}"
    if item["metric"] in PRECIPITATION_METRICS:
        interval = item.get("interval_seconds")
        value += f"（{interval // 60} 分钟累计）" if interval and interval % 60 == 0 else (
            f"（{interval} 秒累计）" if interval else "（累计时段未知）"
        )
    source = "演示数据" if item["simulated"] else "网格估算"
    status = []
    if item["source_status"] != "ONLINE":
        status.append("源不可用")
    elif not item["current"]:
        status.append("仅供历史参考")
    try:
        timestamp = datetime.fromisoformat(item["observed_at"])
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        observed_at = timestamp.astimezone(LOCAL_TZ).strftime("%m-%d %H:%M")
    except (TypeError, ValueError):
        observed_at = "观测时间未知"
    category = item.get("aqi_category") if item["current"] and not item["simulated"] else None
    labels = "，".join([label for label in (category, source, observed_at, *status) if label])
    return f"{item['label']} {value}（{labels}）"


def _forecast_values(row: dict, daily: bool, *, plain: bool = False) -> str:
    values = []
    if row.get("weather_description") and row["weather_description"] != "未知天气代码":
        values.append(row["weather_description"])
    temperature_min = row.get("temperature_2m_min")
    temperature_max = row.get("temperature_2m_max")
    temperature = row.get("temperature_2m")
    unit = "度" if plain else " °C"
    if daily and temperature_min is not None and temperature_max is not None:
        values.append(f"气温 {temperature_min:g}–{temperature_max:g}{unit}")
    elif temperature is not None:
        values.append(f"气温 {temperature:g}{unit}")
    probability = row.get("precipitation_probability_max" if daily else "precipitation_probability")
    if probability is not None:
        label = "最高降水概率" if daily else "降水概率"
        if plain:
            label = "雨雪可能性最高" if daily else "雨雪可能性"
        values.append(f"{label} {probability:g}%")
    amount = row.get("precipitation_sum" if daily else "precipitation")
    if amount is not None and not plain:
        label = "日累计降水量" if daily else "小时累计降水量"
        values.append(f"{label} {amount:g} mm")
    return "，".join(values) if values else "该时段暂无有效数值"


def _forecast_lines(question: str, forecast: dict | None, *, plain: bool = False) -> list[str]:
    if not forecast:
        return ["暂无该区域的天气预报。"]
    now = datetime.now(LOCAL_TZ)
    day_offsets = {"今天": 0, "明天": 1, "后天": 2}
    requested_dates = {
        (now.date() + timedelta(days=offset)).isoformat()
        for day, offset in day_offsets.items()
        if day in question
    }
    daily = [
        row for row in forecast.get("daily", [])
        if not requested_dates or row["date"] in requested_dates
    ]
    hourly = []
    for row in forecast.get("hourly", []):
        valid_at = datetime.fromisoformat(row["valid_at"]).astimezone(LOCAL_TZ)
        if valid_at + timedelta(hours=1) > now and (
            not requested_dates or valid_at.date().isoformat() in requested_dates
        ):
            hourly.append((valid_at, row))
    if not daily and not hourly:
        return ["所问日期暂无天气预报。"]
    status = "参考预报。" if forecast.get("simulated") else (
        "天气预报（预测值）。" if forecast.get("current") else "天气预报可能已过期，仅供历史参考。"
    )
    if hourly and ("小时" in question or not requested_dates) and any(term in question for term in RAIN_QUESTIONS):
        probabilities = [
            (valid_at, row["precipitation_probability"])
            for valid_at, row in hourly[:6]
            if row.get("precipitation_probability") is not None
        ]
        if probabilities:
            valid_at, probability = max(probabilities, key=lambda entry: entry[1])
            summary = f"未来几小时最高降水概率为 {probability:g}%（{valid_at:%m-%d %H:%M}）。"
            if plain:
                summary = f"接下来几小时，雨雪可能性最高为 {probability:g}%（{valid_at:%H:%M}）。"
            return [summary] if forecast.get("current") and not forecast.get("simulated") else [status, summary]
    if daily and "小时" not in question:
        return [status, *(f"{row['date']}  {_forecast_values(row, daily=True, plain=plain)}" for row in daily)]
    if hourly:
        return [
            status,
            *(f"{valid_at:%m-%d %H:%M}  {_forecast_values(row, daily=False, plain=plain)}" for valid_at, row in hourly[:6]),
        ]
    return ["所问日期暂无逐小时天气预报。"]


def _citizen_air_line(air: dict) -> str:
    updated = datetime.fromisoformat(air["observed_at"]).astimezone(LOCAL_TZ)
    return f"徐汇区空气质量为{air['aqi_category']}。更新时间 {updated:%H:%M}。"


def _citizen_observations(topic: str, by_metric: dict, requested: tuple, live_weather: dict | None = None) -> list[str]:
    if topic == "空气质量":
        air = by_metric.get("china_aqi")
        if not air or not air["current"] or air["simulated"]:
            return ["徐汇区空气质量暂未更新。"]
        return [_citizen_air_line(air)]
    if live_weather and (not requested or requested == ("temperature_2m",)):
        published_at = datetime.fromisoformat(live_weather["observed_at"])
        label, time_label = "徐汇区实况", "发布"
        if live_weather.get("estimated"):
            label, time_label = "徐家汇附近天气估算", "数据时间"
        elif live_weather.get("simulated"):
            label, time_label = "徐汇区参考天气", "更新"
        return [f"{label} · {live_weather['description']}，气温 {live_weather['temperature']:g} 度。{published_at:%H:%M} {time_label}。"]
    if not requested or requested == ("temperature_2m",):
        return ["徐汇区天气暂未更新。"]
    allowed = ("weather_code", "temperature_2m", "apparent_temperature", "relative_humidity_2m")
    values = []
    for metric in requested:
        item = by_metric.get(metric)
        if metric not in allowed or not item or not item["current"] or item["simulated"]:
            continue
        if metric == "weather_code":
            if item.get("description") and item["description"] != "未知天气代码":
                values.append(item["description"])
        else:
            label, unit = {
                "temperature_2m": ("气温", "度"),
                "apparent_temperature": ("体感", "度"),
                "relative_humidity_2m": ("湿度", "%"),
            }[metric]
            values.append(f"{label} {item['value']:g}{unit}")
    return ["天气估算 · " + "，".join(values) + "。"] if values else ["这项天气信息暂未提供。可查看天气与预报。"]


def _citizen_facility_info(
    question: str, services: LiveCityServices | None, *, service_stub: bool, course_mode: bool,
) -> tuple[list[str], list[str], list[dict], set[str], set[str]]:
    kinds = facility_kinds(question)
    links = [kind for kind in PUBLIC_FACILITY_LINKS if not kinds or kind in kinds]
    lines, coverage = services.facility_lines(question) if services else ([], set())
    places = []
    simulated = set()
    named = requested_facility(question)
    hours_only = kinds == {"sports"} and any(term in question for term in ("开放时间", "几点开放"))
    if "parking" in links and not named and not course_mode:
        if services and (not lines or not kinds):
            places = services.parking_places()
    if service_stub and services and not hours_only:
        course_lines, simulated = services.facility_lines(question, simulated=True, exclude=coverage)
        lines.extend(course_lines)
    static_sports = hours_only and (not named or "徐家汇体育公园" in question or "万体汇" in question)
    if named and not lines and not (static_sports and hours_only):
        lines.append("暂未查到你指定场所的资料。")
    if "parking" in links and not course_mode:
        lines.append("更多停车场可在「上海停车」查询。")
    if static_sports:
        selected = [hours for sport, hours in SPORTS_HOURS.items() if sport in question]
        lines.append("徐家汇体育公园 · 常规开放安排")
        lines.extend(selected or list(SPORTS_HOURS.values())[:3])
    if "charging" in links and kinds and not course_mode:
        lines.append("充电桩状态请查看上海市公共查询入口。")
    return lines or ["暂未收到相关设施的空位信息。"], links, places, coverage, simulated


def _course_traffic_lines(road: str | None, *, label: str = "徐汇区路况样例") -> list[str]:
    snapshot = course_traffic_snapshot(datetime.now(LOCAL_TZ))
    rows = [row for row in snapshot["roads"] if not road or row["name"] == road]
    if not rows:
        return []
    time = datetime.fromisoformat(snapshot["observed_at"]).strftime("%H:%M")
    return [f"{label} · {time} 更新", *(
        f"{row['name']} · {row['status']}（{row['segment']}）" for row in rows
    )]


OUTSIDE_CITY_QUERY = re.compile(
    r"香港|澳门|新加坡|北京市|杭州市|广州市|深圳市|南京市|苏州市|成都市|"
    r"黄浦区|静安区|长宁区|普陀区|虹口区|杨浦区|浦东新区|闵行区|宝山区|嘉定区|"
    r"金山区|松江区|青浦区|奉贤区|崇明区|"
    r"(?:北京|杭州|广州|深圳|南京|苏州|成都|合肥|武汉)(?:市)?"
    r"(?=的|今|明|后天|现在|会下雨|天气|空气|地铁|公交|停车|路况|附近|场馆|\s|$)"
)
REGION_QUERY_PREFIX = re.compile(
    r"^(?:(?:请问|请帮我|帮我|我想知道|想知道|我想查|我想看|我要查|查询|查一下|查|查看|想看|看看|我在|我们在|在|"
    r"今天|今日|明天|明日|昨天|后天|现在|目前|当前|这几天|未来几小时|附近|周边|这附近|这边|这里|本区|"
    r"最近|室外|户外|室内|本地|当地|请告诉我|请查询)|[\s：:])+"
)
REGION_SUBJECT = re.compile(
    r"^([\u4e00-\u9fff]{2,14}?(?:自治州|新区|地区|省|市|区|县|镇))"
    r"(?=的|\s|附近|周边|今|明|昨|后天|现|下|未来|最近|会|要|能|有|是否|空气|天气|气温|路况|公交|地铁|停车|场馆|水质|噪声|$)"
)
REGION_CLAUSE_BREAK = re.compile(
    r"[，。；、！？,:：;!?（）()【】\[\]]|\s+[-–—/]\s+|以及|对比"
    r"|(?:(?<=[区市县])|(?<=天气)|(?<=气温)|(?<=路况)|(?<=空气质量))[和与]"
    r"|[和与比](?=[\u4e00-\u9fff]{2,12}?(?:自治州|新区|省|市|区|县|镇))"
)
REGION_TOPIC_PREFIX = re.compile(
    r"^(?:天气预报|天气|气温|空气质量|路况|地铁|公交|停车)(?:怎么样|如何|查询)?[\s·]*"
)
CONDITION_LOCATION = re.compile(r"^[\u4e00-\u9fff]{2,14}?(?:的|\s+)?(?=天气|气温|空气质量|空气状况|下雨|路况|地铁|公交)")
TOPIC_START = re.compile(
    r"^(?:天气|气温|空气|路况|交通|公交|地铁|预报|实时|本周|什么时候|怎么|如何|哪里|附近|"
    r"会不会|会下雨|下雨|要不要|要下|有没有|可以|是否|该不该|接下来|未来)"
)
LOCAL_SCOPE = re.compile(
    r"^(?:上海(?:市)?[·\s]*)?(?:徐汇(?:区)?|徐家汇|漕河泾|田林|龙华|华泾(?:镇)?|榆湾|青杉|云棠)(?![市省区县镇])"
    r"|^上海(?:南站|体育场|游泳馆)"
    r"|^上海(?:市)?(?=(?:的)?(?:天气|气温|空气|路况|交通|公交|地铁|停车|设施|今|明|周边|附近|$))"
)


def _scope_reply(question: str) -> str | None:
    outside = OUTSIDE_CITY_QUERY.search(question)
    if outside:
        return f"暂未覆盖{outside[0]}的查询。这里提供上海徐汇区的城市信息。"
    clarify = False
    for part in REGION_CLAUSE_BREAK.split(question):
        text = REGION_QUERY_PREFIX.sub("", part.strip())
        topic_first = REGION_QUERY_PREFIX.sub("", REGION_TOPIC_PREFIX.sub("", text))
        if REGION_SUBJECT.match(topic_first):
            text = topic_first
        if not text or LOCAL_SCOPE.match(text) or road_name(text):
            continue
        subject = REGION_SUBJECT.match(text)
        if subject and subject[1].endswith(("市", "省", "县", "自治州")):
            return f"暂未覆盖{subject[1]}的查询。这里提供上海徐汇区的城市信息。"
        if subject or (not TOPIC_START.match(text) and CONDITION_LOCATION.match(text)):
            clarify = True
    if clarify:
        return "还不能确定你想查的位置。请确认是否查询上海徐汇区，或补充这里的道路、站点或场所名称。"
    return None

PUBLIC_MONITORS = {
    "noise_level": ("噪声", "噪音", "安静吗", "吵吗"),
    "water_oxygen": ("水质", "河道", "河水"),
    "waste_fill": ("垃圾桶", "满溢", "环卫"),
    "lighting_power": ("路灯能耗", "照明用电", "路灯用电"),
}


def _public_monitor_lines(question: str, readings: dict, stub_metrics: set[str]) -> tuple[list[str], set[str], set[str]]:
    asked = [metric for metric, terms in PUBLIC_MONITORS.items() if any(term in question for term in terms)]
    if not asked:
        return [], set(), set()
    now = datetime.now(LOCAL_TZ)
    slot = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0)
    samples = {
        metric: (value, site) for metric, _, value, _, site in environment_samples(slot) + resource_samples(slot)
        if metric in stub_metrics and (metric not in readings or not readings[metric]["current"])
    }
    lines = []
    live = set()
    simulated = set()
    for metric in asked:
        reading = readings.get(metric)
        if reading and reading["current"] and (not reading["simulated"] or metric in stub_metrics):
            value, name = reading["value"], reading["location"].split("·")[-1].strip()
            observed = datetime.fromisoformat(reading["observed_at"]).astimezone(LOCAL_TZ)
            if reading["simulated"]:
                name = {"环卫演练点": "云棠广场垃圾投放点", "路灯演练点": "榆湾社区路灯组"}.get(name, name)
            (simulated if reading["simulated"] else live).add(metric)
        elif metric in samples:
            value, name = samples[metric]
            observed = slot
            simulated.add(metric)
        else:
            lines.append(f"{PUBLIC_MONITORS[metric][0]}暂未更新。")
            continue
        if metric == "noise_level":
            text = "比较安静" if value < 50 else "能听到周边交通声" if value < 65 else "较嘈杂"
        elif metric == "water_oxygen":
            text = "河道监测读数较平稳" if value >= 5 else "河道监测读数偏低，待复核"
        elif metric == "waste_fill":
            text = f"垃圾桶约 {value:.0f}% 满" if value < 85 else "垃圾桶接近满载"
        else:
            text = "路灯当前未点亮" if value < 0.05 else f"路灯已点亮 · 用电功率约 {value:g} 千瓦"
        lines.append(f"{name} · {text} · {observed:%H:%M} 更新")
    return lines, live, simulated


def summarize_city_query(
    question: str, observations: list[dict], forecast: dict | None, *, citizen: bool = False,
    live_services: LiveCityServices | None = None, traffic_enabled: bool = True, service_stub: bool = False,
    stub_metrics: set[str] | None = None, course_mode: bool = False, course_traffic_enabled: bool = True,
    weather_model_enabled: bool = True,
) -> dict:
    normalized = question.casefold()
    scope_reply = _scope_reply(normalized) if citizen else None
    if scope_reply:
        return {
            "answer": scope_reply, "items": [],
            "forecast": None, "mode": "local", "simulated": False, "simulated_topics": [],
            "live_topics": [], "live_coverage": [], "parking_places": [],
        }
    by_metric = {item["metric"]: item for item in observations}
    sections = []
    items = []
    live_topics = []
    live_coverage = set()
    simulated_topics = set()
    parking_places = []
    include_forecast = False
    metro = "地铁" in normalized or bool(re.search(r"m\d{1,2}线", normalized))
    transit_query = citizen and (metro or any(term in normalized for term in (
        "公交", "地铁", "到站", "末班车", "首班车", "下一班",
    )) or re.fullmatch(r"\d{1,4}\s*路", normalized.strip("？?。"))
       or re.search(r"(?<!\d)\d{1,4}\s*路(?:车|[^，。？?]*(?:站|还有|几分钟|多久|几点|什么时候))", normalized))
    if transit_query:
        live_topics.append("transit")
        can_show_arrivals = live_services and not any(
            term in normalized for term in ("首班车", "末班车")
        )
        arrivals = live_services.transit_lines(normalized) if can_show_arrivals else []
        if arrivals:
            sections.append("\n".join(arrivals))
            live_coverage.add("bus_arrivals")
        else:
            mock_arrivals = live_services.transit_lines(normalized, simulated=True) if can_show_arrivals and service_stub else []
            if mock_arrivals:
                sections.append("\n".join(["地铁计划到站" if metro else "公交计划到站", *mock_arrivals]))
                simulated_topics.add("metro_arrivals" if metro else "bus_arrivals")
            if course_mode and not mock_arrivals:
                sections.append("暂未查到该线路、站点或方向的到站信息。可试查 9010 路榆湾路口站。")
            elif not course_mode:
                sections.append("更多线路和站点可在「随申行」查询。" if mock_arrivals else "暂未查到该线路、站点或方向的到站信息。可到「随申行」查询。")
    if citizen:
        monitor_lines, monitor_live, monitor_stub = _public_monitor_lines(normalized, by_metric, stub_metrics or set())
        if monitor_lines:
            sections.append("\n".join(monitor_lines))
            live_coverage.update(monitor_live)
            simulated_topics.update(monitor_stub)
    for heading, terms, metrics in QUERY_TOPICS:
        if transit_query and heading == "交通" and not any(term in normalized for term in ("路况", "拥堵", "堵车")):
            continue
        requested = tuple(metric for metric in metrics if any(term in normalized for term in METRIC_TERMS.get(metric, ())))
        named_road = citizen and heading == "交通" and road_name(normalized)
        if not requested and not named_road and not any(term in normalized for term in terms):
            continue
        wants_forecast = heading == "天气" and any(term in normalized for term in FORECAST_TERMS + ("带伞",))
        lines = []
        if course_mode and citizen and heading == "空气质量":
            air = course_weather_and_air(datetime.now(LOCAL_TZ))["air"]
            simulated_topics.add("air")
            sections.append(_citizen_air_line(air))
            continue
        if citizen and heading == "天气":
            use_current = not wants_forecast and (not requested or requested == ("temperature_2m",))
            weather_data = live_services.citizen_weather(
                model_enabled=weather_model_enabled, course_mode=course_mode,
                include_current=use_current, include_forecast=wants_forecast,
            ) if live_services else {}
            reading = weather_data.get("forecast" if wants_forecast else "weather")
            if reading:
                (simulated_topics if reading.get("simulated") else live_coverage).add("weather")
            lines = (_forecast_lines(normalized, reading, plain=True) if wants_forecast else
                     _citizen_observations(heading, by_metric, requested, reading))
            sections.append("\n".join(lines))
            continue
        if wants_forecast:
            include_forecast = True
            lines.extend(_forecast_lines(normalized, forecast, plain=citizen))
        if not wants_forecast or not any(term in normalized for term in FORECAST_ONLY_TERMS):
            if citizen:
                if heading == "交通":
                    traffic_lines, current = ([], False)
                    if not course_mode and traffic_enabled:
                        live_topics.append("traffic")
                        if live_services:
                            traffic_lines, current = live_services.traffic_lines(normalized)
                    if current:
                        lines.extend(traffic_lines)
                        live_coverage.add("traffic")
                    else:
                        samples = service_stub and course_traffic_enabled
                        course_lines = _course_traffic_lines(
                            named_road or None, label="徐汇区路况" if course_mode else "徐汇区路况样例",
                        ) if samples else []
                        if course_lines:
                            lines.extend(course_lines)
                            simulated_topics.add("traffic")
                        elif samples and named_road and not traffic_lines:
                            lines.append(f"暂无{named_road}的路况。请核对道路名称，或查询徐汇区路况。")
                        else:
                            lines.extend(traffic_lines or ["市民端路况暂不可用，请稍后再试。"])
                elif heading == "公共资源":
                    lines, links, parking_places, coverage, simulated = _citizen_facility_info(
                        normalized, live_services, service_stub=service_stub, course_mode=course_mode,
                    )
                    live_topics.extend(links)
                    live_coverage.update(coverage)
                    simulated_topics.update(simulated)
                elif not wants_forecast:
                    lines.extend(_citizen_observations(heading, by_metric, requested))
                    air = by_metric.get("china_aqi")
                    if heading == "空气质量" and air and air["current"] and not air["simulated"]:
                        live_coverage.add("air")
            else:
                selected = [by_metric[metric] for metric in (requested or metrics) if metric in by_metric]
                summary_metrics = requested or SUMMARY_METRICS.get(heading, metrics)
                summary = [item for item in selected if item["metric"] in summary_metrics]
                items.extend(selected)
                lines.extend(_observation_line(item) for item in (summary or selected[:1]))
                if not selected and not wants_forecast:
                    lines.append(f"{heading}暂无可用数据。")
        sections.append("\n".join(lines))
    if not sections:
        answer = "请选择空气质量、天气、交通或公共资源。当前仅提供上海徐汇区的观测。"
    elif citizen:
        answer = "\n\n".join(sections)
    else:
        answer = "\n\n".join(sections) + "\n\n上海徐汇区 · 北京时间"
    return {
        "answer": answer,
        "items": items,
        "forecast": forecast if include_forecast and not citizen else None,
        "mode": "local",
        "simulated": bool(simulated_topics) or any(item["simulated"] for item in items),
        "simulated_topics": sorted(simulated_topics),
        "live_topics": live_topics,
        "live_coverage": sorted(live_coverage),
        "parking_places": parking_places,
    }
