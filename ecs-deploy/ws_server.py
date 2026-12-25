#!/usr/bin/env python3
"""
High-Concurrency Zero-Dependency asyncio WebSocket 1v1 PvP Server for 「星云捏捏 · Nebula Gel」
Runs on Python 3.13 stdlib only (~20 MB RAM, epoll-backed, cgroup-friendly for small ECS instances).
Listens on 127.0.0.1:18765 by default (zero conflict with existing :8000 / :8765 services).
"""
import asyncio
import base64
import hashlib
import json
import os
import random
import resource
import secrets
import struct
import time
from urllib.parse import parse_qs, urlsplit

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "18765"))

COUNTDOWN_MS = 3300
ROUND_MS = 45000
FINISH_GRACE_MS = 1200
MAX_PAYLOAD = 4096
MAX_CONNECTIONS = int(os.environ.get("MAX_CONNECTIONS", "4000"))
MAX_ROOMS = int(os.environ.get("MAX_ROOMS", "2000"))
SYNC_MIN_INTERVAL_MS = 75
ATTACK_MIN_COOLDOWN_MS = 1800
RATE_MAX_MSGS_PER_SEC = 40
BACKPRESSURE_HIGH_WATER = 65536
IDLE_SOCKET_TIMEOUT_S = 40.0
WAITING_ROOM_TTL_S = 300.0
REAPER_INTERVAL_S = 15.0
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
ROOM_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"


def now_ms() -> int:
    return int(time.time() * 1000)


def sanitize_room(raw: str) -> str:
    return "".join(ch for ch in (raw or "").upper() if ch.isalnum())[:8]


def sanitize_name(raw: str) -> str:
    s = "".join(ch for ch in (raw or "").strip() if ch not in "\r\n\t<>")[:10]
    return s or f"玩家{random.randint(100, 999)}"


def gen_room_code() -> str:
    return "".join(random.choice(ROOM_CHARS) for _ in range(4))


def encode_frame(opcode: int, payload: bytes) -> bytes:
    n = len(payload)
    if n < 126:
        header = bytes((0x80 | opcode, n))
    elif n < 65536:
        header = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        header = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return header + payload


def get_rss_mb() -> float:
    try:
        with open("/proc/self/statm", "r", encoding="ascii") as f:
            rss_pages = int(f.read().split()[1])
        return round((rss_pages * os.sysconf("SC_PAGE_SIZE")) / (1024 * 1024), 1)
    except Exception:
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1)


class WsConn:
    __slots__ = (
        "reader", "writer", "closed", "last_seen", "last_sync_ms",
        "last_attack_ms", "win_start", "win_count", "player_id", "name", "room_code"
    )

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, player_id: str, name: str):
        self.reader = reader
        self.writer = writer
        self.closed = False
        self.last_seen = time.monotonic()
        self.last_sync_ms = 0
        self.last_attack_ms = 0
        self.win_start = time.monotonic()
        self.win_count = 0
        self.player_id = player_id
        self.name = name
        self.room_code = ""

    def send_text(self, data, droppable: bool = False) -> bool:
        if self.closed or self.writer.is_closing():
            return False
        transport = self.writer.transport
        if droppable and transport is not None and transport.get_write_buffer_size() > BACKPRESSURE_HIGH_WATER:
            stats["droppedBackpressure"] += 1
            return False
        raw = data if isinstance(data, str) else json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        try:
            self.writer.write(encode_frame(0x1, raw.encode("utf-8")))
            return True
        except Exception:
            return False

    def send_pong(self, payload: bytes) -> None:
        if not self.closed and not self.writer.is_closing():
            try:
                self.writer.write(encode_frame(0xA, payload[:125]))
            except Exception:
                pass

    def close_sync(self, code: int = 1000, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        try:
            rbytes = reason.encode("utf-8")[:120]
            self.writer.write(encode_frame(0x8, struct.pack("!H", code) + rbytes))
            self.writer.close()
        except Exception:
            pass


class Player:
    __slots__ = ("id", "name", "score", "combo", "fever", "wax_layer", "max_combo", "finished", "ready", "conn")

    def __init__(self, conn: WsConn):
        self.id = conn.player_id
        self.name = conn.name
        self.score = 0
        self.combo = 0
        self.fever = False
        self.wax_layer = 1
        self.max_combo = 0
        self.finished = False
        self.ready = False
        self.conn = conn

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "score": self.score,
            "combo": self.combo,
            "fever": self.fever,
            "waxLayer": self.wax_layer,
            "maxCombo": self.max_combo,
            "ready": self.ready,
        }


