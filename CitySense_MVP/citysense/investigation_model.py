"""A bounded planner that can only select a predefined evidence check."""

from http.client import HTTPConnection, HTTPException
import json
import os


CHECKS = {
    "ENVIRONMENT": (
        ("air", "复核同区空气质量发布时间与变化", ("china_aqi", "european_aqi", "pm2_5")),
        ("weather", "核对天气背景与扩散条件", ("wind_speed_10m",)),
        ("traffic", "核对同期交通异常", ("traffic_slow_share", "congestion_index")),
    ),
    "TRAFFIC": (
        ("traffic", "核对相邻路段的通行情况", ("traffic_slow_share", "congestion_index")),
        ("weather", "核对同期天气对通行的影响线索", ("wind_speed_10m",)),
        ("air", "核对同期环境变化作为背景", ("china_aqi", "european_aqi")),
    ),
    "RESOURCE": (
        ("resource", "请设施方复核容量及可用量", ("resource_occupancy",)),
        ("traffic", "核对周边通行条件", ("traffic_slow_share", "congestion_index")),
    ),
}


def planning_candidates(category: str, evidence: list[dict]) -> list[dict]:
    checks = CHECKS.get(category, ())
    result = []
    for code, label, metrics in checks:
        supporting = [item["id"] for item in evidence if item["metric"] in metrics]
        if supporting:
            result.append({"code": code, "label": label, "evidence_ids": supporting})
    result.append({"code": "onsite", "label": "请值班人员核验现场并补齐缺失证据", "evidence_ids": []})
    return result


def choose_check(category: str, evidence: list[dict], duration: float = 10) -> dict:
    candidates = planning_candidates(category, evidence)
    if not evidence or len(candidates) < 2:
        return {"status": "skipped", "message": "公共观测不足，保留既有调查与人工核验。"}
    payload = {
        "category": category,
        "evidence": [{key: row[key] for key in ("metric", "value", "simulated")} for row in evidence[:6]],
        "options": [item["label"] for item in candidates],
    }
    connection = None
    try:
        port = int(os.environ.get("CITYSENSE_PLANNER_PORT", "8092"))
        connection = HTTPConnection("127.0.0.1", port, timeout=duration)
        connection.request("POST", "/choose", json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError("planner unavailable")
        reading = json.loads(response.read(8192))
        index, tokens = reading["index"], reading["input_tokens"]
        if type(index) is not int or not 0 <= index < len(candidates) or type(tokens) is not int or not 0 < tokens <= 8000:
            raise ValueError("planner schema")
        return {"status": "ready", "model": "Qwen2.5-0.5B-Instruct", "input_tokens": tokens,
                "output_tokens": 1, **candidates[index]}
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        return {"status": "degraded", "message": "本地模型暂不可用，已保留规则调查结果。"}
    finally:
        if connection:
            connection.close()
