"""Evaluate the shipped detection rules on frozen synthetic observation windows."""

import csv
from argparse import ArgumentParser
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from math import sqrt
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citysense.db import Database
from citysense.service import CitySenseService


FIXTURE = Path(__file__).with_name("fixtures") / "alert_windows.csv"
SIGNALS = {
    "air": ("european_aqi", "open-meteo-air", "空气质量指标", "AQI"),
    "traffic": ("congestion_index", "citysense-mock-traffic", "拥堵指数", "指数"),
    "resources": ("resource_occupancy", "citysense-mock-resources", "资源占用率", "%"),
}


def proportion(successes, total):
    if not total:
        return None
    rate = successes / total
    z = 1.96
    denominator = 1 + z * z / total
    middle = (rate + z * z / (2 * total)) / denominator
    half = z * sqrt((rate * (1 - rate) + z * z / (4 * total)) / total) / denominator
    return {"value": round(rate, 4), "wilson_95": [round(max(0, middle - half), 4), round(min(1, middle + half), 4)]}


def summarize(cases, prediction_field):
    matrix = Counter((row["expected_alert"], row[prediction_field]) for row in cases)
    tp, fp, fn, tn = (matrix[(True, True)], matrix[(False, True)], matrix[(True, False)], matrix[(False, False)])
    return {
        "windows": len(cases), "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": proportion(tp, tp + fp), "recall": proportion(tp, tp + fn),
    }


def run_windows(database):
    service = CitySenseService(database)
    with FIXTURE.open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    assert len(rows) == len({row["id"] for row in rows}) == 100
    assert Counter(row["expected_alert"] for row in rows) == {"1": 50, "0": 50}
    assert {row["domain"] for row in rows} == set(SIGNALS)
    windows = []
    now = datetime.now(timezone.utc)
    with database.transaction() as connection:
        rules = {row["metric"]: row["threshold"] for row in connection.execute(
            "SELECT metric,threshold FROM rules WHERE enabled=1"
        )}
        for row in rows:
            window_id = row["id"]
            metric, source_id, label, unit = SIGNALS[row["domain"]]
            values = [float(row[f"reading_{index}"]) for index in range(1, 5)]
            if row["domain"] == "resources":
                assert all(0 <= value <= 100 for value in values)
            location = f"上海 · 徐汇区 · 课程验证点-{window_id}"
            created_at = None
            for index, value in enumerate(values, start=1):
                observation_id = f"p4-{window_id}-{index}"
                observed_at = (now - timedelta(minutes=10 * (4 - index))).isoformat()
                connection.execute(
                    "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) "
                    "VALUES(?,?,?,?,?,?,?,?,'SIMULATED',1)",
                    (observation_id, source_id, metric, label, value, unit, location, observed_at),
                )
                result = service._detect_event(connection, observation_id, "P4 课程验收")
                if result and result["created"]:
                    assert created_at is None, "A single window shouldn't open multiple events."
                    created_at = index
            threshold = rules[metric]
            windows.append({
                "id": window_id, "domain": row["domain"], "scenario": row["scenario"],
                "expected_alert": row["expected_alert"] == "1", "readings": values, "threshold": threshold,
                "rule_alert": created_at is not None, "first_rule_alert_sample": created_at,
                "two_consecutive_alert": any(a > threshold and b > threshold for a, b in zip(values, values[1:])),
            })
    return windows


def evaluate():
    with TemporaryDirectory(prefix="citysense-p4-") as directory:
        windows = run_windows(Database(Path(directory) / "evaluation.sqlite3"))
    cohorts = {"all": windows}
    cohorts.update({domain: [row for row in windows if row["domain"] == domain] for domain in SIGNALS})
    return {
        "protocol": "Frozen synthetic evaluation windows with separate scenario labels, four 10-minute samples per window.",
        "fixture_sha256": sha256(FIXTURE.read_text(encoding="utf-8").encode("utf-8")).hexdigest(),
        "rule": {name: summarize(rows, "rule_alert") for name, rows in cohorts.items()},
        "two_consecutive_counterfactual": {name: summarize(rows, "two_consecutive_alert") for name, rows in cohorts.items()},
        "cases": windows,
    }


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    data = json.dumps(evaluate(), ensure_ascii=False, indent=2) + "\n"
    if options.output:
        options.output.write_text(data, encoding="utf-8")
    else:
        print(data, end="")
