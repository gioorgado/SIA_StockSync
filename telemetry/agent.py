"""Telemetry agent: sends device readings to the Equipment service.

  python telemetry/agent.py --simulate          # demo: three seeded devices, every 10 seconds
  python telemetry/agent.py --simulate --once   # one round, then exit
  python telemetry/agent.py --device EQ-POS-01  # this computer's real CPU temp, disk, memory, latency

Readings that can't be sent (Equipment down) are kept in a local JSON file and sent, oldest first,
once Equipment is back. Each reading has its own idempotency key, so resending is safe."""
import argparse
import json
import os
import random
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import httpx  # noqa: E402

from common.config import env  # noqa: E402

QUEUE_FILE = env("TELEMETRY_QUEUE", "data/telemetry_queue.json")


def equipment_url() -> str:
    return env("EQUIPMENT_URL", "http://127.0.0.1:8004")


# ---------- local queue ----------

def load_queue() -> list:
    try:
        with open(QUEUE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return []


def save_queue(queue: list):
    os.makedirs(os.path.dirname(QUEUE_FILE) or ".", exist_ok=True)
    with open(QUEUE_FILE, "w", encoding="utf-8") as f:
        json.dump(queue, f)


def make_reading(device_id: str, metrics: dict) -> dict:
    stamp = datetime.now(timezone.utc)
    return {"deviceId": device_id, "idempotencyKey": f"{device_id}-{stamp:%Y%m%dT%H%M%S}",
            "body": {"recordedAt": stamp.isoformat(timespec="seconds"), "metrics": metrics}}


def flush(queue: list) -> list:
    """Send queued readings oldest first. Stop at the first one that can't be delivered."""
    headers = {"X-API-Key": env("EQUIPMENT_API_KEY")}
    while queue:
        r = queue[0]
        try:
            resp = httpx.post(f"{equipment_url()}/api/v1/equipment/{r['deviceId']}/telemetry", json=r["body"],
                              headers={**headers, "Idempotency-Key": r["idempotencyKey"]}, timeout=5.0)
        except httpx.HTTPError as exc:
            print(f"Equipment unreachable ({exc.__class__.__name__}); {len(queue)} reading(s) kept for later")
            break
        if resp.status_code >= 500:
            print(f"Equipment answered {resp.status_code}; {len(queue)} reading(s) kept for later")
            break
        if resp.status_code >= 400:
            print(f"Dropped reading {r['idempotencyKey']}: {resp.status_code} {resp.text}")
        else:
            print(f"Sent {r['idempotencyKey']}: {resp.status_code} {resp.json().get('readingId')}")
        queue.pop(0)
    return queue


def send(readings: list):
    queue = load_queue() + readings
    save_queue(flush(queue))


# ---------- simulation ----------

def simulated(step: int) -> list:
    """EQ-POS-01 stays healthy; EQ-POS-02 gets worse over ~30 readings; EQ-PRN-01 is failing."""
    j = lambda spread: random.uniform(-spread, spread)  # noqa: E731
    t = min(step, 30) / 30  # 0 → 1 over 30 readings
    return [
        make_reading("EQ-POS-01", {
            "cpuTempC": round(52 + j(3), 1), "diskUsedPct": round(41 + j(1), 1), "memoryUsedPct": round(50 + j(5), 1),
            "latencyMs": round(25 + j(8)), "packetLossPct": 0.0, "unplannedReboots7d": 0,
            "transactionErrorPct": 0.1, "scannerFailRatePct": round(1 + j(0.5), 1)}),
        make_reading("EQ-POS-02", {
            "cpuTempC": round(58 + 34 * t + j(1), 1), "diskUsedPct": round(62 + 32 * t, 1),
            "memoryUsedPct": round(68 + 26 * t + j(1), 1), "latencyMs": round(40 + 340 * t + j(5)),
            "packetLossPct": round(0.3 + 4 * t, 2), "unplannedReboots7d": int(round(5 * t)),
            "transactionErrorPct": round(0.3 + 2.6 * t, 2), "scannerFailRatePct": round(1.5 + 10 * t, 1)}),
        make_reading("EQ-PRN-01", {
            "printerErrors24h": random.randint(9, 12), "unplannedReboots7d": 1}),
    ]


def real_metrics() -> dict:
    import psutil
    metrics = {"diskUsedPct": psutil.disk_usage(os.path.abspath(os.sep)).percent,
               "memoryUsedPct": psutil.virtual_memory().percent}
    temps = getattr(psutil, "sensors_temperatures", lambda: {})() or {}
    readings = [t.current for group in temps.values() for t in group if t.current]
    if readings:
        metrics["cpuTempC"] = round(max(readings), 1)
    try:
        start = time.perf_counter()
        httpx.get(f"{equipment_url()}/health", timeout=5.0)
        metrics["latencyMs"] = round((time.perf_counter() - start) * 1000)
    except httpx.HTTPError:
        pass  # Equipment is down; the reading is queued without latency
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--simulate", action="store_true", help="send demo readings for the seeded devices")
    mode.add_argument("--device", help="send this computer's real readings as this device ID")
    parser.add_argument("--once", action="store_true", help="send one round, then exit")
    parser.add_argument("--interval", type=float, default=10, help="seconds between rounds (default 10)")
    args = parser.parse_args()

    step = 0
    while True:
        readings = simulated(step) if args.simulate else [make_reading(args.device, real_metrics())]
        send(readings)
        step += 1
        if args.once:
            break
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
