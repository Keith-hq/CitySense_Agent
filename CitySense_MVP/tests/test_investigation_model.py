import json
import unittest
from unittest.mock import patch

from citysense.investigation_model import choose_check


class InvestigationModelTests(unittest.TestCase):
    @patch("citysense.investigation_model.HTTPConnection")
    def test_only_an_allowed_check_and_its_evidence_are_returned(self, connect):
        connection = connect.return_value
        response = connection.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"index":0,"input_tokens":120,"label":"external arbitrary text"}'
        result = choose_check("ENVIRONMENT", [
            {"id": "internal-reference", "metric": "china_aqi", "value": 123, "simulated": False,
             "location": "地点不随模型请求传送"},
        ])
        self.assertEqual(result["evidence_ids"], ["internal-reference"])
        self.assertEqual(result["label"], "复核同区空气质量发布时间与变化")
        request = json.loads(connection.request.call_args.args[2])
        self.assertEqual(set(request["evidence"][0]), {"metric", "value", "simulated"})

    @patch("citysense.investigation_model.HTTPConnection")
    def test_model_failure_and_out_of_bounds_choice_fall_back(self, connect):
        connect.return_value.request.side_effect = TimeoutError
        data = [{"id": "e1", "metric": "china_aqi", "value": 120, "simulated": False}]
        self.assertEqual(choose_check("ENVIRONMENT", data)["status"], "degraded")
        connect.return_value.request.side_effect = None
        response = connect.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"index":-1,"input_tokens":120}'
        self.assertEqual(choose_check("ENVIRONMENT", data)["status"], "degraded")
        self.assertEqual(choose_check("ENVIRONMENT", [])["status"], "skipped")