class Room:
    __slots__ = ("code", "phase", "round", "start_at", "end_at", "updated_mono", "finish_task", "players")

    def __init__(self, code: str):
        self.code = code
        self.phase = "waiting"
        self.round = 0
        self.start_at = 0
        self.end_at = 0
        self.updated_mono = time.monotonic()
        self.finish_task: asyncio.Task | None = None
        self.players: dict[str, Player] = {}

    def cancel_timer(self):
        if self.finish_task and not self.finish_task.done():
            self.finish_task.cancel()
        self.finish_task = None

    def broadcast(self, payload, exclude_id: str | None = None, droppable: bool = False):
        raw = payload if isinstance(payload, str) else json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        for pid, p in self.players.items():
            if exclude_id and pid == exclude_id:
                continue
            p.conn.send_text(raw, droppable=droppable)


started_at = time.monotonic()
stats = {
    "totalMessages": 0,
    "droppedBackpressure": 0,
    "droppedRateLimit": 0,
}
live_conns: set[WsConn] = set()
quick_queue: list[WsConn] = []
rooms: dict[str, Room] = {}


def finalize_room(room: Room):
    if room.phase == "finished":
        return
    room.cancel_timer()
    room.phase = "finished"
    room.updated_mono = time.monotonic()
    plist = [
        {
            "id": p.id,
            "name": p.name,
            "score": int(round(p.score)),
            "maxCombo": p.max_combo,
            "waxLayer": p.wax_layer,
        }
        for p in room.players.values()
    ]
    plist.sort(key=lambda x: x["score"], reverse=True)
    tie = len(plist) >= 2 and plist[0]["score"] == plist[1]["score"]
    winner_id = None if (tie or not plist) else plist[0]["id"]
    room.broadcast({
        "type": "result",
        "room": room.code,
        "players": plist,
        "winnerId": winner_id,
        "tie": tie,
        "serverNow": now_ms(),
    })


async def _finish_after_delay(room: Room, delay_s: float):
    try:
        await asyncio.sleep(delay_s)
        finalize_room(room)
    except asyncio.CancelledError:
        pass


def start_countdown(room: Room):
    room.cancel_timer()
    now = now_ms()
    room.round += 1
    room.phase = "countdown"
    room.start_at = now + COUNTDOWN_MS
    room.end_at = room.start_at + ROUND_MS
    room.updated_mono = time.monotonic()
    for p in room.players.values():
        p.score = 0
        p.combo = 0
        p.fever = False
        p.wax_layer = 1
        p.max_combo = 0
        p.finished = False
        p.ready = False
    room.broadcast({
        "type": "countdown",
        "room": room.code,
        "round": room.round,
        "serverNow": now,
        "startAt": room.start_at,
        "endAt": room.end_at,
        "players": [p.to_dict() for p in room.players.values()],
    })
    delay_s = (COUNTDOWN_MS + ROUND_MS + FINISH_GRACE_MS) / 1000.0
    room.finish_task = asyncio.create_task(_finish_after_delay(room, delay_s))


async def read_exact_frame(reader: asyncio.StreamReader):
    hdr = await reader.readexactly(2)
    b0, b1 = hdr[0], hdr[1]
    fin = (b0 & 0x80) != 0
    opcode = b0 & 0x0F
    masked = (b1 & 0x80) != 0
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    if length > MAX_PAYLOAD:
        raise ValueError("FRAME_TOO_LARGE")
    mask = await reader.readexactly(4) if masked else b""
    raw = await reader.readexactly(length) if length > 0 else b""
    if masked and length > 0:
        out = bytearray(length)
        for i in range(length):
            out[i] = raw[i] ^ mask[i & 3]
        payload = bytes(out)
    else:
        payload = raw
    return fin, opcode, payload


