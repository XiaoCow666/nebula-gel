#!/usr/bin/env python3
"""
Nebula Gel (星云捏捏) v5.2 — High-Concurrency Zero-Dependency asyncio WebSocket + User/ELO/Lobby API Server
Runs on Python 3.13 stdlib only (sqlite3 WAL + scrypt auth + epoll WebSockets, ~25 MB RAM).
Listens on 127.0.0.1:18765 by default (zero conflict with existing :8000 / :8765 services).
"""
import asyncio
import base64
import hashlib
import hmac
import html as html_lib
import json
import os
import random
import re
import resource
import secrets
import smtplib
import sqlite3
import ssl
import struct
import time
import urllib.request
from email.message import EmailMessage
from urllib.parse import parse_qs, urlsplit

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "18765"))
DB_PATH = os.environ.get("DB_PATH", "/opt/nebula-gel/data/nebula.db")

# Optional email delivery config (loaded via /opt/nebula-gel/mail.env; never hardcoded!)
FEEDBACK_TO_EMAIL = os.environ.get("FEEDBACK_TO_EMAIL", "daiyupeng5@gmail.com").strip()
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465") or "465")
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASS = os.environ.get("SMTP_PASS", "").strip()
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip() or SMTP_USER
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()
RESEND_FROM = os.environ.get("RESEND_FROM", "Nebula Gel <onboarding@resend.dev>").strip()
FEEDBACK_CATEGORIES = {"体验建议", "Bug 反馈", "数值平衡", "对战问题", "其他"}
FEEDBACK_WINDOW_S = 600.0
FEEDBACK_MAX_PER_WINDOW = 5
feedback_hits: dict[str, list[float]] = {}


def is_email_configured() -> bool:
    if not FEEDBACK_TO_EMAIL:
        return False
    return bool((SMTP_HOST and SMTP_USER and SMTP_PASS) or RESEND_API_KEY)

COUNTDOWN_MS = 3300
ROUND_MS = 45000
FINISH_GRACE_MS = 1200
MAX_PAYLOAD = 4096
MAX_HTTP_BODY = 32768
MAX_CONNECTIONS = int(os.environ.get("MAX_CONNECTIONS", "4000"))
MAX_ROOMS = int(os.environ.get("MAX_ROOMS", "2000"))
SYNC_MIN_INTERVAL_MS = 75
ATTACK_MIN_COOLDOWN_MS = 1800
RATE_MAX_MSGS_PER_SEC = 40
BACKPRESSURE_HIGH_WATER = 65536
IDLE_SOCKET_TIMEOUT_S = 40.0
WAITING_ROOM_TTL_S = 300.0
REAPER_INTERVAL_S = 15.0
SESSION_TTL_S = 30 * 24 * 3600
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
ROOM_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_\u4e00-\u9fa5]{2,16}$")

VALID_AVATARS = {
    "moon_glass", "sakura_mist", "abyss_aqua", "amber_gold",
    "aurora_jade", "dusk_violet", "obsidian_lav", "prism_dust",
    "matcha_cream", "strawberry_milk", "cyber_neon", "porcelain_celadon",
    "cosmic_opal", "royal_velvet",
}

CORS_HEADERS = (
    "Access-Control-Allow-Origin: *\r\n"
    "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
    "Access-Control-Allow-Headers: Content-Type, Authorization\r\n"
    "Access-Control-Max-Age: 86400\r\n"
)


def now_ms() -> int:
    return int(time.time() * 1000)


def now_s() -> int:
    return int(time.time())


def sanitize_room(raw: str) -> str:
    return "".join(ch for ch in (raw or "").upper() if ch.isalnum())[:8]


def sanitize_name(raw: str) -> str:
    s = "".join(ch for ch in (raw or "").strip() if ch not in "\r\n\t<>")[:12]
    return s or f"玩家{random.randint(100, 999)}"


def sanitize_avatar(raw: str) -> str:
    return raw if raw in VALID_AVATARS else "moon_glass"


def gen_room_code() -> str:
    return "".join(random.choice(ROOM_CHARS) for _ in range(4))


