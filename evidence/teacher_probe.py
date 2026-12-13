"""在回环网络记录教师模拟器的原始报文，可将接收的字节转发给采集服务。"""

import argparse
import hashlib
import json
import shutil
import socket
import subprocess
import tempfile
import time
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path


def read_frames(peer, connection_number, count, upstream_port):
    peer.settimeout(15)
    upstream = (
        socket.create_connection(("127.0.0.1", upstream_port), timeout=5)
        if upstream_port
        else nullcontext()
    )
    frames = []
    pending = bytearray()
    with upstream as forward:
        while len(frames) < count:
            chunk = peer.recv(4096)
            if not chunk:
                break
            if forward is not None:
                forward.sendall(chunk)
            pending.extend(chunk)
            # 保留完整行尾，便于从记录中核对模拟器实际发送的字节。
            while b"\n" in pending:
                end = pending.index(b"\n") + 1
                frame = bytes(pending[:end])
                del pending[:end]
                received_at = datetime.now().astimezone().isoformat(timespec="milliseconds")
                frames.append(
                    {
                        "connection": connection_number,
                        "received_at": received_at,
                        "size_bytes": len(frame),
                        "wire_utf8": frame.decode("utf-8"),
                    }
                )
    return frames


def run(source, count, upstream_port):
    executable = source / "SocketSimulator.exe"
    frames = []
    peers = []
    with tempfile.TemporaryDirectory(prefix="cn-simulator-") as folder:
        work = Path(folder)
        shutil.copyfile(executable, work / executable.name)
        config = json.loads((source / "config.json").read_text(encoding="utf-8-sig"))
        with socket.create_server(("127.0.0.1", 0)) as listener:
            listener.settimeout(20)
            config.update(ip="127.0.0.1", port=str(listener.getsockname()[1]))
            (work / "config.json").write_text(json.dumps(config), encoding="utf-8")
            with (work / "program.log").open("wb") as log:
                proc = subprocess.Popen(
                    [str(work / executable.name)],
                    cwd=work,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                try:
                    started = time.monotonic()
                    while len(frames) < count and time.monotonic() - started < count * 5 + 15:
                        peer, address = listener.accept()
                        peers.append(address)
                        with peer:
                            remaining = count - len(frames)
                            frames.extend(read_frames(peer, len(peers), remaining, upstream_port))
                except OSError as error:
                    print("Capture:", repr(error), "exit code:", proc.poll())
                    print(
                        "Output:",
                        (work / "program.log").read_bytes()[:1800].decode(errors="replace"),
                    )
                    raise
                finally:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait(timeout=5)
    if len(frames) < count:
        raise RuntimeError(f"Only {len(frames)} complete frames")
    return {
        "environment": "Windows IPv4 loopback",
        "source_file": executable.name,
        "source_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
        "listening_port": int(config["port"]),
        "peers": peers,
        "forwarded_to_port": upstream_port,
        "frame_count": len(frames),
        "frames": frames,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("simulator_folder", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--count", type=int, default=5)
    parser.add_argument("--upstream-port", type=int)
    args = parser.parse_args()
    result = run(args.simulator_folder, args.count, args.upstream_port)
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Captured {result['frame_count']} frames.")