def send_http_json(writer: asyncio.StreamWriter, status: int, status_text: str, obj: dict):
    body = json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    resp = (
        f"HTTP/1.1 {status} {status_text}\r\n"
        f"Content-Type: application/json; charset=utf-8\r\n"
        f"Cache-Control: no-store\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + body
    writer.write(resp)


async def handle_ws_loop(conn: WsConn, on_text):
    frag_op = 0
    frag_buf = bytearray()
    try:
        while not conn.closed:
            fin, opcode, payload = await asyncio.wait_for(
                read_exact_frame(conn.reader),
                timeout=IDLE_SOCKET_TIMEOUT_S,
            )
            now_mono = time.monotonic()
            conn.last_seen = now_mono

            if opcode == 0x8:
                conn.close_sync(1000)
                return
            if opcode == 0x9:
                conn.send_pong(payload)
                continue
            if opcode == 0xA:
                continue

            if now_mono - conn.win_start >= 1.0:
                conn.win_start = now_mono
                conn.win_count = 0
            conn.win_count += 1
            if conn.win_count > RATE_MAX_MSGS_PER_SEC:
                stats["droppedRateLimit"] += 1
                conn.close_sync(1008, "Rate limit exceeded")
                return
            stats["totalMessages"] += 1

            if opcode == 0x0:
                frag_buf.extend(payload)
                if len(frag_buf) > MAX_PAYLOAD:
                    conn.close_sync(1009, "Fragment too large")
                    return
                if fin and frag_op == 0x1:
                    text = frag_buf.decode("utf-8", errors="ignore")
                    frag_buf.clear()
                    frag_op = 0
                    on_text(text)
            elif opcode == 0x1:
                if fin:
                    on_text(payload.decode("utf-8", errors="ignore"))
                else:
                    frag_op = 0x1
                    frag_buf = bytearray(payload)
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionResetError, BrokenPipeError, OSError):
        pass
    except ValueError:
        conn.close_sync(1009, "Frame too large")
    finally:
        conn.close_sync(1000)


