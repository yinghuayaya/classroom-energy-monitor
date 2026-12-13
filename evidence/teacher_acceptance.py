"""验证教师提供的传感器模拟器上报的数据能否入库，并与 HTTP 历史记录逐条核对。"""

import argparse
import hashlib
import json
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack, closing
from datetime import datetime
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


def unused_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def launch(stack, argv, cwd, stdout=subprocess.DEVNULL):
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdin=subprocess.DEVNULL,
        stdout=stdout,
        stderr=subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )

    def stop():
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=8)

    stack.callback(stop)
    return proc


def verify(source, count):
    project = Path(__file__).resolve().parents[1]
    original = source / "SocketSimulator.exe"
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    tcp_port = unused_port()
    web_port = unused_port()
    while web_port == tcp_port:
        web_port = unused_port()
    http = build_opener(ProxyHandler({}))

    def get(path):
        with http.open(f"http://127.0.0.1:{web_port}{path}", timeout=2) as response:
            return json.load(response)

    with tempfile.TemporaryDirectory(prefix="cn-hems-real-") as folder, ExitStack() as children:
        work = Path(folder)
        db_path = work / "test.sqlite3"
        server = launch(
            children,
            [
                sys.executable,
                "-B",
                str(project / "server.py"),
                "--host",
                "127.0.0.1",
                "--tcp-port",
                str(tcp_port),
                "--http-port",
                str(web_port),
                "--db",
                str(db_path),
            ],
            work,
        )
        deadline = time.monotonic() + 15
        while True:
            try:
                get("/api/devices")
                break
            except OSError:
                if time.monotonic() >= deadline or server.poll() is not None:
                    raise RuntimeError("Classroom server could not start")
                time.sleep(0.2)
        shutil.copyfile(original, work / original.name)
        config = json.loads((source / "config.json").read_text(encoding="utf-8-sig"))
        config.update(ip="127.0.0.1", port=str(tcp_port))
        (work / "config.json").write_text(json.dumps(config), encoding="utf-8")
        emulator_log = children.enter_context((work / "emulator.log").open("w+b"))
        teacher = launch(children, [str(work / original.name)], work, stdout=emulator_log)
        sensor = launch(
            children,
            [
                sys.executable,
                "-B",
                str(project / "sensor.py"),
                "--host",
                "127.0.0.1",
                "--port",
                str(tcp_port),
                "--id",
                "2001",
                "--interval",
                "1",
            ],
            work,
        )
        deadline = time.monotonic() + 30 + 3 * count
        while True:
            samples = get("/api/devices/1001/history")["readings"]
            projector = get("/api/devices/2001/history")["readings"]
            if len(samples) >= count and projector:
                break
            if (
                time.monotonic() >= deadline
                or teacher.poll() is not None
                or sensor.poll() is not None
            ):
                raise RuntimeError("Expected records did not arrive before timeout")
            time.sleep(0.2)
        # 先停止两路采样，确保随后的 HTTP 与 SQL 查询读取同一批数据。
        for proc in (teacher, sensor):
            proc.terminate()
            proc.wait(timeout=5)
        samples = get("/api/devices/1001/history")["readings"]
        devices = get("/api/devices")["devices"]
        errors = [event for event in get("/api/events")["events"] if event["kind"] == "error"]
        emulator_log.seek(0)
        emulator_output = emulator_log.read().decode("utf-8", errors="replace").splitlines()
        with closing(sqlite3.connect(db_path)) as db:
            db.row_factory = sqlite3.Row
            sql_rows = [
                dict(r)
                for r in db.execute(
                    "SELECT power,state,time,received_at FROM readings WHERE device_id=? ORDER BY seq",
                    ("1001",),
                )
            ]
            sql_counts = dict(
                db.execute("SELECT device_id,COUNT(*) FROM readings GROUP BY device_id")
            )
        if sql_rows != samples or sql_counts.get("2001", 0) < 1:
            raise AssertionError("API and SQLite mismatch or companion sensor did not report")
        if errors:
            raise AssertionError(f"Unexpected server errors: {errors}")
        clock = [datetime.fromisoformat(row["time"]) for row in sql_rows]
        gaps = [(later - earlier).total_seconds() for earlier, later in zip(clock, clock[1:])]
        return {
            "outcome": "passed",
            "test_started": started,
            "environment": "Windows, IPv4 loopback, one computer",
            "path": "SocketSimulator.exe directly to server.py TCP listener; SQLite plus HTTP history",
            "teacher_exe_sha256": hashlib.sha256(original.read_bytes()).hexdigest(),
            "config": config,
            "tcp_port": tcp_port,
            "http_port": web_port,
            "concurrent_client": "sensor.py, ID 2001",
            "sqlite_count_by_device": sql_counts,
            "api_matches_database": True,
            "server_error_events": errors,
            "sample_gaps_seconds": gaps,
            "teacher_stdout_tail": emulator_output[-8:],
            "devices_after_disconnect": devices,
            "teacher_rows": sql_rows,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulator_folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--count", type=int, default=6)
    args = parser.parse_args()
    result = verify(args.simulator_folder, args.count)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print("Passed:", result["sqlite_count_by_device"])
