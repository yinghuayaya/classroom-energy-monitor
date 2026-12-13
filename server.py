"""接收教室设备的 TCP 上报，并通过 HTTP 提供设备数据和控制接口。"""

import argparse
import asyncio
import concurrent.futures
import json
import math
import mimetypes
import re
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOM = {
    "1001": ("讲台电脑", "讲台区"),
    "2001": ("投影仪", "投影区"),
    "2002": ("教室照明", "照明区"),
}
WEB_ROOT = Path(__file__).resolve().parent / "web"
MAX_FRAME = 1024  # 包含末尾 CRLF，以字节计。
ACK_TIMEOUT = 4.0


def now():
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def interval_value(value):
    if type(value) is not int or not 1 <= value <= 3600:
        raise ValueError("采样间隔须为 1 至 3600 的整数秒")
    return value


def identity(packet):
    device_id = packet.get("id")
    if not isinstance(device_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", device_id):
        raise ValueError("设备 ID 无效")
    sn = packet.get("sn")
    if not isinstance(sn, str) or not sn.strip() or len(sn.encode("utf-8")) > 16:
        raise ValueError("序列号须为 1 至 16 字节")
    return device_id, sn


def reading(packet):
    power = packet.get("power")
    if isinstance(power, bool) or not isinstance(power, (float, int, str)):
        raise ValueError("功率须为数值")
    power = float(power)
    if not math.isfinite(power) or power < 0:
        raise ValueError("功率须为有限非负数值")
    state = packet.get("state")
    if state not in ("on", "off"):
        raise ValueError("电器状态须为 on 或 off")
    stamp = packet.get("time")
    if not isinstance(stamp, str):
        raise ValueError("缺少采样时间")
    datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
    return power, state, stamp


class Store:
    """HTTP 线程将请求交回事件循环，SQLite 连接只在事件循环所在的线程使用。"""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS devices (
                id TEXT PRIMARY KEY, sn TEXT NOT NULL, last_seen TEXT NOT NULL,
                controllable INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS readings (
                seq INTEGER PRIMARY KEY, device_id TEXT NOT NULL, power REAL NOT NULL,
                state TEXT NOT NULL, time TEXT NOT NULL, received_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS readings_device ON readings(device_id, seq);
            CREATE TABLE IF NOT EXISTS events (
                seq INTEGER PRIMARY KEY, time TEXT NOT NULL, device_id TEXT,
                kind TEXT NOT NULL, message TEXT NOT NULL
            );
        """)

    def save(self, device_id, sn, controllable, values=None):
        received = now()
        with self.db:
            self.db.execute(
                """
                INSERT INTO devices VALUES(?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET sn=excluded.sn, last_seen=excluded.last_seen,
                                               controllable=excluded.controllable
            """,
                (device_id, sn, received, controllable),
            )
            if values is not None:
                self.db.execute(
                    """
                    INSERT INTO readings(device_id,power,state,time,received_at)
                    VALUES(?,?,?,?,?)
                """,
                    (device_id, *values, received),
                )

    def log(self, device_id, kind, message):
        with self.db:
            self.db.execute(
                "INSERT INTO events(time,device_id,kind,message) VALUES(?,?,?,?)",
                (now(), device_id, kind, message),
            )

    def devices(self):
        rows = self.db.execute("""
            SELECT d.*, r.power, r.state FROM devices AS d LEFT JOIN readings AS r
            ON r.seq=(SELECT seq FROM readings WHERE device_id=d.id ORDER BY seq DESC LIMIT 1)
            ORDER BY d.id
        """)
        return [dict(row) for row in rows]

    def history(self, device_id):
        rows = self.db.execute(
            """
            SELECT power,state,time,received_at FROM readings
            WHERE device_id=? ORDER BY seq DESC LIMIT 120
        """,
            (device_id,),
        )
        return [dict(row) for row in reversed(rows.fetchall())]

    def events(self):
        return [
            dict(row)
            for row in self.db.execute("""
            SELECT time,device_id,kind,message FROM events ORDER BY seq DESC LIMIT 100
        """)
        ]


@dataclass(eq=False)
class Peer:
    writer: asyncio.StreamWriter
    device_id: str = ""
    sn: str = ""
    controllable: bool = False
    paused: bool = False
    interval: int | None = None
    first_reading: bool = True
    pending: dict = field(default_factory=dict)


class Collector:
    def __init__(self, store):
        self.store = store
        self.peers = {}

    async def receive(self, reader, writer):
        peer = Peer(writer)
        try:
            while True:
                try:
                    # 一次 TCP 读取可能包含半条或多条报文，按 CRLF 取出完整帧。
                    line = await reader.readuntil(b"\r\n")
                except asyncio.IncompleteReadError as exc:
                    if exc.partial:
                        self.store.log(peer.device_id, "error", "断开前收到未结束报文，已丢弃")
                    break
                except asyncio.LimitOverrunError:
                    self.store.log(peer.device_id, "error", "超出 1024 字节，已终止连接")
                    break
                if len(line) > MAX_FRAME:
                    self.store.log(peer.device_id, "error", "超出 1024 字节，已终止连接")
                    break
                try:
                    packet = json.loads(line[:-2].decode("utf-8-sig"))
                    if not isinstance(packet, dict):
                        raise ValueError("报文须为 JSON 对象")
                    self.process(peer, packet)
                except (ValueError, OverflowError, RecursionError) as exc:
                    self.store.log(peer.device_id, "error", f"已忽略无效报文：{str(exc)[:120]}")
        except OSError:
            pass
        finally:
            sessions = self.peers.get(peer.device_id)
            if sessions and peer in sessions:
                sessions.remove(peer)
                if not sessions:
                    del self.peers[peer.device_id]
                self.store.log(peer.device_id, "disconnect", "传感器连接已断开")
            for future in peer.pending.values():
                if not future.done():
                    future.set_result(None)
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    def process(self, peer, packet):
        kind = packet.get("type")
        if kind == "ack":
            self.ack(peer, packet)
            return
        if kind not in ("hello", "data"):
            raise ValueError("未知报文类型")
        device_id, sn = identity(packet)
        if peer.device_id and (peer.device_id != device_id or peer.sn != sn):
            raise ValueError("同一连接中设备身份发生变化")
        if kind == "hello" and peer.device_id:
            raise ValueError("hello 须为连接首条报文")
        values = reading(packet) if kind == "data" else None
        if kind == "hello":
            if "interval" in packet:
                peer.interval = interval_value(packet["interval"])
            if type(packet.get("paused", False)) is not bool:
                raise ValueError("paused 须为布尔值")
            peer.paused = packet.get("paused", False)
        if not peer.device_id:
            sessions = self.peers.setdefault(device_id, set())
            # 教师模拟器每次采样都新建连接，上一条短连接可能仍未关闭。
            # 同一序列号可同时上报，但可控设备必须有唯一的指令接收端。
            if sessions and (
                kind == "hello" or any(p.controllable or p.sn != sn for p in sessions)
            ):
                peer.writer.close()
                raise ValueError(f"设备 {device_id} 已在线，拒绝重复连接")
            peer.device_id = device_id
            peer.sn = sn
            peer.controllable = kind == "hello"
            sessions.add(peer)
            self.store.log(
                device_id, "connect", "可控传感器接入" if peer.controllable else "数据传感器接入"
            )
        self.store.save(device_id, sn, peer.controllable, values)
        if values and peer.first_reading:
            self.store.log(device_id, "data", f"收到首条采样，功率 {values[0]:g} W")
            peer.first_reading = False

    def ack(self, peer, packet):
        token = packet.get("request_id")
        if (
            not peer.controllable
            or packet.get("id") != peer.device_id
            or not isinstance(token, str)
        ):
            raise ValueError("回执来源或请求编号无效")
        # 只有请求编号匹配的回执才能结束这次等待并更新设备状态。
        future = peer.pending.get(token)
        if not future or future.done():
            raise ValueError("回执没有对应的待处理命令")
        if type(packet.get("ok")) is not bool:
            raise ValueError("回执缺少执行结果")
        if packet["ok"]:
            seconds = interval_value(packet.get("interval"))
            if type(packet.get("paused")) is not bool:
                raise ValueError("回执缺少采集状态")
            peer.interval = seconds
            peer.paused = packet["paused"]
        future.set_result(packet)

    async def command(self, device_id, body):
        peer = next(iter(self.peers.get(device_id, ())), None)
        action = body.get("action")
        if action not in ("pause", "resume", "set_interval"):
            return 400, {"ok": False, "message": "无效的控制操作"}
        request_id = uuid.uuid4().hex
        packet = {"type": "command", "id": device_id, "request_id": request_id, "action": action}
        if action == "set_interval":
            try:
                packet["interval"] = interval_value(body.get("interval"))
            except ValueError as exc:
                return 400, {"ok": False, "message": str(exc)}
        if not peer or not peer.controllable:
            return 409, {"ok": False, "message": "设备离线或仅支持数据上报"}
        if peer.pending:
            return 409, {"ok": False, "message": "上一条指令仍在等待设备回执"}
        future = asyncio.get_running_loop().create_future()
        peer.pending[request_id] = future
        label = {"pause": "暂停采集", "resume": "恢复采集", "set_interval": "设置采样间隔"}[action]
        if action == "set_interval":
            label += f" {packet['interval']} 秒"
        self.store.log(device_id, "command", f"{label} · 已发送 [{request_id[:8]}]")
        try:
            peer.writer.write(json.dumps(packet, separators=(",", ":")).encode() + b"\r\n")
            await asyncio.wait_for(peer.writer.drain(), ACK_TIMEOUT)
            reply = await asyncio.wait_for(future, ACK_TIMEOUT)
            if reply is None:
                raise ConnectionError("传感器已断开")
            ok = reply["ok"]
            msg = f"{label} · 设备已确认" if ok else f"{label} · 设备拒绝执行"
            self.store.log(device_id, "ack" if ok else "error", f"{msg} [{request_id[:8]}]")
            return (200 if ok else 409), {"ok": ok, "message": msg, "request_id": request_id}
        except (TimeoutError, asyncio.TimeoutError):
            self.store.log(device_id, "timeout", f"{label} · 等待回执超时 [{request_id[:8]}]")
            return 504, {"ok": False, "message": "等待设备回执超时，执行结果未知"}
        except OSError:
            self.store.log(device_id, "error", f"{label} · 设备断开 [{request_id[:8]}]")
            return 409, {"ok": False, "message": "设备连接已断开"}
        finally:
            peer.pending.pop(request_id, None)
            future.cancel()

    async def api(self, method, path, body):
        if method == "GET" and path == "/api/devices":
            devices = self.store.devices()
            for device in devices:
                device_id = device["id"]
                peer = next(iter(self.peers.get(device_id, ())), None)
                name, zone = ROOM.get(device_id, (f"设备 {device_id}", "其他区域"))
                device.update(
                    name=name,
                    zone=zone,
                    online=peer is not None,
                    controllable=bool(device["controllable"]),
                    paused=peer.paused if peer else False,
                    interval=peer.interval if peer else None,
                )
            return 200, {"devices": devices}
        if method == "GET" and path == "/api/events":
            return 200, {"events": self.store.events()}
        match = re.fullmatch(r"/api/devices/([\w-]+)/(history|command)", path)
        if match:
            device_id, resource = match.groups()
            if method == "GET" and resource == "history":
                return 200, {"readings": self.store.history(device_id)}
            if method == "POST" and resource == "command":
                return await self.command(device_id, body)
        return 404, {"ok": False, "message": "找不到接口"}


class Dashboard(BaseHTTPRequestHandler):
    def respond(self, code, content_type, data):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def json(self, code, data):
        self.respond(
            code,
            "application/json; charset=utf-8",
            json.dumps(data, ensure_ascii=False).encode("utf-8"),
        )

    def route(self, method, path, body=None):
        future = asyncio.run_coroutine_threadsafe(
            self.server.collector.api(method, path, body), self.server.loop
        )
        try:
            code, data = future.result(timeout=2 * ACK_TIMEOUT + 2)
            self.json(code, data)
        except concurrent.futures.TimeoutError:
            future.cancel()
            self.json(503, {"ok": False, "message": "服务暂时繁忙"})

    def do_GET(self):
        path = unquote(urlsplit(self.path).path)
        if path.startswith("/api/"):
            self.route("GET", path)
            return
        asset = (WEB_ROOT / (path.lstrip("/") or "index.html")).resolve()
        if WEB_ROOT not in asset.parents or not asset.is_file():
            self.send_error(404)
            return
        mime = mimetypes.guess_type(asset.name)[0] or "application/octet-stream"
        self.respond(200, mime, asset.read_bytes())

    def do_POST(self):
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc != self.headers.get("Host"):
            self.json(403, {"ok": False, "message": "请从本服务的控制页面发送命令"})
            return
        if self.headers.get_content_type() != "application/json":
            self.json(415, {"ok": False, "message": "请发送 JSON 对象"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError()
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError()
        except (ValueError, RecursionError):
            self.json(400, {"ok": False, "message": "请求体须为有效 JSON 对象"})
            return
        self.route("POST", unquote(urlsplit(self.path).path), body)

    def log_message(self, fmt, *args):
        if len(args) < 2 or str(args[1]) != "200":
            super().log_message(fmt, *args)


async def serve(args):
    store = Store(args.db)
    collector = Collector(store)
    tcp = await asyncio.start_server(collector.receive, args.host, args.tcp_port, limit=MAX_FRAME)
    async with tcp:
        http = ThreadingHTTPServer((args.host, args.http_port), Dashboard)
        http.collector = collector
        http.loop = asyncio.get_running_loop()
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        print(
            f"Sensor TCP {args.host}:{args.tcp_port} | Dashboard http://{args.host}:{args.http_port}/",
            flush=True,
        )
        try:
            await tcp.serve_forever()
        finally:
            http.shutdown()
            http.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="多媒体教室 TCP 采集服务与网页管理端")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--tcp-port", type=int, default=8023)
    parser.add_argument("--http-port", type=int, default=8080)
    parser.add_argument("--db", default="classroom.sqlite3")
    try:
        asyncio.run(serve(parser.parse_args()))
    except KeyboardInterrupt:
        pass
