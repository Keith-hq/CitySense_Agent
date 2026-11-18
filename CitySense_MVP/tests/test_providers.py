import unittest
from unittest.mock import patch

from citysense.providers import fetch_open_meteo


class ProviderTests(unittest.TestCase):
    @patch(
        "citysense.providers._get_json",
        side_effect=[
            {"current": {"time": "2026-11-18T12:00", "european_aqi": 36, "pm2_5": None}},
            {"current": {"time": "2026-11-18T12:00", "temperature_2m": None, "wind_speed_10m": 0, "weather_code": None}},
        ],
    )
    def test_missing_provider_values_remain_missing_and_zero_is_preserved(self, _get_json):
        result = fetch_open_meteo()
        self.assertTrue(result["live"])
        self.assertTrue(result["observed_at"].endswith("+08:00"))
        self.assertEqual(result["european_aqi"], 36.0)
        self.assertIsNone(result["pm2_5"])
        self.assertIsNone(result["temperature_2m"])
        self.assertEqual(result["wind_speed_10m"], 0.0)
        self.assertIsNone(result["weather_code"])


if __name__ == "__main__":
    unittest.main()
