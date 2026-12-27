"""Prepare an isolated 30-day data set and measure the pilot HTTP workload."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from getpass import getpass
from http.cookies import SimpleCookie
import json
import math
import os
from pathlib import Path
import sys
from threading import Event, Thread
from time import monotonic, sleep
from urllib.request import Request, urlopen
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from citysense.db import Database


def prepare(path):
    if path.exists():
        raise SystemExit("Choose a new path for the synthetic database.")
    db = Database(path)
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO sources(id,name,kind,status,simulated) VALUES('pilot-test','Synthetic pilot test','benchmark','ONLINE',1)"
        )
    for day in range(30):
        with db.transaction() as conn:
            conn.execute(
                """
                WITH RECURSIVE points(i) AS (
                    VALUES(0) UNION ALL SELECT i+1 FROM points WHERE i<299
                ), blocks(slot) AS (
                    VALUES(0) UNION ALL SELECT slot+1 FROM blocks WHERE slot<287
                )
                INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated)
                SELECT printf('load-%d-%d-%d',?,slot,i),'pilot-test',
                    CASE i%3 WHEN 0 THEN 'china_aqi' WHEN 1 THEN 'temperature_2m' ELSE 'congestion_index' END,
                    'Synthetic historical sample', 10+(i+slot)%35,'test-unit',
                    printf('上海 · 徐汇区 · 测试点%d',i/3),
                    strftime('%Y-%m-%dT%H:%M:%S+00:00','now',printf('-%d minutes',(?*288+slot+1)*5)),
                    'SIMULATED',1 FROM points CROSS JOIN blocks
                """,
                (day, day),
            )
        if (day + 1) % 5 == 0:
            print(f"Prepared {day+1}/30 days", flush=True)
    with db.reader() as conn:
        print("Synthetic observations:", conn.execute("SELECT count(*) FROM observations WHERE source_id='pilot-test'").fetchone()[0], flush=True)


def sample(index, origin, report_session):
    if index % 20 == 0:
        name, path, body = "report", "/api/reports", {
            "issue_type": "道路设施", "description": "合成验收报告，仅供负载测试。", "location": "验收测试路口",
            "confirmed": True, "idempotency_key": str(uuid4()),
        }
    elif index % 4 == 0:
        name, path, body = "bootstrap", "/api/bootstrap", None
    else:
        name, path, body = "query", "/api/citizen/query", {"question": "徐汇区空气质量怎么样"}
    data = json.dumps(body).encode() if body else None
    headers = {"Content-Type": "application/json", "Origin": origin}
    if name == "report":
        headers.update(report_session)
    request = Request(origin + path, data=data, headers=headers)
    start = monotonic()
    succeeded = False
    try:
        with urlopen(request, timeout=8) as response:
            payload = json.load(response)
        succeeded = {"query": "answer", "bootstrap": "observations", "report": "event_id"}[name] in payload
    except (OSError, ValueError):
        pass
    return name, round((monotonic()-start)*1000, 2), succeeded


def ingest(path, stop):
    db = Database(path)
    while not stop.is_set():
        now = datetime.now(timezone.utc).isoformat()
        with db.transaction() as conn:
            conn.execute(
                "INSERT INTO observations(id,source_id,metric,label,value,unit,location,observed_at,quality,simulated) "
                "VALUES(?,'pilot-test','temperature_2m','Synthetic ingest',12,'°C','上海 · 徐汇区',?,'SIMULATED',1)",
                (str(uuid4()), now),
            )
        stop.wait(1)


def statistics(samples):
    values = sorted(duration for _, duration, _ in samples)
    return {"requests": len(values), "errors": sum(not ok for _, _, ok in samples),
            **{f"p{p}_ms": values[max(0, math.ceil(len(values)*p/100)-1)] for p in (50, 95, 99)}}


def load(args):
    if args.origin not in {f"http://127.0.0.1:{args.port}", f"http://localhost:{args.port}"}:
        raise SystemExit("This fixture only targets the specified local pilot server.")
    with Database(args.db).reader() as conn:
        if not conn.execute("SELECT 1 FROM sources WHERE id='pilot-test'").fetchone():
            raise SystemExit("Use the isolated database created by prepare.")
    password = os.environ.get("CITYSENSE_TEST_CITIZEN_PASSWORD") or getpass("验收市民账号密码: ")
    login = Request(args.origin + "/api/auth/login", data=json.dumps({"username": args.citizen, "password": password}).encode(),
                    headers={"Origin": args.origin, "Content-Type": "application/json"})
    with urlopen(login, timeout=8) as response:
        account = json.load(response)["account"]
        if account["role"] != "citizen":
            raise SystemExit("Use a citizen account for the report workload.")
        cookies = SimpleCookie(response.headers["Set-Cookie"])
        report_session = {"Cookie": "; ".join(f"{name}={value.coded_value}" for name, value in cookies.items()),
                          "X-CitySense-CSRF": account["csrf"]}
    stop = Event()
    worker = Thread(target=ingest, args=(args.db, stop), daemon=True)
    worker.start()
    futures, samples = set(), []
    total = args.seconds * args.qps
    dropped = 0
    start = monotonic()
    try:
        with ThreadPoolExecutor(max_workers=32) as pool:
            for i in range(total):
                delay = start + i/args.qps - monotonic()
                if delay > 0:
                    sleep(delay)
                done = {task for task in futures if task.done()}
                samples.extend(task.result() for task in done)
                futures.difference_update(done)
                if len(futures) < 150:
                    futures.add(pool.submit(sample, i, args.origin, report_session))
                else:
                    dropped += 1
                if i and i % (args.qps * 60) == 0:
                    print(f"{i//(args.qps*60)} min | {len(samples)} completed | {dropped} dropped", flush=True)
            samples.extend(task.result() for task in futures)
    finally:
        stop.set()
        worker.join()
    report = {
        "scheduled_requests": total, "target_qps": args.qps, "duration_seconds": round(monotonic()-start, 2),
        "dropped": dropped, "http": statistics(samples),
        "by_route": {name: statistics([row for row in samples if row[0] == name]) for name in ("query","bootstrap","report")},
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    print(rendered)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "load"))
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8016)
    parser.add_argument("--origin", default="http://127.0.0.1:8016")
    parser.add_argument("--seconds", type=int, default=1800)
    parser.add_argument("--qps", type=int, default=50)
    parser.add_argument("--citizen", default="load-citizen")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        prepare(args.db)
    else:
        load(args)


if __name__ == "__main__":
    main()
