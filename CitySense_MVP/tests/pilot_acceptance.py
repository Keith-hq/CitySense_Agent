"""Record read-only deployment and upstream coverage checks for CitySense."""

import argparse
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen


DEFAULT_CHECKS = {
    "air": "徐汇区空气质量",
    "weather": "徐汇区天气实况",
    "traffic": "天钥桥路堵吗",
    "parking": "徐家汇附近停车场还有空位吗",
    "sports": "徐家汇体育场馆实时空位",
    "sports_booking": "徐家汇体育场馆可订时段",
    "bus_arrivals": "徐汇区实时公交到站",
}


def request_json(origin: str, path: str, body: dict | None = None) -> dict:
    request = Request(
        f"{origin}{path}", data=json.dumps(body).encode("utf-8") if body is not None else None,
        headers={"Content-Type": "application/json", "Origin": origin},
    )
    with urlopen(request, timeout=12) as response:
        final = urlsplit(response.url)
        if (final.scheme, final.netloc) != (urlsplit(origin).scheme, urlsplit(origin).netloc):
            raise ValueError("Request was redirected outside the acceptance origin")
        value = json.load(response)
        if not isinstance(value, dict):
            raise ValueError("Expected a JSON object")
        return value


def measure(origin: str, topic: str, question: str, samples: int) -> dict:
    outcomes = {"live": 0, "unavailable": 0, "errors": 0}
    elapsed = []
    for _ in range(samples):
        started = time.monotonic()
        try:
            result = request_json(origin, "/api/citizen/query", {"question": question})
            outcome = "live" if topic in result["live_coverage"] else "unavailable"
        except (OSError, URLError, ValueError, KeyError, TypeError):
            outcome = "errors"
        elapsed.append(round((time.monotonic() - started) * 1000, 1))
        outcomes[outcome] += 1
    p95 = sorted(elapsed)[math.ceil(samples * 0.95) - 1]
    return {"question": question, **outcomes, "p95_ms": p95, "within_2_seconds": p95 < 2000}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--samples", type=int, choices=range(1, 61), default=5, metavar="1–60")
    parser.add_argument("--bus-query", default=DEFAULT_CHECKS["bus_arrivals"], help="Query a covered line and stop")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    parsed = urlsplit(args.url)
    local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment or (parsed.scheme != "https" and not (local and parsed.scheme == "http"))):
        parser.error("--url must be a bare HTTPS origin or a local HTTP origin")
    origin = args.url.rstrip("/")
    report = {"checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "origin": origin, "scope": "loopback" if local else "deployment_read_only",
              "samples_per_query": args.samples}
    try:
        health = request_json(origin, "/api/health")
        staff = request_json(origin, "/api/auth/session")
        report.update(service_healthy=health.get("status") == "ok", staff_mode=staff.get("mode") == "staff")
    except (OSError, ValueError):
        report.update(service_healthy=False, staff_mode=False)
    queries = {**DEFAULT_CHECKS, "bus_arrivals": args.bus_query}
    report["checks"] = {
        topic: measure(origin, topic, question, args.samples) for topic, question in queries.items()
    } if report["service_healthy"] else {}
    report["ready_for_field_validation"] = bool(
        not local and parsed.scheme == "https" and report["staff_mode"] and report["checks"]
        and all(check["live"] == args.samples and check["within_2_seconds"] for check in report["checks"].values())
    )
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if report["ready_for_field_validation"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