def rank_name(rating: int) -> str:
    if rating >= 1900:
        return "王者"
    if rating >= 1700:
        return "星耀"
    if rating >= 1500:
        return "钻石"
    if rating >= 1300:
        return "铂金"
    if rating >= 1150:
        return "黄金"
    if rating >= 1000:
        return "白银"
    return "青铜"


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"{salt.hex()}:{dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    if not stored or ":" not in stored:
        return False
    salt_hex, dk_hex = stored.split(":", 1)
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(dk_hex)
    except ValueError:
        return False
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return hmac.compare_digest(dk, expected)


def calc_elo(ra: int, rb: int, result_a: float, k: int = 32) -> tuple[int, int]:
    ea = 1.0 / (1.0 + 10.0 ** ((rb - ra) / 400.0))
    eb = 1.0 - ea
    da = int(round(k * (result_a - ea)))
    db = int(round(k * ((1.0 - result_a) - eb)))
    # Ensure meaningful feedback on decisive wins/losses
    if result_a == 1.0 and da < 8:
        da = 8
    if result_a == 0.0 and db < 8:
        db = 8
    new_a = max(100, ra + da)
    new_b = max(100, rb + db)
    return (new_a - ra), (new_b - rb)


# --- SQLite WAL Persistence ---
def init_db(path: str) -> sqlite3.Connection:
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY,
            username TEXT UNIQUE,
            nickname TEXT NOT NULL,
            avatar TEXT NOT NULL DEFAULT 'moon_glass',
            pw_hash TEXT NOT NULL DEFAULT '',
            is_guest INTEGER NOT NULL DEFAULT 1,
            rating INTEGER NOT NULL DEFAULT 1000,
            wins INTEGER NOT NULL DEFAULT 0,
            losses INTEGER NOT NULL DEFAULT 0,
            ties INTEGER NOT NULL DEFAULT 0,
            best_score INTEGER NOT NULL DEFAULT 0,
            stage_cleared INTEGER NOT NULL DEFAULT 0,
            cloud_save TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY,
            user_id TEXT NOT NULL,
            expires_at INTEGER NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            room TEXT NOT NULL,
            p1_id TEXT NOT NULL,
            p1_name TEXT NOT NULL,
            p1_score INTEGER NOT NULL,
            p2_id TEXT NOT NULL,
            p2_name TEXT NOT NULL,
            p2_score INTEGER NOT NULL,
            winner_id TEXT,
            p1_delta INTEGER NOT NULL DEFAULT 0,
            p2_delta INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_rating ON users(rating DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_users_best ON users(best_score DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_matches_p1 ON matches(p1_id, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_matches_p2 ON matches(p2_id, created_at DESC)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category TEXT NOT NULL,
            content TEXT NOT NULL,
            contact TEXT NOT NULL DEFAULT '',
            user_id TEXT NOT NULL DEFAULT '',
            nickname TEXT NOT NULL DEFAULT '',
            client_ip TEXT NOT NULL DEFAULT '',
            meta_json TEXT NOT NULL DEFAULT '{}',
            email_status TEXT NOT NULL DEFAULT 'pending',
            created_at INTEGER NOT NULL
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_feedback_created ON feedback(created_at DESC)")
    return conn


db = init_db(DB_PATH)


def send_feedback_email_sync(fb_id: int, category: str, content: str, contact: str, nickname: str, user_id: str, meta: dict, client_ip: str):
    if not is_email_configured():
        try:
            db.execute("UPDATE feedback SET email_status = 'unconfigured' WHERE id = ?", (fb_id,))
        except Exception:
            pass
        return

    ts_str = time.strftime("%Y-%m-%d %H:%M:%S +0800", time.localtime(time.time()))
    subject = f"[星云捏捏反馈 · {category}] #{fb_id}"
    who = f"{nickname or '匿名玩家'}" + (f" ({user_id})" if user_id else "")
    meta_pretty = json.dumps(meta, ensure_ascii=False, indent=2) if meta else "{}"
    text_body = (
        f"收到一条新的「星云捏捏」意见反馈\n"
        f"--------------------------------\n"
        f"编号: #{fb_id}\n"
        f"分类: {category}\n"
        f"时间: {ts_str}\n"
        f"玩家: {who}\n"
        f"联系方式: {contact or '未填写'}\n"
        f"IP: {client_ip or 'unknown'}\n"
        f"--------------------------------\n"
        f"{content}\n"
        f"--------------------------------\n"
        f"环境诊断:\n{meta_pretty}\n"
    )
    html_body = (
        f"<div style='font-family:-apple-system,PingFang SC,sans-serif;max-width:560px;margin:0 auto;padding:18px;border:1px solid #e6e8ee;border-radius:14px;color:#1b2030'>"
        f"<h2 style='margin:0 0 10px;font-size:18px'>星云捏捏 · 意见反馈 #{fb_id}</h2>"
        f"<p style='margin:4px 0;font-size:13px;color:#4a5568'><b>分类：</b>{html_lib.escape(category)} &nbsp;|&nbsp; <b>玩家：</b>{html_lib.escape(who)}</p>"
        f"<p style='margin:4px 0;font-size:13px;color:#4a5568'><b>联系方式：</b>{html_lib.escape(contact or '未填写')} &nbsp;|&nbsp; <b>时间：</b>{ts_str}</p>"
        f"<div style='margin:14px 0;padding:12px 14px;background:#f5f7fb;border-radius:10px;white-space:pre-wrap;font-size:14px;line-height:1.6'>{html_lib.escape(content)}</div>"
        f"<pre style='margin:10px 0 0;padding:10px;background:#0f1320;color:#c9d6ea;border-radius:8px;font-size:11px;overflow:auto'>{html_lib.escape(meta_pretty)}\nIP: {html_lib.escape(client_ip or 'unknown')}</pre>"
        f"</div>"
    )

    try:
        if SMTP_HOST and SMTP_USER and SMTP_PASS:
            msg = EmailMessage()
            msg["Subject"] = subject
            msg["From"] = SMTP_FROM
            msg["To"] = FEEDBACK_TO_EMAIL
            msg.set_content(text_body)
            msg.add_alternative(html_body, subtype="html")
            if SMTP_PORT == 465:
                with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=12, context=ssl.create_default_context()) as srv:
                    srv.login(SMTP_USER, SMTP_PASS)
                    srv.send_message(msg)
            else:
                with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=12) as srv:
                    srv.ehlo()
                    srv.starttls(context=ssl.create_default_context())
                    srv.login(SMTP_USER, SMTP_PASS)
                    srv.send_message(msg)
        else:
            payload = json.dumps({
                "from": RESEND_FROM,
                "to": [FEEDBACK_TO_EMAIL],
                "subject": subject,
                "text": text_body,
                "html": html_body,
            }).encode("utf-8")
            req = urllib.request.Request(
                "https://api.resend.com/emails",
                data=payload,
                method="POST",
                headers={
                    "Authorization": f"Bearer {RESEND_API_KEY}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "User-Agent": "NebulaGel-Feedback/1.0",
                },
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                resp.read()
        db.execute("UPDATE feedback SET email_status = 'sent' WHERE id = ?", (fb_id,))
        print(f"[Feedback] #{fb_id} email sent to {FEEDBACK_TO_EMAIL}", flush=True)
    except Exception as e:
        err_str = f"failed:{str(e)[:120]}"
        try:
            db.execute("UPDATE feedback SET email_status = ? WHERE id = ?", (err_str, fb_id))
        except Exception:
            pass
        print(f"[Feedback] #{fb_id} email error: {e}", flush=True)


def user_public(row) -> dict:
    rating = int(row["rating"])
    cs = {}
    try:
        cs = json.loads(row["cloud_save"] or "{}")
    except Exception:
        cs = {}
    return {
        "id": row["id"],
        "username": row["username"] or "",
        "nickname": row["nickname"],
        "avatar": row["avatar"],
        "isGuest": bool(row["is_guest"]),
        "rating": rating,
        "rankName": rank_name(rating),
        "wins": int(row["wins"]),
        "losses": int(row["losses"]),
        "ties": int(row["ties"]),
        "bestScore": int(row["best_score"]),
        "stageCleared": int(row["stage_cleared"]),
        "cloudSave": cs,
    }


def create_session(user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    exp = now_s() + SESSION_TTL_S
    db.execute("INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, ?)", (token, user_id, exp))
    return token


def get_user_by_token(token: str):
    if not token or len(token) < 16:
        return None
    row = db.execute(
        """
        SELECT u.* FROM sessions s
        JOIN users u ON u.id = s.user_id
        WHERE s.token = ? AND s.expires_at > ?
        """,
        (token, now_s()),
    ).fetchone()
    return row


def get_user_matches(user_id: str, limit: int = 10) -> list[dict]:
    rows = db.execute(
        """
        SELECT room, p1_id, p1_name, p1_score, p2_id, p2_name, p2_score,
               winner_id, p1_delta, p2_delta, created_at
        FROM matches
        WHERE p1_id = ? OR p2_id = ?
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (user_id, user_id, limit),
    ).fetchall()
    out = []
    for r in rows:
        is_p1 = r["p1_id"] == user_id
        my_score = int(r["p1_score"] if is_p1 else r["p2_score"])
        rv_name = r["p2_name"] if is_p1 else r["p1_name"]
        rv_score = int(r["p2_score"] if is_p1 else r["p1_score"])
        delta = int(r["p1_delta"] if is_p1 else r["p2_delta"])
        if r["winner_id"] is None:
            outcome = "tie"
        elif r["winner_id"] == user_id:
            outcome = "win"
        else:
            outcome = "lose"
        out.append({
            "room": r["room"],
            "outcome": outcome,
            "myScore": my_score,
            "rivalName": rv_name,
            "rivalScore": rv_score,
            "delta": delta,
            "createdAt": int(r["created_at"]),
        })
    return out


def merge_cloud_save(existing: dict, incoming: dict) -> dict:
    if not isinstance(existing, dict):
        existing = {}
    if not isinstance(incoming, dict):
        incoming = {}
    unlocked = list(dict.fromkeys(
        (existing.get("unlockedSpecimens") or ["moon_glass"])
        + (incoming.get("unlockedSpecimens") or [])
    ))
    achs = list(dict.fromkeys(
        (existing.get("achievements") or [])
        + (incoming.get("achievements") or [])
    ))
    merged = {
        "bestScore": max(int(existing.get("bestScore", 0) or 0), int(incoming.get("bestScore", 0) or 0)),
        "stageCleared": max(int(existing.get("stageCleared", 0) or 0), int(incoming.get("stageCleared", 0) or 0)),
        "unlockedSpecimens": unlocked[:30],
        "achievements": achs[:40],
        "activeSpecimenId": sanitize_avatar(incoming.get("activeSpecimenId") or existing.get("activeSpecimenId") or "moon_glass"),
        "codexProgress": max(0, min(100, int(incoming.get("codexProgress", existing.get("codexProgress", 0)) or 0))),
        "tutorialDone": bool(existing.get("tutorialDone") or incoming.get("tutorialDone")),
        "eggFound": bool(existing.get("eggFound") or incoming.get("eggFound")),
        "wins1v1": max(int(existing.get("wins1v1", 0) or 0), int(incoming.get("wins1v1", 0) or 0)),
    }
    return merged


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
        "last_attack_ms", "win_start", "win_count", "player_id",
        "user_id", "name", "avatar", "rating", "room_code"
    )

    def __init__(self, reader, writer, player_id: str, name: str, user_id: str = "", avatar: str = "moon_glass", rating: int = 1000):
        self.reader = reader
        self.writer = writer
        self.closed = False
        self.last_seen = time.monotonic()
        self.last_sync_ms = 0
        self.last_attack_ms = 0
        self.win_start = time.monotonic()
        self.win_count = 0
        self.player_id = player_id
        self.user_id = user_id
        self.name = name
        self.avatar = avatar
        self.rating = rating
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
    __slots__ = ("id", "user_id", "name", "avatar", "rating", "score", "combo", "fever", "wax_layer", "max_combo", "finished", "ready", "conn")

    def __init__(self, conn: WsConn):
        self.id = conn.player_id
        self.user_id = conn.user_id
        self.name = conn.name
        self.avatar = conn.avatar
        self.rating = conn.rating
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
            "userId": self.user_id,
            "name": self.name,
            "avatar": self.avatar,
            "rating": self.rating,
            "rankName": rank_name(self.rating),
            "score": self.score,
            "combo": self.combo,
            "fever": self.fever,
            "waxLayer": self.wax_layer,
            "maxCombo": self.max_combo,
            "ready": self.ready,
        }


class Room:
    __slots__ = ("code", "phase", "round", "start_at", "end_at", "created_mono", "updated_mono", "is_public", "finish_task", "players")

    def __init__(self, code: str, is_public: bool = False):
        self.code = code
        self.phase = "waiting"
        self.round = 0
        self.start_at = 0
        self.end_at = 0
        self.created_mono = time.monotonic()
        self.updated_mono = self.created_mono
        self.is_public = is_public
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
stats = {"totalMessages": 0, "droppedBackpressure": 0, "droppedRateLimit": 0}
live_conns: set[WsConn] = set()
quick_queue: list[WsConn] = []
rooms: dict[str, Room] = {}


def finalize_room(room: Room):
    if room.phase == "finished":
        return
    room.cancel_timer()
    room.phase = "finished"
    room.updated_mono = time.monotonic()
    raw_players = list(room.players.values())
    raw_players.sort(key=lambda p: p.score, reverse=True)
    tie = len(raw_players) >= 2 and int(round(raw_players[0].score)) == int(round(raw_players[1].score))
    winner_id = None if (tie or not raw_players) else raw_players[0].id
    winner_uid = None if (tie or not raw_players) else (raw_players[0].user_id or None)

    rating_deltas: dict[str, dict] = {}
    if len(raw_players) == 2 and raw_players[0].user_id and raw_players[1].user_id and raw_players[0].user_id != raw_players[1].user_id:
        p1, p2 = raw_players[0], raw_players[1]
        res1 = 0.5 if tie else 1.0
        d1, d2 = calc_elo(p1.rating, p2.rating, res1)
        p1.rating = max(100, p1.rating + d1)
        p2.rating = max(100, p2.rating + d2)
        p1.conn.rating = p1.rating
        p2.conn.rating = p2.rating
        rating_deltas[p1.id] = {"delta": d1, "newRating": p1.rating, "rankName": rank_name(p1.rating)}
        rating_deltas[p2.id] = {"delta": d2, "newRating": p2.rating, "rankName": rank_name(p2.rating)}
        ts = now_s()
        try:
            for p, d, w, l, t in (
                (p1, d1, 0 if tie else 1, 0, 1 if tie else 0),
                (p2, d2, 0, 0 if tie else 1, 1 if tie else 0),
            ):
                sc = int(round(p.score))
                db.execute(
                    """
                    UPDATE users
                    SET rating = MAX(100, rating + ?),
                        wins = wins + ?,
                        losses = losses + ?,
                        ties = ties + ?,
                        best_score = MAX(best_score, ?),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (d, w, l, t, sc, ts, p.user_id),
                )
            db.execute(
                """
                INSERT INTO matches (room, p1_id, p1_name, p1_score, p2_id, p2_name, p2_score, winner_id, p1_delta, p2_delta, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (room.code, p1.user_id, p1.name, int(round(p1.score)), p2.user_id, p2.name, int(round(p2.score)), winner_uid, d1, d2, ts),
            )
        except Exception as e:
            print(f"[DB] match persist err: {e}", flush=True)
    elif len(raw_players) >= 1:
        # Still update best_score for authenticated players
        ts = now_s()
        for p in raw_players:
            if p.user_id:
                try:
                    db.execute(
                        "UPDATE users SET best_score = MAX(best_score, ?), updated_at = ? WHERE id = ?",
                        (int(round(p.score)), ts, p.user_id),
                    )
                except Exception:
                    pass

    plist = [
        {
            "id": p.id,
            "userId": p.user_id,
            "name": p.name,
            "avatar": p.avatar,
            "rating": p.rating,
            "rankName": rank_name(p.rating),
            "score": int(round(p.score)),
            "maxCombo": p.max_combo,
            "waxLayer": p.wax_layer,
        }
        for p in raw_players
    ]
    room.broadcast({
        "type": "result",
        "room": room.code,
        "players": plist,
        "winnerId": winner_id,
        "tie": tie,
        "ratingDeltas": rating_deltas,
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
        f"{CORS_HEADERS}"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii") + body
    writer.write(resp)


def send_http_no_content(writer: asyncio.StreamWriter):
    resp = (
        f"HTTP/1.1 204 No Content\r\n"
        f"{CORS_HEADERS}"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    writer.write(resp)


def extract_bearer(headers: dict) -> str:
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


async def read_http_body(reader: asyncio.StreamReader, headers: dict) -> dict:
    try:
        clen = int(headers.get("content-length", "0") or "0")
    except ValueError:
        return {}
    if clen <= 0:
        return {}
    if clen > MAX_HTTP_BODY:
        raise ValueError("BODY_TOO_LARGE")
    raw = await asyncio.wait_for(reader.readexactly(clen), timeout=8.0)
    try:
        data = json.loads(raw.decode("utf-8", errors="ignore"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


async def handle_api(method: str, path: str, headers: dict, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, client_ip: str = ""):
    if method == "OPTIONS":
        send_http_no_content(writer)
        return

    api_path = path[path.find("/api/"):] if "/api/" in path else path
    try:
        body = await read_http_body(reader, headers) if method == "POST" else {}
    except Exception:
        send_http_json(writer, 400, "Bad Request", {"ok": False, "error": "请求体过大或格式错误"})
        return

    token = extract_bearer(headers)

    if api_path == "/api/guest" and method == "POST":
        nick = sanitize_name(body.get("nickname", ""))
        avatar = sanitize_avatar(body.get("avatar", "moon_glass"))
        uid = "u_" + secrets.token_hex(6)
        ts = now_s()
        db.execute(
            """
            INSERT INTO users (id, username, nickname, avatar, pw_hash, is_guest, rating, created_at, updated_at)
            VALUES (?, NULL, ?, ?, '', 1, 1000, ?, ?)
            """,
            (uid, nick, avatar, ts, ts),
        )
        tok = create_session(uid)
        row = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        send_http_json(writer, 200, "OK", {"ok": True, "token": tok, "user": user_public(row)})
        return

    if api_path == "/api/register" and method == "POST":
        username = str(body.get("username", "")).strip()
        password = str(body.get("password", ""))
        nickname = sanitize_name(body.get("nickname") or username)
        avatar = sanitize_avatar(body.get("avatar", "moon_glass"))
        if not USERNAME_RE.match(username):
            send_http_json(writer, 400, "Bad Request", {"ok": False, "error": "账号需为 2-16 位中英文、数字或下划线"})
            return
        if len(password) < 4 or len(password) > 64:
            send_http_json(writer, 400, "Bad Request", {"ok": False, "error": "密码至少需要 4 位"})
            return
        exists = db.execute("SELECT 1 FROM users WHERE lower(username) = lower(?)", (username,)).fetchone()
        if exists:
            send_http_json(writer, 409, "Conflict", {"ok": False, "error": "该账号已被注册，请换一个或直接登录"})
            return
        uid = "u_" + secrets.token_hex(6)
        ts = now_s()
        pw_hash = hash_password(password)
        db.execute(
            """
            INSERT INTO users (id, username, nickname, avatar, pw_hash, is_guest, rating, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 0, 1000, ?, ?)
            """,
            (uid, username, nickname, avatar, pw_hash, ts, ts),
        )
        tok = create_session(uid)
        row = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        send_http_json(writer, 200, "OK", {"ok": True, "token": tok, "user": user_public(row)})
        return

    if api_path == "/api/login" and method == "POST":
        username = str(body.get("username", "")).strip()
        password = str(body.get("password", ""))
        row = db.execute("SELECT * FROM users WHERE lower(username) = lower(?)", (username,)).fetchone()
        if not row or not verify_password(password, row["pw_hash"]):
            send_http_json(writer, 401, "Unauthorized", {"ok": False, "error": "账号或密码不正确"})
            return
        tok = create_session(row["id"])
        send_http_json(writer, 200, "OK", {"ok": True, "token": tok, "user": user_public(row)})
        return

    if api_path == "/api/me" and method == "GET":
        row = get_user_by_token(token)
        if not row:
            send_http_json(writer, 401, "Unauthorized", {"ok": False, "error": "登录已过期，请重新登录"})
            return
        send_http_json(writer, 200, "OK", {
            "ok": True,
            "user": user_public(row),
            "matches": get_user_matches(row["id"], 10),
        })
        return

    if api_path == "/api/profile" and method == "POST":
        row = get_user_by_token(token)
        if not row:
            send_http_json(writer, 401, "Unauthorized", {"ok": False, "error": "请先登录"})
            return
        nick = sanitize_name(body.get("nickname") or row["nickname"])
        avatar = sanitize_avatar(body.get("avatar") or row["avatar"])
        ts = now_s()
        new_username = str(body.get("username", "")).strip()
        new_password = str(body.get("password", ""))
        if new_username or new_password:
            if not row["is_guest"]:
                send_http_json(writer, 400, "Bad Request", {"ok": False, "error": "正式账号已绑定账号名"})
                return
            if not USERNAME_RE.match(new_username):
                send_http_json(writer, 400, "Bad Request", {"ok": False, "error": "账号需为 2-16 位中英文、数字或下划线"})
                return
            if len(new_password) < 4 or len(new_password) > 64:
                send_http_json(writer, 400, "Bad Request", {"ok": False, "error": "密码至少需要 4 位"})
                return
            exists = db.execute("SELECT 1 FROM users WHERE lower(username) = lower(?) AND id != ?", (new_username, row["id"])).fetchone()
            if exists:
                send_http_json(writer, 409, "Conflict", {"ok": False, "error": "该账号名已被占用"})
                return
            db.execute(
                "UPDATE users SET username = ?, pw_hash = ?, is_guest = 0, nickname = ?, avatar = ?, updated_at = ? WHERE id = ?",
                (new_username, hash_password(new_password), nick, avatar, ts, row["id"]),
            )
        else:
            db.execute(
                "UPDATE users SET nickname = ?, avatar = ?, updated_at = ? WHERE id = ?",
                (nick, avatar, ts, row["id"]),
            )
        updated = db.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
        send_http_json(writer, 200, "OK", {"ok": True, "user": user_public(updated)})
        return

    if api_path == "/api/sync-save" and method == "POST":
        row = get_user_by_token(token)
        if not row:
            send_http_json(writer, 401, "Unauthorized", {"ok": False, "error": "请先登录"})
            return
        try:
            existing = json.loads(row["cloud_save"] or "{}")
        except Exception:
            existing = {}
        merged = merge_cloud_save(existing, body.get("save") or body)
        ts = now_s()
        db.execute(
            """
            UPDATE users
            SET cloud_save = ?,
                best_score = MAX(best_score, ?),
                stage_cleared = MAX(stage_cleared, ?),
                updated_at = ?
            WHERE id = ?
            """,
            (json.dumps(merged, ensure_ascii=False), merged["bestScore"], merged["stageCleared"], ts, row["id"]),
        )
        updated = db.execute("SELECT * FROM users WHERE id = ?", (row["id"],)).fetchone()
        send_http_json(writer, 200, "OK", {"ok": True, "cloudSave": merged, "user": user_public(updated)})
        return

    if api_path == "/api/leaderboard" and method == "GET":
        by_rating_rows = db.execute(
            "SELECT nickname, avatar, rating, wins, losses, ties, best_score FROM users ORDER BY rating DESC, wins DESC LIMIT 20"
        ).fetchall()
        by_score_rows = db.execute(
            "SELECT nickname, avatar, rating, wins, losses, ties, best_score FROM users WHERE best_score > 0 ORDER BY best_score DESC LIMIT 20"
        ).fetchall()
        by_rating = [
            {
                "nickname": r["nickname"], "avatar": r["avatar"], "rating": int(r["rating"]),
                "rankName": rank_name(int(r["rating"])), "wins": int(r["wins"]),
                "losses": int(r["losses"]), "bestScore": int(r["best_score"]),
            }
            for r in by_rating_rows
        ]
        by_score = [
            {
                "nickname": r["nickname"], "avatar": r["avatar"], "rating": int(r["rating"]),
                "rankName": rank_name(int(r["rating"])), "wins": int(r["wins"]),
                "losses": int(r["losses"]), "bestScore": int(r["best_score"]),
            }
            for r in by_score_rows
        ]
        now_m = time.monotonic()
        open_rooms = []
        for r in rooms.values():
            if r.is_public and r.phase == "waiting" and len(r.players) == 1:
                host = next(iter(r.players.values()))
                open_rooms.append({
                    "room": r.code,
                    "hostName": host.name,
                    "hostRating": host.rating,
                    "hostRank": rank_name(host.rating),
                    "hostAvatar": host.avatar,
                    "waitSec": max(0, int(now_m - r.created_mono)),
                })
        open_rooms.sort(key=lambda x: x["waitSec"])
        send_http_json(writer, 200, "OK", {
            "ok": True,
            "onlineCount": len(live_conns),
            "activeRooms": len(rooms),
            "openRooms": open_rooms[:20],
            "byRating": by_rating,
            "byScore": by_score,
        })
        return

    if api_path == "/api/feedback" and method == "POST":
        ip_key = (
            headers.get("x-real-ip")
            or (headers.get("x-forwarded-for", "").split(",")[0].strip())
            or client_ip
            or "unknown"
        )[:64]
        now_m = time.monotonic()
        hits = [t for t in feedback_hits.get(ip_key, []) if now_m - t < FEEDBACK_WINDOW_S]
        if len(hits) >= FEEDBACK_MAX_PER_WINDOW:
            feedback_hits[ip_key] = hits
            send_http_json(writer, 429, "Too Many Requests", {"ok": False, "error": "提交太频繁，请稍后再试"})
            return
        hits.append(now_m)
        feedback_hits[ip_key] = hits

        category = str(body.get("category", "体验建议")).strip()
        if category not in FEEDBACK_CATEGORIES:
            category = "体验建议"
        content = str(body.get("content", "")).strip()
        if len(content) < 2 or len(content) > 600:
            send_http_json(writer, 400, "Bad Request", {"ok": False, "error": "反馈内容需在 2 到 600 字之间"})
            return
        contact = str(body.get("contact", "")).strip()[:80]
        raw_meta = body.get("meta")
        meta = raw_meta if isinstance(raw_meta, dict) else {}
        meta_json = json.dumps(meta, ensure_ascii=False)[:1000]

        user_row = get_user_by_token(token) if token else None
        uid = user_row["id"] if user_row else ""
        nick = user_row["nickname"] if user_row else sanitize_name(meta.get("nickname", "")) if meta.get("nickname") else "匿名玩家"
        ts = now_s()
        init_status = "pending" if is_email_configured() else "unconfigured"
        cur = db.execute(
            """
            INSERT INTO feedback (category, content, contact, user_id, nickname, client_ip, meta_json, email_status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (category, content, contact, uid, nick, ip_key, meta_json, init_status, ts),
        )
        fb_id = int(cur.lastrowid or 0)
        if is_email_configured():
            asyncio.create_task(asyncio.to_thread(
                send_feedback_email_sync, fb_id, category, content, contact, nick, uid, meta, ip_key
            ))
        send_http_json(writer, 200, "OK", {
            "ok": True,
            "id": fb_id,
            "emailConfigured": is_email_configured(),
            "message": "反馈已收到，感谢你的建议！",
        })
        return

    send_http_json(writer, 404, "Not Found", {"ok": False, "error": "API not found"})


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

    if path.startswith("/api/") or "/api/" in path:
        peer = writer.get_extra_info("peername")
        peer_ip = str(peer[0]) if isinstance(peer, (tuple, list)) and peer else ""
        await handle_api(method, path, headers, reader, writer, client_ip=peer_ip)
        await writer.drain()
        writer.close()
        return

    if path.endswith("/health"):
        active_matches = sum(1 for r in rooms.values() if r.phase in ("countdown", "playing"))
        send_http_json(writer, 200, "OK", {
            "ok": True,
            "service": "nebula-gel-ecs-ws-v54",
            "emailConfigured": is_email_configured(),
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
    token = qs.get("token", [""])[0]
    auth_row = get_user_by_token(token) if token else None
    if auth_row:
        user_id = auth_row["id"]
        name = auth_row["nickname"]
        avatar = auth_row["avatar"]
        rating = int(auth_row["rating"])
    else:
        user_id = ""
        name = sanitize_name(qs.get("name", [""])[0])
        avatar = sanitize_avatar(qs.get("avatar", ["moon_glass"])[0])
        rating = 1000

    mode = qs.get("mode", [""])[0]
    is_public = qs.get("public", ["1"])[0] != "0"

    conn = WsConn(reader, writer, player_id, name, user_id=user_id, avatar=avatar, rating=rating)
    live_conns.add(conn)

    if mode == "quick":
        try:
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
        room = Room(room_code, is_public=is_public)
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
        "isPublic": room.is_public,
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
                dur = max(0.8, min(5.0, float(msg.get("duration", 2.0))))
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
    print(f"[NebulaGel ECS WS v5.2] Listening on {HOST}:{PORT} db={DB_PATH}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
