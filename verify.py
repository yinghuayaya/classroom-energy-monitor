"""启动两个独立传感器进程，验证通信、控制与历史数据持久化。"""

import argparse
import json
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parent


@contextmanager
def process(*args):
    child = subprocess.Popen(
        [sys.executable, "-B", *map(str, args)], cwd=ROOT, stdout=subprocess.DEVNULL
    )
    try:
        yield child
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)


def available_ports():
    with socket.socket() as first, socket.socket() as second:
        for sock in (first, second):
            sock.bind(("127.0.0.1", 0))
        return first.getsockname()[1], second.getsockname()[1]


def until(predicate, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            value = predicate()
            if value:
                return value
        except OSError:
            pass
        time.sleep(0.1)
    raise AssertionError(f"Condition not reached within {timeout} seconds: {predicate}")


def run(directory, host):
    tcp, http = available_ports()
    db = directory / "test.sqlite3"
    base = f"http://{host}:{http}"
    opener = build_opener(ProxyHandler({}))

    def api(route, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = Request(
            base + "/api/" + route, data=data, headers={"Content-Type": "application/json"}
        )
        with opener.open(req, timeout=7) as response:
            return json.load(response)

    def devices():
        return {d["id"]: d for d in api("devices")["devices"]}

    def history(device):
        return api(f"devices/{device}/history")["readings"]

    def command(action, **extra):
        reply = api("devices/2001/command", {"action": action, **extra})
        assert reply["ok"], reply
        return reply

    server = (
        ROOT / "server.py",
        "--host",
        host,
        "--tcp-port",
        tcp,
        "--http-port",
        http,
        "--db",
        db,
    )
    results = {
        "transport": "TCP/IPv4",
        "environment": "single Windows host, independent processes",
        "address": host,
        "started": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    with process(*server):
        until(lambda: api("devices"))
        with ExitStack() as clients:
            for device in ("2001", "2002"):
                clients.enter_context(
                    process(
                        ROOT / "sensor.py",
                        "--host",
                        host,
                        "--port",
                        tcp,
                        "--id",
                        device,
                        "--interval",
                        1,
                    )
                )
            until(lambda: all(len(history(d)) >= 2 for d in ("2001", "2002")))
            assert all(devices()[d]["online"] for d in ("2001", "2002"))
            command("pause")
            paused_rows, other_rows = len(history("2001")), len(history("2002"))
            until(lambda: len(history("2002")) >= other_rows + 2)
            assert len(history("2001")) == paused_rows
            assert devices()["2001"]["paused"] and devices()["2001"]["online"]
            results["pause_isolation"] = {
                "projector_rows": paused_rows,
                "projector_rows_after": len(history("2001")),
                "other_device_gained": len(history("2002")) - other_rows,
            }
            command("set_interval", interval=2)
            command("resume")
            until(lambda: len(history("2001")) >= paused_rows + 3)
            stamps = [datetime.fromisoformat(r["received_at"]) for r in history("2001")[-3:]]
            gaps = [(later - earlier).total_seconds() for earlier, later in zip(stamps, stamps[1:])]
            assert all(1.3 < gap < 3.0 for gap in gaps), gaps
            results["interval_seconds_observed"] = gaps
            with socket.create_connection((host, tcp), timeout=4) as sock:

                def frame(watts):
                    packet = dict(
                        type="data",
                        id="probe",
                        sn="FRAME01",
                        power=str(watts),
                        state="on",
                        time="2026-12-03 12:00:00",
                    )
                    return json.dumps(packet).encode() + b"\r\n"

                # 先发半帧，再把剩余字节与另外两帧合并写入，验证报文边界。
                first_frame = frame(17)
                sock.sendall(first_frame[:15])
                time.sleep(0.15)
                assert not history("probe")
                sock.sendall(first_frame[15:] + frame(19) + frame(23))

                def three_readings():
                    rows = history("probe")
                    return rows if len(rows) == 3 else None

                rows = until(three_readings)
                results["fragmented_and_coalesced_watts"] = [r["power"] for r in rows]
                assert results["fragmented_and_coalesced_watts"] == [17, 19, 23]
            results["acknowledged_actions"] = ["pause", "set_interval", "resume"]
        until(lambda: all(not devices()[d]["online"] for d in ("2001", "2002")))
        before = {d: len(history(d)) for d in devices()}
    with process(*server):
        until(lambda: api("devices"))
        assert before == {d: len(history(d)) for d in devices()}
        assert all(not d["online"] for d in devices().values())
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    results["rows_preserved_after_restart"] = before
    results["sqlite_integrity_check"] = "ok"
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1", help="IPv4 address owned by this computer")
    parser.add_argument("--output", type=Path, help="Write a copy of the observed results as JSON")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cn-classroom-") as folder:
        result = run(Path(folder), args.host)
    report = json.dumps(result, ensure_ascii=False, indent=2)
    print(report)
    if args.output:
        args.output.write_text(report + "\n", encoding="utf-8")
