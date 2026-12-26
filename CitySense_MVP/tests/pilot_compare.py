"""Compare the rule workflow and its optional model follow-up on the same synthetic cases."""

from argparse import ArgumentParser
from collections import Counter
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
from citysense.investigation_model import planning_candidates
from citysense.service import CitySenseService


SIGNALS = {
    "air": ("european_aqi", "open-meteo-air", "空气质量指标", "AQI", 132),
    "weather": ("wind_speed_10m", "open-meteo-weather", "风速", "m/s", 1.2),
    "traffic": ("congestion_index", "citysense-mock-traffic", "拥堵指数", "指数", 84),
    "resource": ("resource_occupancy", "citysense-mock-resources", "资源占用率", "%", 94),
}
CASES = {
    "normal": (
        ("ENVIRONMENT", ("air", "weather"), "air"),
        ("TRAFFIC", ("traffic", "weather"), "traffic"),
        ("RESOURCE", ("resource", "traffic"), "resource"),
    ),
    "missing": (
        ("ENVIRONMENT", ("air",), "onsite"),
        ("TRAFFIC", ("traffic",), "onsite"),
        ("RESOURCE", ("resource",), "onsite"),
    ),
    "cross_domain": (
        ("ENVIRONMENT", ("air", "weather", "traffic"), "weather"),
        ("TRAFFIC", ("traffic", "weather", "air"), "traffic"),
        ("RESOURCE", ("resource", "traffic"), "resource"),
    ),
}


def seed_case(database, group, index):
    category, signals, expected = CASES[group][index % len(CASES[group])]
    event_id = f"comparison-{group}-{index:02}"
    location = f"上海 · 徐汇区 · {event_id}"
    current = datetime.now(timezone.utc).isoformat()
    with database.transaction() as conn:
        for signal in signals:
            metric, source, label, unit, value = SIGNALS[signal]
            if group == "missing":
                source = "comparison-offline"
            if signal == "air":
                value += index % 6
            if group == "cross_domain" and category == "ENVIRONMENT" and signal == "traffic":
                value = 32 + index % 6
            conn.execute(
                "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) "
                "VALUES(?,?,?,?,?,?,?,?,'DEMO',1)",
                (f"{event_id}-{signal}", source, metric, label, value, unit, location, current),
            )
        metric, _, label, unit, value = SIGNALS[signals[0]]
        conn.execute(
            "INSERT INTO events(id,title,category,metric,value,unit,severity,status,location,summary,detected_at,updated_at,source_observation_id) "
            "VALUES(?,?,?,?,?,?,'HIGH','OPEN',?,'同案对照测试',?,?,?)",
            (event_id, label, category, metric, value, unit, location, current, current, f"{event_id}-{signals[0]}"),
        )
    return event_id, category, expected


def percentile(samples, key):
    values = sorted(row[key] for row in samples)
    return round(values[ceil(len(values) * .95) - 1], 2) if values else None


def evaluate(path, port):
    os.environ["CITYSENSE_LOCAL_PLANNER"] = "1"
    os.environ["CITYSENSE_PLANNER_PORT"] = str(port)
    database = Database(path)
    service = CitySenseService(database)
    with database.transaction() as conn:
        conn.execute("UPDATE observations SET observed_at='2000-01-01T00:00:00+00:00'")
        conn.execute(
            "INSERT INTO sources(id,name,kind,status,simulated,enabled,detail) "
            "VALUES('comparison-offline','对照故障源','mock','FALLBACK',1,0,'合成故障注入')"
        )

    rows = []
    for group in CASES:
        for index in range(20):
            event_id, category, expected = seed_case(database, group, index)
            start = perf_counter()
            before = service.investigate(event_id, "对照验收")
            first_ms = (perf_counter() - start) * 1000
            with database.reader() as conn:
                evidence = [
                    dict(row) for row in conn.execute(
                        "SELECT ev.id,o.metric FROM evidence ev JOIN observations o ON o.id=ev.source_ref "
                        "WHERE ev.investigation_id=? ORDER BY ev.rowid LIMIT 6",
                        (before["investigation"]["id"],),
                    )
                ]
            baseline = planning_candidates(category, evidence)[0]["code"]
            service.run_next_model_plan()
            after = service.get_event(event_id)
            total_ms = (perf_counter() - start) * 1000
            result = after["investigation"]["planning"]
            status = result["status"]
            ready = status == "ready"
            offered = result["code"] if ready else "onsite"
            references = set(result.get("evidence_ids", []))
            usable = ready and references <= {row["id"] for row in evidence} and (
                offered == "onsite" or bool(references and result.get("readings"))
            )
            assert after["status"] == "PENDING_APPROVAL" and not after["actions"]
            assert before["plans"] == after["plans"]
            assert before["investigation"]["assessment"] == after["investigation"]["assessment"]
            rows.append({
                "case": event_id, "group": group, "category": category, "rubric": expected,
                "rules_followup": baseline, "effective_agent_followup": offered, "agent_status": status,
                "valid_model_suggestion": usable, "rules_rubric_match": baseline == expected,
                "agent_rubric_match": offered == expected and (usable or not ready),
                "rules_first_ms": round(first_ms, 2), "agent_terminal_ms": round(total_ms, 2),
            })
        print(f"{group}: {len(rows)}/60 completed", flush=True)

    def summary(samples):
        return {
            "cases": len(samples),
            "rules_rubric_matches": sum(row["rules_rubric_match"] for row in samples),
            "agent_rubric_matches_with_fallback": sum(row["agent_rubric_match"] for row in samples),
            "valid_model_suggestions": sum(row["valid_model_suggestion"] for row in samples),
            "agent_status_counts": dict(Counter(row["agent_status"] for row in samples)),
            "rules_first_p95_ms": percentile(samples, "rules_first_ms"),
            "agent_terminal_p95_ms": percentile(samples, "agent_terminal_ms"),
            "valid_agent_terminal_p95_ms": percentile(
                [row for row in samples if row["valid_model_suggestion"]], "agent_terminal_ms",
            ),
        }

    return {
        "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scope": "synthetic_same_case_comparison",
        "rules_followup_definition": "First available allowed check; on-site review if none has evidence",
        "comparison_criterion": "Predeclared priority check for each synthetic case, not an independent accuracy label",
        "human_approval_preserved": len(rows), "actions_executed": 0, "total": summary(rows),
        "by_group": {group: summary([row for row in rows if row["group"] == group]) for group in CASES},
        "cases": rows,
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8092)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="citysense-rule-agent-compare-") as temp:
        report = evaluate(Path(temp) / "comparison.sqlite3", args.port)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value for key, value in report.items() if key != "cases"}, ensure_ascii=False, indent=2))
