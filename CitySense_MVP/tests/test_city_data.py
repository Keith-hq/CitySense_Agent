import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from citysense.city_data import fetch_city_data, weather_description
from citysense.db import Database
from citysense.providers import ProviderUnavailable
from citysense.service import CitySenseService


class CityDataTests(unittest.TestCase):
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

    def test_refresh_and_query_pass_weather_and_forecast(self):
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
            with patch('citysense.service.answer_city_question', return_value='ok') as answer:
                service.query_city('今天会下雨吗？')
            self.assertEqual(answer.call_args.args[2]['hourly'][0]['precipitation_probability'], 70)
            service.live_fetcher = lambda: {'live': False, 'air_live': False, 'weather_live': False}
            service.refresh_data('test')
            self.assertFalse(service.bootstrap()['forecast']['current'])
            self.assertEqual(next(item for item in service.bootstrap()['observations'] if item['metric'] == 'rain')['value'], 0)


if __name__ == '__main__':
    unittest.main()
