import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from citysense.db import Database
from citysense.llm import ModelUnavailable, answer_city_question
from citysense.service import CitySenseService


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = CitySenseService(Database(Path(self.temp.name) / 'test.sqlite3'))

    def tearDown(self):
        self.temp.cleanup()

    def test_query_uses_local_data_without_sending_or_echoing_user_text(self):
        with patch('citysense.llm.load_settings') as settings, patch('citysense.llm.build_opener') as opener:
            result = self.service.query_city('查询空气质量，我的联系方式为 demo@example.invalid')
        settings.assert_not_called()
        opener.assert_not_called()
        self.assertEqual(result['mode'], 'local')
        self.assertIn('AQI', result['answer'])
        self.assertIn('演示数据', result['answer'])
        self.assertNotIn('demo@example.invalid', result['answer'])
        self.assertFalse(any(item['metric'] == 'congestion_index' for item in result['items']))
        self.assertIsNone(result['forecast'])

    def test_unsupported_question_prompts_for_a_supported_topic(self):
        result = self.service.query_city('帮我订餐')
        self.assertIn('请选择', result['answer'])
        self.assertNotIn('帮我订餐', result['answer'])
        self.assertEqual(result['items'], [])

    def test_provider_request_uses_data_and_does_not_follow_redirects(self):
        settings = {'api_key': 'test-secret', 'base_url': 'https://example.com/v1', 'model': 'test-model'}
        response = io.BytesIO(json.dumps({'choices': [{'message': {'content': '模型回答'}}]}, ensure_ascii=False).encode())
        with patch('citysense.llm.load_settings', return_value=settings), patch('citysense.llm.build_opener') as opener:
            opener.return_value.open.return_value = response
            result = answer_city_question('空气怎么样？', [{'label': 'AQI', 'simulated': True}])
        request = opener.return_value.open.call_args.args[0]
        payload = json.loads(request.data)
        self.assertEqual(result, '模型回答')
        self.assertIn('空气怎么样', payload['messages'][1]['content'])
        self.assertIn('AQI', payload['messages'][1]['content'])
        self.assertEqual(request.full_url, 'https://example.com/v1/chat/completions')

    def test_authentication_failure_does_not_expose_key(self):
        settings = {'api_key': 'test-secret', 'base_url': 'https://example.com/v1', 'model': 'test-model'}
        error = HTTPError('https://example.com/v1/chat/completions', 401, 'bad key', {}, None)
        with patch('citysense.llm.load_settings', return_value=settings), patch('citysense.llm.build_opener') as opener:
            opener.return_value.open.side_effect = error
            with self.assertRaises(ModelUnavailable) as raised:
                answer_city_question('天气？', [])
        self.assertNotIn('test-secret', str(raised.exception))


if __name__ == '__main__':
    unittest.main()
