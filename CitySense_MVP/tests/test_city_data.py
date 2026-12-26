import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from citysense.city_data import LOCAL_TZ, fetch_city_data, parse_shanghai_air, weather_description
from citysense.db import Database
from citysense.providers import ProviderUnavailable
from citysense.service import CitySenseService


class CityDataTests(unittest.TestCase):
    def test_citizen_air_uses_xuhui_publication_and_handles_missing_feed(self):
        now = datetime.now(LOCAL_TZ).replace(second=0, microsecond=0)
        then = now - timedelta(hours=1)
        page = (
            f'<div data-original-title="&lt;td&gt;徐汇区&lt;/td&gt;&lt;td&gt;{then:%m月%d日 %H:%M}&lt;/td&gt;'
            '&lt;td&gt;实时指数&lt;/td&gt;&lt;td&gt;质量评价&lt;/td&gt;&lt;td&gt;首要污染物&lt;/td&gt;'
            '&lt;td&gt;120&lt;/td&gt;&lt;td&gt;轻度污染&lt;/td&gt;"></div>'
        )
        reading = parse_shanghai_air(page, now)
        self.assertEqual(reading["shanghai_air_observed_at"], then.isoformat())
        with self.assertRaises(ValueError):
            parse_shanghai_air(page.replace("徐汇区", "静安区"), now)
        payload = {"live": True, "shanghai_air_live": True, "air_live": True, "weather_live": False,
                   "european_aqi": 145, **reading}
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / "city.sqlite3"), live_fetcher=lambda: payload)
            service.refresh_data("test")
            public = service.query_city("徐汇区空气质量", citizen=True)
            self.assertIn("轻度污染", public["answer"])
            self.assertNotIn("120", public["answer"])
            self.assertEqual(public["items"], [])
            payload["shanghai_air_live"] = False
            service.refresh_data("test")
            answer = service.query_city("徐汇区空气质量", citizen=True)["answer"]
            self.assertEqual(answer, "徐汇区空气质量暂未更新。")

    def test_weather_code_distinguishes_rain_and_missing(self):
        self.assertEqual(weather_description(0), '晴')
        self.assertEqual(weather_description(63), '中雨')
        self.assertEqual(weather_description(None), '未知天气代码')

    @patch('citysense.city_data._get_json')
    def test_partial_source_failure_keeps_weather_and_forecast(self, get_json):
        now = datetime.now(timezone(timedelta(hours=8))).replace(minute=0, second=0, microsecond=0)
        get_json.side_effect = [ProviderUnavailable('air down'), {
            'current': {'time': now.isoformat(), 'weather_code': 61, 'rain': 0, 'interval': 900},
            'hourly': {'time': [now.isoformat()], 'precipitation_probability': [70], 'weather_code': [63]},
            'daily': {'time': [now.date().isoformat()], 'precipitation_probability_max': [80]},
        }]
        result = fetch_city_data()
        self.assertFalse(result['air_live'])
        self.assertTrue(result['weather_live'])
        self.assertEqual(result['rain'], 0)
        self.assertEqual(result['weather_interval_seconds'], 900)
        self.assertEqual(result['forecast']['hourly'][0]['precipitation_probability'], 70)
        self.assertEqual(result['forecast']['hourly'][0]['weather_description'], '中雨')

    @patch('citysense.city_data._get_json', side_effect=ProviderUnavailable('offline'))
    def test_both_sources_unavailable(self, _get_json):
        with self.assertRaises(ProviderUnavailable):
            fetch_city_data()

    def test_local_query_preserves_weather_and_forecast_details(self):
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        payload = {'live': True, 'air_live': False, 'weather_live': True, 'weather_observed_at': now,
                   'weather_interval_seconds': 900, 'weather_code': 63, 'rain': 0.0, 'relative_humidity_2m': 76,
                   'forecast': {'hourly': [{'valid_at': now, 'precipitation_probability': 70}], 'daily': []}}
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / 'city.sqlite3'), live_fetcher=lambda: payload)
            result = service.refresh_data('test')
            self.assertTrue(result['live'])
            snapshot = service.bootstrap()
            rain = next(item for item in snapshot['observations'] if item['metric'] == 'rain')
            weather = next(item for item in snapshot['observations'] if item['metric'] == 'weather_code')
            self.assertEqual(rain['value'], 0)
            self.assertEqual(rain['interval_seconds'], 900)
            self.assertEqual(weather['description'], '中雨')
            self.assertTrue(snapshot['forecast']['current'])
            query = service.query_city('天气预报和降雨量')
            self.assertIn('降水概率 70%', query['answer'])
            self.assertIn('15 分钟累计', query['answer'])
            self.assertEqual(query['forecast']['hourly'][0]['precipitation_probability'], 70)
            rain_question = service.query_city('未来几小时会下雨吗')
            self.assertTrue(rain_question['answer'].startswith('未来几小时最高降水概率为 70%'))
            self.assertEqual(rain_question['items'], [])
            humidity = service.query_city('湿度多少')
            self.assertEqual([item['metric'] for item in humidity['items']], ['relative_humidity_2m'])
            service.live_fetcher = lambda: {'live': False, 'air_live': False, 'weather_live': False}
            service.refresh_data('test')
            self.assertFalse(service.bootstrap()['forecast']['current'])
            self.assertEqual(next(item for item in service.bootstrap()['observations'] if item['metric'] == 'rain')['value'], 0)
            self.assertIn('天气预报可能已过期', service.query_city('天气预报')['answer'])

    def test_live_air_replaces_fixture_and_repeated_slots_do_not_retrigger(self):
        shanghai = timezone(timedelta(hours=8))
        observed = datetime.now(shanghai).replace(microsecond=0) - timedelta(minutes=40)
        payload = {
            'live': True, 'air_live': True, 'weather_live': False,
            'air_observed_at': observed.isoformat(), 'european_aqi': 145.0,
        }
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / 'city.sqlite3'), live_fetcher=lambda: payload)
            self.assertEqual(len(service.refresh_data('test')['observations']), 1)
            aqi = next(item for item in service.bootstrap()['observations'] if item['metric'] == 'european_aqi')
            self.assertTrue(aqi['current'])
            self.assertFalse(aqi['simulated'])
            self.assertEqual(aqi['value'], 145.0)
            self.assertEqual(aqi['aqi_category'], '极差')
            with service.db.transaction() as conn:
                conn.execute("UPDATE events SET detected_at=? WHERE source_observation_id=?", (observed.astimezone(timezone.utc).isoformat(), aqi['id']))

            payload['air_observed_at'] = observed.astimezone(timezone.utc).isoformat()
            self.assertEqual(service.refresh_data('test')['observations'], [])
            payload['european_aqi'] = 146.0
            self.assertEqual(len(service.refresh_data('test')['observations']), 1)
            payload['air_observed_at'] = (observed - timedelta(hours=1)).isoformat()
            self.assertEqual(service.refresh_data('test')['observations'], [])
            with service.db.reader() as conn:
                count = conn.execute("SELECT COUNT(*) FROM events e JOIN observations o ON o.id=e.source_observation_id WHERE o.simulated=0").fetchone()[0]
            self.assertEqual(count, 1)

            payload.update(live=False, air_live=False)
            service.refresh_data('test')
            aqi = next(item for item in service.query_city('徐汇区空气质量')['items'] if item['metric'] == 'european_aqi')
            self.assertEqual(aqi['value'], 146.0)
            self.assertFalse(aqi['current'])
            self.assertFalse(aqi['simulated'])

    def test_stale_live_air_is_archived_without_a_new_event(self):
        payload = {
            'live': True, 'air_live': True, 'weather_live': False, 'european_aqi': 160,
            'air_observed_at': (datetime.now(timezone.utc) - timedelta(hours=4)).isoformat(),
        }
        with tempfile.TemporaryDirectory() as directory:
            service = CitySenseService(Database(Path(directory) / 'city.sqlite3'), live_fetcher=lambda: payload)
            initial_event_ids = {row['id'] for row in service.list_events()}
            self.assertEqual(len(service.refresh_data('test')['observations']), 1)
            aqi = next(item for item in service.bootstrap()['observations'] if item['metric'] == 'european_aqi')
            self.assertFalse(aqi['current'])
            self.assertEqual({row['id'] for row in service.list_events()}, initial_event_ids)


if __name__ == '__main__':
    unittest.main()
