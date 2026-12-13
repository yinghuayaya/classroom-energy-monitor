"""模拟教室设备的功率上报，每个进程使用一个独立的设备 ID。"""

import argparse
import asyncio
import hashlib
import json
import math
import random
import time
from dataclasses import dataclass
from datetime import datetime


@dataclass
class Sensor:
    device_id: str
    serial: str
    interval: int
    paused: bool = False

    def sample(self):
        base = {"2001": 280, "2002": 145}.get(self.device_id, 85)
        variation = 0.035 * math.sin(time.monotonic() / 15) + random.uniform(-0.012, 0.012)
        return {
            "type": "data",
            "id": self.device_id,
            "sn": self.serial,
            "power": f"{base * (1 + variation):.1f}",
            "state": "on",
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

    def apply(self, command):
        action = command.get("action")
        ok = True
        if action == "pause":
            self.paused = True
        elif action == "resume":
            self.paused = False
        elif action == "set_interval":
            seconds = command.get("interval")
            if type(seconds) is int and 1 <= seconds <= 3600:
                self.interval = seconds
            else:
                ok = False
        else:
            ok = False
        return {
            "type": "ack",
            "id": self.device_id,
            "request_id": command["request_id"],
            "ok": ok,
            "interval": self.interval,
            "paused": self.paused,
        }


async def send(writer, message):
    frame = json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\r\n"
    if len(frame) > 1024:
        raise ValueError("Outgoing frame exceeds 1024 bytes")
    writer.write(frame)
    await asyncio.wait_for(writer.drain(), timeout=5)


async def session(reader, writer, sensor):
    await send(
        writer,
        {
            "type": "hello",
            "id": sensor.device_id,
            "sn": sensor.serial,
            "interval": sensor.interval,
            "paused": sensor.paused,
        },
    )
    loop = asyncio.get_running_loop()
    next_sample = loop.time()
    while True:
        if not sensor.paused and loop.time() >= next_sample:
            reading = sensor.sample()
            await send(writer, reading)
            print(f"{reading['time']}  {sensor.device_id}  {reading['power']} W", flush=True)
            next_sample = loop.time() + sensor.interval

        # 暂停时仍监听控制指令，收到恢复命令后沿用当前连接继续上报。
        timeout = None if sensor.paused else max(0, next_sample - loop.time())
        try:
            frame = await asyncio.wait_for(reader.readuntil(b"\r\n"), timeout=timeout)
        except asyncio.TimeoutError:
            continue
        if len(frame) > 1024:
            raise ValueError("Command frame exceeds 1024 bytes")
        command = json.loads(frame)
        if not isinstance(command, dict) or command.get("type") != "command":
            continue
        if command.get("id") != sensor.device_id or not isinstance(command.get("request_id"), str):
            continue
        ack = sensor.apply(command)
        await send(writer, ack)
        if ack["ok"]:
            print(f"Applied {command['action']} ({ack['request_id']})", flush=True)
            if command["action"] == "resume":
                next_sample = loop.time()
            elif command["action"] == "set_interval":
                next_sample = loop.time() + sensor.interval


async def run(host, port, sensor):
    while True:
        writer = None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, limit=1024), timeout=8
            )
            print(f"Connected {sensor.device_id} to {host}:{port}", flush=True)
            await session(reader, writer, sensor)
        except (
            OSError,
            ValueError,
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ) as exc:
            print(f"Connection ended ({exc}); retrying in 2 s", flush=True)
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except OSError:
                    pass
        await asyncio.sleep(2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8023)
    parser.add_argument("--id", default="2001", help="2001 projector, 2002 lighting")
    parser.add_argument(
        "--interval", type=int, default=1, help="sample interval in seconds (1-3600)"
    )
    args = parser.parse_args()
    if not (0 < args.port <= 65535 and 1 <= args.interval <= 3600):
        parser.error("port must be 1-65535 and interval must be 1-3600")
    if not (args.id.isascii() and args.id.isalnum() and len(args.id) <= 32):
        parser.error("device id must have 1-32 ASCII letters or digits")
    serial = "CN" + hashlib.sha256(args.id.encode()).hexdigest()[:12].upper()
    try:
        asyncio.run(run(args.host, args.port, Sensor(args.id, serial, args.interval)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
