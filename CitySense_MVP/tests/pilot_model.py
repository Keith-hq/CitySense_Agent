"""Measure local planning with a fixed synthetic case set and an isolated database."""

from argparse import ArgumentParser
from datetime import datetime, timezone
import json
from math import ceil
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citysense.db import Database
from citysense.service import CitySenseService


def evaluate(path, count, port):
    os.environ["CITYSENSE_LOCAL_PLANNER"] = "1"
    os.environ["CITYSENSE_PLANNER_PORT"] = str(port)
    database = Database(path)
    service = CitySenseService(database)
    samples = []
    kinds = {
        "ENVIRONMENT": ("european_aqi", "open-meteo-air", "空气质量", "AQI"),
        "TRAFFIC": ("congestion_index", "citysense-mock-traffic", "交通拥堵", "指数"),
        "RESOURCE": ("resource_occupancy", "citysense-mock-resources", "资源占用", "%"),
    }
    for i in range(count):
        category = tuple(kinds)[i % len(kinds)]
        metric, source, label, unit = kinds[category]
        now = datetime.now(timezone.utc).isoformat()
        location = f"上海 · 徐汇区 · 验收点{i}"
        value = (78 + i % 23) if metric != "european_aqi" else (105 + i)
        with database.transaction() as conn:
            conn.execute(
                "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) "
                "VALUES(?,?,?,?,?,?,?,?,'DEMO',1)",
                (f"test-obs-{i}", source, metric, label, value, unit, location, now),
            )
            conn.execute(
                "INSERT INTO events(id,title,category,metric,value,unit,severity,status,location,summary,detected_at,updated_at,source_observation_id) "
                "VALUES(?,?,?,?,?,?,'HIGH','OPEN',?,'合成验收案例',?,?,?)",
                (f"test-evt-{i}", label, category, metric, value, unit, location, now, now, f"test-obs-{i}"),
            )
        start = perf_counter()
        initial = service.investigate(f"test-evt-{i}", "本地验收")
        first = perf_counter()
        service.run_next_model_plan()
        event = service.get_event(f"test-evt-{i}")
        total = perf_counter()
        planning = event["investigation"]["planning"]
        allowed_refs = {item["id"] for item in event["evidence"]}
        valid = planning.get("status") == "ready" and set(planning["evidence_ids"]) <= allowed_refs
        assert event["status"] == "PENDING_APPROVAL" and not event["actions"]
        assert initial["plans"] and initial["evidence"]
        samples.append({"status": planning.get("status"), "code": planning.get("code"), "valid": valid,
                        "first_ms": round((first-start)*1000, 2), "total_ms": round((total-start)*1000, 2)})
        if (i+1) % 20 == 0:
            print(f"{i+1}/{count} model cases", flush=True)
    valid = [case for case in samples if case["valid"]]

    def p95(rows, field):
        values = sorted(case[field] for case in rows)
        return values[ceil(len(values)*.95)-1] if values else None

    return {"cases": count, "valid": len(valid), "degraded_or_invalid": count-len(valid),
            "reviewable_plan_p95_ms": p95(samples, "first_ms"), "valid_plans_p95_ms": p95(valid, "total_ms"),
            "terminal_p95_ms": p95(samples, "total_ms"),
            "selections": {code: sum(case["code"] == code for case in valid)
                           for code in sorted({case["code"] for case in valid})}}


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--cases", type=int, default=100)
    parser.add_argument("--port", type=int, default=8092)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="citysense-planner-test-") as temp:
        report = evaluate(Path(temp) / "evaluation.sqlite3", args.cases, args.port)
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