async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    try:
        header_bytes = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
    except Exception:
        writer.close()
        return

    lines = header_bytes.decode("latin-1", errors="ignore").split("\r\n")
    if not lines or len(lines[0].split(" ")) < 2:
        writer.close()
        return

    method, target = lines[0].split(" ")[:2]
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    parsed = urlsplit(target)
    path = parsed.path
    qs = parse_qs(parsed.query)

    if path.endswith("/health"):
        active_matches = sum(1 for r in rooms.values() if r.phase in ("countdown", "playing"))
        send_http_json(writer, 200, "OK", {
            "ok": True,
            "service": "nebula-gel-ecs-ws",
            "activeSockets": len(live_conns),
            "rooms": len(rooms),
            "activeMatches": active_matches,
            "queue": len(quick_queue),
            "totalMessages": stats["totalMessages"],
            "droppedBackpressure": stats["droppedBackpressure"],
            "droppedRateLimit": stats["droppedRateLimit"],
            "rssMB": get_rss_mb(),
            "uptimeSec": int(time.monotonic() - started_at),
        })
        await writer.drain()
        writer.close()
        return

    if not path.endswith("/ws") or headers.get("upgrade", "").lower() != "websocket":
        send_http_json(writer, 404 if not path.endswith("/ws") else 426, "Not Found" if not path.endswith("/ws") else "Upgrade Required", {"ok": False})
        await writer.drain()
        writer.close()
        return

    if len(live_conns) >= MAX_CONNECTIONS:
        send_http_json(writer, 503, "Service Unavailable", {"ok": False, "error": "SERVER_BUSY"})
        await writer.drain()
        writer.close()
        return

    ws_key = headers.get("sec-websocket-key", "")
    if not ws_key:
        writer.close()
        return

    accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()).decode("ascii")
    writer.write((
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
    ).encode("ascii"))
    await writer.drain()

    player_id = secrets.token_hex(6)
    name = sanitize_name(qs.get("name", [""])[0])
    mode = qs.get("mode", [""])[0]

    conn = WsConn(reader, writer, player_id, name)
    live_conns.add(conn)

    if mode == "quick":
        try:
            # Prune closed entries
            quick_queue[:] = [q for q in quick_queue if not q.closed]
            if quick_queue:
                peer = quick_queue.pop(0)
                code = gen_room_code()
                while code in rooms:
                    code = gen_room_code()
                payload = json.dumps({"type": "matched", "room": code, "serverNow": now_ms()}, separators=(",", ":"))
                peer.send_text(payload)
                conn.send_text(payload)
            else:
                quick_queue.append(conn)
            await writer.drain()
            await handle_ws_loop(conn, lambda raw: conn.send_text("pong") if raw == "ping" else None)
        finally:
            live_conns.discard(conn)
            if conn in quick_queue:
                quick_queue.remove(conn)
        return

    room_code = sanitize_room(qs.get("room", [""])[0]) or gen_room_code()
    room = rooms.get(room_code)
    if room is None:
        if len(rooms) >= MAX_ROOMS:
            conn.send_text({"type": "error", "code": "SERVER_BUSY", "message": "当前房间已满，请稍后再试"})
            await writer.drain()
            conn.close_sync(1013, "Server busy")
            live_conns.discard(conn)
            return
        room = Room(room_code)
        rooms[room_code] = room

    if len(room.players) >= 2:
        conn.send_text({"type": "error", "code": "ROOM_FULL", "message": "房间已满（最多 2 人），请另建房间"})
        await writer.drain()
        conn.close_sync(1000, "Room full")
        live_conns.discard(conn)
        return

    conn.room_code = room_code
    player = Player(conn)
    room.players[player_id] = player
    room.updated_mono = time.monotonic()

    conn.send_text({
        "type": "room_state",
        "room": room_code,
        "selfId": player_id,
        "phase": room.phase,
        "players": [p.to_dict() for p in room.players.values()],
        "serverNow": now_ms(),
        "startAt": room.start_at or None,
        "endAt": room.end_at or None,
    })

    if len(room.players) == 2 and room.phase in ("waiting", "finished"):
        start_countdown(room)
    await writer.drain()

    def on_message(raw: str):
        if raw == "ping":
            conn.send_text("pong")
            return
        try:
            msg = json.loads(raw)
        except Exception:
            return
        if not isinstance(msg, dict):
            return
        mtype = msg.get("type")
        cur_ms = now_ms()
        room.updated_mono = time.monotonic()

        if mtype == "sync":
            if cur_ms - conn.last_sync_ms < SYNC_MIN_INTERVAL_MS:
                stats["droppedRateLimit"] += 1
                return
            conn.last_sync_ms = cur_ms
            try:
                sc = float(msg.get("score", 0))
            except Exception:
                sc = 0.0
            player.score = max(0.0, min(9999999.0, sc))
            player.combo = max(0, int(msg.get("combo", 0) or 0))
            player.fever = bool(msg.get("fever", False))
            player.wax_layer = max(1, int(msg.get("waxLayer", 1) or 1))
            room.broadcast({
                "type": "rival",
                "id": player.id,
                "name": player.name,
                "score": player.score,
                "combo": player.combo,
                "fever": player.fever,
                "waxLayer": player.wax_layer,
                "serverNow": cur_ms,
            }, exclude_id=player.id, droppable=True)
            return

        if mtype == "attack":
            if cur_ms - conn.last_attack_ms < ATTACK_MIN_COOLDOWN_MS:
                stats["droppedRateLimit"] += 1
                return
            conn.last_attack_ms = cur_ms
            kind = "freeze" if msg.get("kind") == "freeze" else "shock"
            try:
                dur = max(0.8, min(4.5, float(msg.get("duration", 2.0))))
            except Exception:
                dur = 2.0
            room.broadcast({
                "type": "under_attack",
                "kind": kind,
                "duration": dur,
                "fromName": player.name,
                "serverNow": cur_ms,
            }, exclude_id=player.id)
            return

        if mtype == "finish":
            try:
                fsc = int(round(float(msg.get("score", 0) or 0)))
            except Exception:
                fsc = 0
            player.score = max(player.score, min(9999999, fsc))
            player.max_combo = max(player.max_combo, int(msg.get("maxCombo", 0) or 0))
            player.wax_layer = max(player.wax_layer, int(msg.get("waxLayer", 1) or 1))
            player.finished = True
            if len(room.players) < 2 or all(p.finished for p in room.players.values()):
                finalize_room(room)
            return

        if mtype == "rematch":
            player.ready = True
            ready_ids = [p.id for p in room.players.values() if p.ready]
            room.broadcast({"type": "rematch_status", "readyIds": ready_ids, "serverNow": cur_ms})
            if len(room.players) == 2 and len(ready_ids) == 2:
                start_countdown(room)

    try:
        await handle_ws_loop(conn, on_message)
    finally:
        live_conns.discard(conn)
        if player_id in room.players:
            del room.players[player_id]
            room.updated_mono = time.monotonic()
            room.broadcast({"type": "rival_left", "name": player.name, "serverNow": now_ms()})
            if not room.players:
                room.cancel_timer()
                rooms.pop(room_code, None)
            elif room.phase in ("countdown", "playing"):
                finalize_room(room)
            else:
                room.phase = "waiting"


async def reaper_loop():
    while True:
        await asyncio.sleep(REAPER_INTERVAL_S)
        now_m = time.monotonic()
        for c in list(live_conns):
            if now_m - c.last_seen > IDLE_SOCKET_TIMEOUT_S:
                c.close_sync(1001, "Idle timeout")
        for code, r in list(rooms.items()):
            if not r.players or (r.phase == "waiting" and now_m - r.updated_mono > WAITING_ROOM_TTL_S):
                r.cancel_timer()
                rooms.pop(code, None)


async def main():
    asyncio.create_task(reaper_loop())
    server = await asyncio.start_server(handle_client, HOST, PORT, backlog=1024, reuse_address=True)
    print(f"[NebulaGel ECS WS] Listening on {HOST}:{PORT} (max_conns={MAX_CONNECTIONS}, max_rooms={MAX_ROOMS})", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
