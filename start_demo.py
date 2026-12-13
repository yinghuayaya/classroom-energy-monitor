"""在本机启动采集服务、投影仪和照明模拟器。按 Ctrl+C 一起停止。"""

import argparse
import subprocess
import sys
import time
import webbrowser
from contextlib import ExitStack, contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

ROOT = Path(__file__).resolve().parent


@contextmanager
def child(script, *arguments):
    proc = subprocess.Popen([sys.executable, "-u", str(ROOT / script), *map(str, arguments)])
    try:
        yield proc
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tcp-port", type=int, default=8023)
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--db", type=Path, default=ROOT / "classroom.sqlite3")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    url = f"http://127.0.0.1:{args.http_port}"
    local = build_opener(ProxyHandler({}))
    with ExitStack() as stack:
        server = stack.enter_context(
            child(
                "server.py",
                "--host",
                "127.0.0.1",
                "--db",
                args.db,
                "--tcp-port",
                args.tcp_port,
                "--http-port",
                args.http_port,
            )
        )
        for _ in range(50):
            if server.poll() is not None:
                raise SystemExit("Server exited during startup. See its message above.")
            try:
                with local.open(url + "/api/devices", timeout=0.4) as reply:
                    if reply.status == 200:
                        break
            except OSError:
                pass
            time.sleep(0.1)
        else:
            raise SystemExit("Dashboard did not respond during startup.")
        sensors = []
        for device_id in ("2001", "2002"):
            sensor = child(
                "sensor.py",
                "--host",
                "127.0.0.1",
                "--port",
                args.tcp_port,
                "--id",
                device_id,
                "--interval",
                1,
            )
            sensors.append(stack.enter_context(sensor))
        print(f"Classroom dashboard: {url}   |   Stop: Ctrl+C", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        while all(p.poll() is None for p in (server, *sensors)):
            time.sleep(0.5)
        raise SystemExit("A component stopped. See its message above.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
