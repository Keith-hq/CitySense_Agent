import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from citysense.db import Database
from citysense.live_services import LOCAL_TZ
from citysense.mock_data import course_bus_arrivals, course_facility_snapshot
from citysense.providers import ProviderUnavailable
from citysense.service import CitySenseService, ServiceError


class LiveCityServiceTests(unittest.TestCase):
    @patch.dict(os.environ, {
        "CITYSENSE_AMAP_KEY": "", "CITYSENSE_FACILITY_FEED_URL": "", "CITYSENSE_TRANSIT_FEED_URL": "",
    })
    def test_named_entities_and_other_areas_never_receive_unrelated_fixtures(self):
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "test.sqlite3"))
            for question, excluded in (
                ("地铁11号线到站", "M1线"),
                ("9010路人民广场站还有几分钟到站", "榆湾路口站"),
                ("青杉路站9010路开往火车站还有几分钟到站", "9010路 ·"),
                ("西岸梦中心停车场还有空位吗", "云棠广场停车场"),
                ("港汇恒隆还有停车位吗", "云棠广场停车场"),
                ("香港停车场空位", "榆湾社区停车场"),
                ("北京市空气质量", "徐汇区空气质量为"),
            ):
                with self.subTest(question=question):
                    result = service.query_city(question, citizen=True, service_stub=True)
                    self.assertIn("暂未", result["answer"])
                    self.assertNotIn(excluded, result["answer"])
                    self.assertEqual(result["simulated_topics"], [])
                    self.assertEqual(result["live_coverage"], [])
            exact = service.query_city("9010路榆湾路口站开往云棠广场站到站", citizen=True, service_stub=True)
            self.assertIn("9010路 · 榆湾路口站 · 开往云棠广场站", exact["answer"])
            self.assertNotIn("青杉路站 · 开往", exact["answer"])
            exact = service.query_city("榆湾社区停车场还有空位吗", citizen=True, service_stub=True)
            self.assertIn("榆湾社区停车场", exact["answer"])
            self.assertNotIn("云棠广场停车场", exact["answer"])
            nearby = service.query_city("徐家汇附近有哪些停车场？", citizen=True, service_stub=True)
            self.assertIn("云棠广场停车场", nearby["answer"])

    @patch.dict(os.environ, {"CITYSENSE_AMAP_KEY": ""})
    @patch("citysense.live_services.fetch_city_data", side_effect=ProviderUnavailable("offline"))
    def test_course_queries_reject_explicit_outside_cities_and_clarify_unknown_places(self, fetch):
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "test.sqlite3"))
            for question, message in (
                ("合肥市天气", "暂未覆盖合肥市"),
                ("武汉市空气质量", "暂未覆盖武汉市"),
                ("请问兰州市天气", "暂未覆盖兰州市"),
                ("查一下宜昌市的气温", "暂未覆盖宜昌市"),
                ("长沙市会下雨吗", "暂未覆盖长沙市"),
                ("徐汇区和泸州市空气质量", "暂未覆盖泸州市"),
                ("徐汇区天气和绍兴市天气", "暂未覆盖绍兴市"),
                ("徐家汇和绍兴市天气", "暂未覆盖绍兴市"),
                ("天气预报（芜湖市）", "暂未覆盖芜湖市"),
                ("天气预报芜湖市", "暂未覆盖芜湖市"),
                ("今日天气 - 芜湖市", "暂未覆盖芜湖市"),
                ("新中心的天气如何", "还不能确定"),
                ("新城会下雨吗", "还不能确定"),
                ("浦东机场的空气质量", "还不能确定"),
                ("龙华区天气", "还不能确定"),
                ("新城地铁到站", "还不能确定"),
            ):
                with self.subTest(question=question):
                    result = service.query_city(question, citizen=True, service_stub=True, course_mode=True)
                    self.assertIn(message, result["answer"])
                    self.assertEqual(result["simulated_topics"], [])
                    self.assertEqual(result["live_coverage"], [])
                    self.assertEqual(result["live_topics"], [])
            fetch.assert_not_called()
            for question, topic in (
                ("天气和空气质量", "air"),
                ("接下来会下雨吗", "weather"),
                ("上海市徐汇区天气", "weather"),
                ("上海南站附近天气", "weather"),
                ("请查一下，徐家汇附近的空气质量", "air"),
                ("漕溪北路路况", "traffic"),
            ):
                with self.subTest(question=question):
                    result = service.query_city(question, citizen=True, service_stub=True, course_mode=True)
                    self.assertIn(topic, result["simulated_topics"])

    @patch("citysense.live_services.LiveCityServices.current_weather")
    @patch("citysense.live_services.fetch_city_data")
    @patch("citysense.live_services.monotonic")
    def test_citizen_weather_prefers_upstream_and_falls_back_per_reading(self, clock, fetch, current):
        now = datetime.now(LOCAL_TZ)
        current.return_value = {"temperature": 0, "description": "晴", "observed_at": now.isoformat()}
        forecast = {"hourly": [], "daily": [{"date": now.date().isoformat(), "weather_description": "晴"}]}
        latest = {"weather_observed_at": now.isoformat(), "temperature_2m": -2.2, "weather_code": 0, "forecast": forecast}
        expired = {**latest, "weather_observed_at": (now - timedelta(hours=2)).isoformat()}
        fetch.side_effect = [latest, expired, ProviderUnavailable("offline"), latest]
        clock.return_value = 100
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "test.sqlite3"))
            query = {"citizen": True, "course_mode": True}
            weather = service.live_services.citizen_weather(model_enabled=True, course_mode=True)
            self.assertEqual(weather["weather"]["temperature"], 0)
            self.assertEqual(weather["forecast"]["daily"], forecast["daily"])
            self.assertIn("徐汇区实况 · 晴，气温 0 度", service.query_city("徐汇区天气", **query)["answer"])
            self.assertIn("晴", service.query_city("今天天气预报", **query)["answer"])
            self.assertEqual(fetch.call_count, 1)

            current.return_value = None
            self.assertIn("天气估算 · 晴，气温 -2.2 度", service.query_city("徐汇区天气", **query)["answer"])
            clock.return_value += 61
            self.assertIn("参考天气", service.query_city("徐汇区天气", **query)["answer"])
            self.assertNotIn("参考预报", service.query_city("今天天气预报", **query)["answer"])

            clock.return_value += 61
            result = service.query_city("今天天气预报", **query)
            self.assertEqual(result["simulated_topics"], ["weather"])
            self.assertIn("参考预报", result["answer"])
            self.assertEqual(service.query_city("今天天气预报", citizen=True)["answer"], "暂无该区域的天气预报。")
            clock.return_value += 16
            result = service.query_city("今天天气预报", **query)
            self.assertEqual(result["simulated_topics"], [])
            self.assertEqual(result["live_coverage"], ["weather"])

    def test_traffic_mock_source_uses_the_same_switch_for_queries_and_observations(self):
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "test.sqlite3"), service_stub=True)
            query = {"citizen": True, "service_stub": True, "course_mode": True}
            source = "citysense-mock-traffic"
            service.update_source(source, {"enabled": False, "reason": "测试暂时关闭路况样本"}, "admin")
            result = service.query_city("漕溪北路路况", **query)
            self.assertIn("暂不可用", result["answer"])
            self.assertEqual(result["simulated_topics"], [])
            with self.assertRaisesRegex(ServiceError, "数据源已停用"):
                service.simulate_observation({"metric": "congestion_index", "value": 88}, "operator")
            service.update_source(source, {"enabled": True, "reason": "测试恢复启用路况样本"}, "admin")
            self.assertIn("traffic", service.query_city("漕溪北路路况", **query)["simulated_topics"])
            self.assertTrue(service.simulate_observation({"metric": "congestion_index", "value": 88}, "operator")["event"])

    @patch.dict(os.environ, {
        "CITYSENSE_AMAP_KEY": "", "CITYSENSE_FACILITY_FEED_URL": "", "CITYSENSE_TRANSIT_FEED_URL": "",
    })
    def test_remaining_query_fixtures_use_normal_entry_points_with_distinct_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "test.sqlite3"))
            for question, topic, name in (
                ("路口噪声", "noise_level", "榆湾路口"),
                ("附近河道水质", "water_oxygen", "云棠河段"),
                ("垃圾桶满溢", "waste_fill", "垃圾桶"),
                ("附近路灯用电", "lighting_power", "榆湾社区路灯组"),
                ("充电站有空位吗", "charging", "青杉路充电站"),
                ("附近图书馆座位", "library", "榆湾社区图书馆"),
                ("服务站窗口", "service", "云棠社区服务站"),
                ("M1线地铁到站", "metro_arrivals", "榆湾地铁站"),
            ):
                result = service.query_city(question, citizen=True, service_stub=True)
                self.assertIn(topic, result["simulated_topics"])
                self.assertNotIn(topic, result["live_coverage"])
                self.assertIn(name, result["answer"])
            service.update_source("citysense-mock-environment", {"enabled": False, "reason": "停用环境样本"}, "管理员")
            self.assertEqual(service.query_city("噪声", citizen=True, service_stub=True)["simulated_topics"], [])

            route = service.live_services.trip("徐家汇地铁站", "上海体育场", "drive", service_stub=True)
            self.assertTrue(route["simulated"])
            self.assertEqual(len(route["options"]), 2)
            reverse = service.live_services.trip("上海体育场", "徐家汇地铁站", "drive", service_stub=True)
            for forward, return_trip in zip(route["options"], reverse["options"]):
                self.assertGreater(forward["emissions_g_estimate"], 0)
                self.assertEqual(forward["geometry"], list(reversed(return_trip["geometry"])))
            self.assertEqual(service.live_services.trip("未知地名", "上海体育场", "drive", service_stub=True)["status"],
                             "unavailable")

    def test_course_snapshots_follow_local_demand_and_service_hours(self):
        morning = datetime(2026, 12, 21, 8, 30, tzinfo=LOCAL_TZ)
        afternoon = morning.replace(hour=14)
        night = morning.replace(hour=23)
        early = course_facility_snapshot(morning)
        self.assertEqual(early, course_facility_snapshot(morning + timedelta(seconds=25)))
        later = course_facility_snapshot(afternoon)
        self.assertNotEqual(
            [row["available"] for row in early["facilities"] if row["kind"] == "parking"],
            [row["available"] for row in later["facilities"] if row["kind"] == "parking"],
        )
        self.assertTrue(all(row["available"] >= 0 for row in later["facilities"]))
        night_sports = [row for row in course_facility_snapshot(night)["facilities"] if row["kind"] == "sports"]
        self.assertTrue(night_sports)
        self.assertTrue(all(datetime.fromisoformat(row["slot_start"]).date() > night.date() for row in night_sports))

    def test_course_bus_uses_the_same_routes_and_fixed_timetable_every_day(self):
        monday = datetime(2026, 12, 21, 8, 30, tzinfo=LOCAL_TZ)

        def times(now, stop="榆湾路口站"):
            return [row["arrival_at"] for row in course_bus_arrivals(now) if row["line"] == "9010路"
                    and row["stop"] == stop and row["direction"] == "开往云棠广场站"]

        first, second, third = scheduled = times(monday)
        self.assertEqual([time.strftime("%H:%M") for time in scheduled], ["08:41", "08:53", "09:05"])
        self.assertEqual(times(monday + timedelta(minutes=2)), scheduled)
        self.assertEqual(times(first + timedelta(seconds=1))[:2], [second, third])
        self.assertEqual(times(monday, "青杉路站")[0] + timedelta(minutes=5), first)
        saturday = monday + timedelta(days=5)
        self.assertEqual(times(saturday), [time + timedelta(days=5) for time in scheduled])
        late = monday.replace(hour=23, minute=30)
        self.assertEqual(times(late)[0], monday.replace(hour=6, minute=5) + timedelta(days=1))

    @patch.dict(os.environ, {
        "CITYSENSE_AMAP_KEY": "",
        "CITYSENSE_FACILITY_FEED_URL": "https://example.invalid/facilities",
        "CITYSENSE_TRANSIT_FEED_URL": "",
    })
    @patch("citysense.live_services._get_json")
    def test_service_stub_shows_synthetic_data_only_when_live_results_are_missing(self, fetch):
        fetch.return_value = {"facilities": [{
            "district": "徐汇区", "name": "已接入停车场", "kind": "parking", "available": 0,
            "updated_at": datetime.now(LOCAL_TZ).isoformat(),
        }]}
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "test.sqlite3"))
            parking = service.query_city("停车场还有车位吗", citizen=True, service_stub=True)
            self.assertEqual(parking["live_coverage"], ["parking"])
            self.assertEqual(parking["simulated_topics"], [])
            self.assertIn("已接入停车场 · 暂无空位", parking["answer"])
            service.live_services.facility_url = ""
            for question, topic, site in (
                ("停车场还有车位吗", "parking", "榆湾社区停车场"),
                ("体育场馆可订时段", "sports_booking", "榆湾体育馆羽毛球场"),
                ("公交到站", "bus_arrivals", "榆湾路口站"),
            ):
                query = service.query_city(question, citizen=True, service_stub=True)
                self.assertIn(topic, query["simulated_topics"])
                self.assertIn(site, query["answer"])
                self.assertNotIn("演练数据", query["answer"])
                self.assertTrue(query["simulated"])
                self.assertEqual(query["live_coverage"], [])
                normal = service.query_city(question, citizen=True)
                self.assertNotIn(site, normal["answer"])
                self.assertEqual(normal["simulated_topics"], [])
            bus = service.query_city("9010路青杉路站到站", citizen=True, service_stub=True)
            self.assertIn("9010路 · 青杉路站", bus["answer"])
            self.assertIn("计划", bus["answer"])
            self.assertNotIn("榆湾路口站", bus["answer"])

    @patch.dict(os.environ, {
        "CITYSENSE_TRANSIT_FEED_URL": "https://example.invalid/arrivals",
        "CITYSENSE_TRANSIT_FEED_TOKEN": "sandbox-token",
        "CITYSENSE_FACILITY_FEED_URL": "https://example.invalid/facilities",
    })
    @patch("citysense.live_services._get_json")
    def test_arrival_and_sports_booking_use_fresh_in_district_provider_data(self, fetch):
        now = datetime.now(LOCAL_TZ)
        fresh = {"line": "43路", "stop": "徐家汇", "direction": "虹漕南路",
                 "district": "徐汇区", "updated_at": now.isoformat(),
                 "arrival_at": (now + timedelta(minutes=3)).isoformat()}
        fetch.side_effect = [
            {"arrivals": [fresh, {**fresh, "line": "42路"},
                          {**fresh, "stop": "旧站点", "updated_at": (now - timedelta(minutes=3)).isoformat()},
                          {**fresh, "stop": "外区站点", "district": "黄浦区"}]},
            {"facilities": [{"district": "徐汇区", "name": "测试场馆", "kind": "sports", "available": 0,
                             "updated_at": now.isoformat(), "slot_start": (now + timedelta(hours=1)).isoformat(),
                             "slot_end": (now + timedelta(hours=2)).isoformat()}]},
        ]
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "test.sqlite3"))
            transit = service.query_city("43路公交到站", citizen=True)
            self.assertEqual(transit["live_coverage"], ["bus_arrivals"])
            self.assertIn("43路 · 徐家汇 · 虹漕南路 · 预计", transit["answer"])
            for invalid in ("42路", "旧站点", "外区站点"):
                self.assertNotIn(invalid, transit["answer"])
            self.assertEqual(fetch.call_args.kwargs["bearer_token"], "sandbox-token")
            self.assertEqual(service.query_city("22路公交到站", citizen=True)["live_coverage"], [])
            sports = service.query_city("附近体育场馆当天可订时段", citizen=True)
            self.assertEqual(sports["live_coverage"], ["sports_booking"])
            self.assertIn("暂无空位", sports["answer"])
            self.assertEqual(fetch.call_count, 2)

    @patch.dict(os.environ, {"CITYSENSE_AMAP_KEY": "test", "CITYSENSE_FACILITY_FEED_URL": ""})
    @patch("citysense.live_services._get_json")
    def test_public_services_use_parking_directory_and_official_entry_topics(self, fetch):
        valid = {"name": "演练停车场", "address": "演练道路", "location": "121.437387,31.193972", "adcode": "310104"}
        fetch.return_value = {
            "status": "1",
            "pois": [valid, valid, {**valid, "adcode": "310101"}, {**valid, "location": "not a coordinate"}],
        }
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "city.sqlite3"))
            parking = service.query_city("徐家汇附近有哪些停车场？", citizen=True)
            self.assertEqual(parking["parking_places"], [{key: valid[key] for key in ("name", "address", "location")}])
            self.assertEqual(parking["live_topics"], ["parking"])
            self.assertIn("上海停车", parking["answer"])
            params = parse_qs(urlsplit(fetch.call_args.args[0]).query)
            self.assertEqual(params["types"], ["150904"])
            self.assertEqual(service.query_city("附近停车场", citizen=True)["parking_places"], parking["parking_places"])
            self.assertEqual(fetch.call_count, 1)

            sports = service.query_city("徐家汇体育公园羽毛球几点开放？", citizen=True)
            self.assertIn("08:00–22:30", sports["answer"])
            self.assertEqual(sports["live_topics"], [])
            self.assertNotIn("久事体育", sports["answer"])
            transit = service.query_city("71路还有几分钟到？", citizen=True)
            self.assertIn("随申行", transit["answer"])
            self.assertEqual(transit["live_topics"], ["transit"])
            self.assertEqual(fetch.call_count, 1)

    @patch.dict(os.environ, {"CITYSENSE_AMAP_KEY": "test"})
    @patch("citysense.live_services._get_json", return_value={"status": "0"})
    def test_road_queries_fall_back_to_samples_without_mismatching_named_roads(self, fetch):
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "city.sqlite3"))
            regional = service.query_city("徐汇区路况", citizen=True, service_stub=True)
            self.assertEqual(regional["simulated_topics"], ["traffic"])
            self.assertEqual(regional["live_coverage"], [])
            selected = service.query_city("漕溪北路堵吗", citizen=True, service_stub=True)
            self.assertIn("漕溪北路", selected["answer"])
            self.assertNotIn("肇嘉浜路", selected["answer"])
            self.assertNotIn("暂时查不到", selected["answer"])
            unrelated = service.query_city("永安街路况", citizen=True, service_stub=True)
            self.assertEqual(unrelated["simulated_topics"], [])
            self.assertNotIn("漕溪北路", unrelated["answer"])
            before = fetch.call_count
            regional = service.query_city("徐汇区路况", citizen=True, service_stub=True, course_mode=True)
            self.assertIn("徐汇区路况", regional["answer"])
            self.assertEqual(fetch.call_count, before)

    @patch.dict(os.environ, {
        "CITYSENSE_AMAP_KEY": "test",
        "CITYSENSE_FACILITY_FEED_URL": "https://example.invalid/facilities",
        "CITYSENSE_FACILITY_FEED_TOKEN": "",
    })
    @patch("citysense.live_services._get_json")
    def test_citizen_results_use_live_sources_and_exclude_stale_facilities(self, fetch):
        now = datetime.now(timezone.utc)
        parking = {"district": "徐汇区", "kind": "parking", "available": 0}
        fetch.side_effect = [
            {"status": "1", "trafficinfo": {"evaluation": {"status": "2"}}},
            {"facilities": [
                {**parking, "name": "测试停车场", "updated_at": now.isoformat()},
                {**parking, "name": "已过期停车场", "updated_at": (now - timedelta(minutes=12)).isoformat()},
                {**parking, "name": "外区停车场", "district": "静安区", "updated_at": now.isoformat()},
            ]},
        ]
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "city.sqlite3"))
            traffic = service.query_city("漕溪北路堵吗", citizen=True)
            self.assertIn("漕溪北路 · 通行较慢", traffic["answer"])
            self.assertEqual(traffic["live_topics"], ["traffic"])
            params = parse_qs(urlsplit(fetch.call_args.args[0]).query)
            self.assertEqual(params["adcode"], ["310000"])
            service.query_city("漕溪北路堵吗", citizen=True)
            self.assertEqual(fetch.call_count, 1)

            facilities = service.query_city("停车场还有空位吗", citizen=True)
            self.assertIn("测试停车场 · 暂无空位", facilities["answer"])
            self.assertNotIn("已过期停车场", facilities["answer"])
            self.assertNotIn("外区停车场", facilities["answer"])
            library = service.query_city("图书馆还有空位吗", citizen=True)
            self.assertEqual(library["answer"], "暂未收到相关设施的空位信息。")
            self.assertEqual(fetch.call_count, 2)

    @patch.dict(os.environ, {"CITYSENSE_AMAP_KEY": "test"})
    @patch("citysense.live_services._get_json")
    def test_citizen_queries_accept_new_road_names_and_use_published_weather(self, fetch):
        report_time = datetime.now(LOCAL_TZ).replace(microsecond=0)
        fetch.side_effect = [
            {"status": "1", "trafficinfo": {"evaluation": {"status": "1"}}},
            {"status": "1", "trafficinfo": {"roads": [
                {"name": "天钥桥路", "status": "1"}, {"name": "天钥桥路", "status": "3"},
            ]}},
            {"status": "1", "lives": [
                {"adcode": "310104", "reporttime": str(report_time.replace(tzinfo=None)),
                 "weather": "阵雨", "temperature": "8"},
            ]},
        ]
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "city.sqlite3"))
            self.assertIn("天钥桥路 · 畅通", service.query_city("天钥桥路现在堵吗", citizen=True)["answer"])
            overview = service.query_city("徐汇区实时路况", citizen=True)["answer"]
            self.assertIn("天钥桥路 · 有路段拥堵", overview)
            self.assertEqual(overview.count("天钥桥路"), 1)
            self.assertIn("徐汇区实况 · 阵雨", service.query_city("现在天气怎么样", citizen=True)["answer"])
            self.assertEqual(service.live_services.current_weather()["observed_at"], report_time.isoformat())
            self.assertEqual(fetch.call_count, 3)
