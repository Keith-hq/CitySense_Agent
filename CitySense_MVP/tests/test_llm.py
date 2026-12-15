import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from citysense.db import Database
from citysense.llm import ModelUnavailable, answer_city_question
from citysense.service import CitySenseService, ServiceError


class ModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.service = CitySenseService(Database(Path(self.temp.name) / 'test.sqlite3'))

    def tearDown(self):
        self.temp.cleanup()

    def test_query_passes_observations_and_propagates_model_answer(self):
        with patch('citysense.service.answer_city_question', return_value='这是模型的回答') as answer:
            result = self.service.query_city('出门要注意什么？')
        self.assertEqual(result['answer'], '这是模型的回答')
        self.assertEqual(result['mode'], 'model')
        self.assertTrue(result['items'])
        self.assertTrue(all('current' in item and 'simulated' in item for item in answer.call_args.args[1]))

    def test_unavailable_model_is_visible_and_does_not_fall_back(self):
        with patch('citysense.service.answer_city_question', side_effect=ModelUnavailable('连接失败')):
            with self.assertRaises(ServiceError) as raised:
                self.service.query_city('天气怎么样？')
        self.assertEqual(raised.exception.status, 503)
        self.assertIn('连接失败', str(raised.exception))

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
