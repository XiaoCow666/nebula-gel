#!/usr/bin/env python3
"""Nebula Gel (星云捏捏) v5.6 — Unified High-Concurrency asyncio WebSocket + User/ELO/Feedback API + Static Server."""
import asyncio, base64, gzip, hashlib, hmac, html as html_lib, json, os, random, re
import secrets, smtplib, sqlite3, ssl, struct, sys, time, urllib.request
try:
    import resource
except ImportError:
    resource = None
from email.message import EmailMessage
from urllib.parse import parse_qs, urlsplit

HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "18765"))
DB_PATH = os.environ.get("DB_PATH", "/opt/nebula-gel/data/nebula.db")
SERVE_STATIC_DIR = os.environ.get("SERVE_STATIC_DIR", "").strip()

FEEDBACK_TO_EMAIL = os.environ.get("FEEDBACK_TO_EMAIL", "daiyupeng5@gmail.com").strip()
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "465") or "465")
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASS = os.environ.get("SMTP_PASS", "").strip()
SMTP_FROM = os.environ.get("SMTP_FROM", "").strip() or SMTP_USER
RESEND_API_KEY = os.environ.get("RESEND_API_KEY", "").strip()
RESEND_FROM = os.environ.get("RESEND_FROM", "Nebula Gel <onboarding@resend.dev>").strip()

COUNTDOWN_MS, ROUND_MS, FINISH_GRACE_MS = 3300, 45000, 1200
MAX_PAYLOAD, MAX_HTTP_BODY = 4096, 32768
MAX_CONNECTIONS = int(os.environ.get("MAX_CONNECTIONS", "4000"))
MAX_ROOMS = int(os.environ.get("MAX_ROOMS", "2000"))
SYNC_MIN_MS, ATTACK_MIN_MS, RATE_MAX_MPS = 75, 1800, 40
BACKPRESSURE_HW, IDLE_TIMEOUT_S, WAITING_TTL_S, REAPER_S = 65536, 40.0, 300.0, 15.0
SESSION_TTL_S, TOKEN_CACHE_TTL_S, TOKEN_CACHE_MAX, LB_CACHE_TTL_S = 30 * 86400, 60.0, 4096, 2.0
FB_WINDOW_S, FB_MAX_PER_WIN = 600.0, 5
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
ROOM_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
USERNAME_RE = re.compile(r"^[a-zA-Z0-9_\u4e00-\u9fa5]{2,16}$")
FEEDBACK_CATEGORIES = {"体验建议", "Bug 反馈", "数值平衡", "对战问题", "其他"}
VALID_AVATARS = {
    "moon_glass", "sakura_mist", "abyss_aqua", "amber_gold", "aurora_jade", "dusk_violet",
    "obsidian_lav", "prism_dust", "matcha_cream", "strawberry_milk", "cyber_neon",
    "porcelain_celadon", "cosmic_opal", "royal_velvet",
}
CORS = (
    "Access-Control-Allow-Origin: *\r\n"
    "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
    "Access-Control-Allow-Headers: Content-Type, Authorization\r\n"
    "Access-Control-Max-Age: 86400\r\n"
)
_BYTE_ORDER = sys.byteorder
_MASK_PAD_4K = b"\x00" * 0

now_ms = lambda: int(time.time() * 1000)
now_s = lambda: int(time.time())
sanitize_room = lambda raw: "".join(c for c in (raw or "").upper() if c.isalnum())[:8]
sanitize_name = lambda raw: ("".join(c for c in (raw or "").strip() if c not in "\r\n\t<>")[:12] or f"玩家{random.randint(100, 999)}")
sanitize_avatar = lambda raw: raw if raw in VALID_AVATARS else "moon_glass"
gen_room_code = lambda: "".join(random.choice(ROOM_CHARS) for _ in range(4))


def rank_name(r: int) -> str:
    for threshold, name in ((1900, "王者"), (1700, "星耀"), (1500, "钻石"), (1300, "铂金"), (1150, "黄金"), (1000, "白银")):
        if r >= threshold:
            return name
    return "青铜"


def is_email_configured() -> bool:
    return bool(FEEDBACK_TO_EMAIL and ((SMTP_HOST and SMTP_USER and SMTP_PASS) or RESEND_API_KEY))


def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}:{hashlib.scrypt(pw.encode('utf-8'), salt=salt, n=16384, r=8, p=1, dklen=32).hex()}"


def verify_password(pw: str, stored: str) -> bool:
    if not stored or ":" not in stored:
        return False
    sh, dh = stored.split(":", 1)
    try:
        dk = hashlib.scrypt(pw.encode("utf-8"), salt=bytes.fromhex(sh), n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, bytes.fromhex(dh))
    except ValueError:
        return False


def calc_elo(ra: int, rb: int, result_a: float, k: int = 32) -> tuple[int, int]:
    ea = 1.0 / (1.0 + 10.0 ** ((rb - ra) / 400.0))
    da = int(round(k * (result_a - ea)))
    db = int(round(k * ((1.0 - result_a) - (1.0 - ea))))
    if result_a == 1.0 and da < 8:
        da = 8
    elif result_a == 0.0 and db < 8:
        db = 8
    return max(100, ra + da) - ra, max(100, rb + db) - rb


def unmask_payload(raw: bytes, mask: bytes) -> bytes:
    """C-speed WebSocket frame XOR unmasking (~60x faster than Python byte loop)."""
    n = len(raw)
    if not n:
        return b""
    fm = (mask * ((n >> 2) + 1))[:n]
    return (int.from_bytes(raw, _BYTE_ORDER) ^ int.from_bytes(fm, _BYTE_ORDER)).to_bytes(n, _BYTE_ORDER)


def encode_frame(opcode: int, payload: bytes) -> bytes:
    n = len(payload)
    if n < 126:
        hdr = bytes((0x80 | opcode, n))
    elif n < 65536:
        hdr = struct.pack("!BBH", 0x80 | opcode, 126, n)
    else:
        hdr = struct.pack("!BBQ", 0x80 | opcode, 127, n)
    return hdr + payload


def init_db(path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id TEXT PRIMARY KEY, username TEXT UNIQUE, nickname TEXT NOT NULL,
            avatar TEXT NOT NULL DEFAULT 'moon_glass', pw_hash TEXT NOT NULL DEFAULT '',
            is_guest INTEGER NOT NULL DEFAULT 1, rating INTEGER NOT NULL DEFAULT 1000,
            wins INTEGER NOT NULL DEFAULT 0, losses INTEGER NOT NULL DEFAULT 0,
            ties INTEGER NOT NULL DEFAULT 0, best_score INTEGER NOT NULL DEFAULT 0,
            stage_cleared INTEGER NOT NULL DEFAULT 0, cloud_save TEXT NOT NULL DEFAULT '{}',
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sessions (
            token TEXT PRIMARY KEY, user_id TEXT NOT NULL, expires_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS matches (
            id INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT NOT NULL,
            p1_id TEXT NOT NULL, p1_name TEXT NOT NULL, p1_score INTEGER NOT NULL,
            p2_id TEXT NOT NULL, p2_name TEXT NOT NULL, p2_score INTEGER NOT NULL,
            winner_id TEXT, p1_delta INTEGER NOT NULL DEFAULT 0,
            p2_delta INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS feedback (
            id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL,
            content TEXT NOT NULL, contact TEXT NOT NULL DEFAULT '',
            user_id TEXT NOT NULL DEFAULT '', nickname TEXT NOT NULL DEFAULT '',
            client_ip TEXT NOT NULL DEFAULT '', meta_json TEXT NOT NULL DEFAULT '{}',
            email_status TEXT NOT NULL DEFAULT 'pending', created_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_users_rating ON users(rating DESC);
        CREATE INDEX IF NOT EXISTS idx_users_best ON users(best_score DESC);
        CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
        CREATE INDEX IF NOT EXISTS idx_matches_p1 ON matches(p1_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_matches_p2 ON matches(p2_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_feedback_created ON feedback(created_at DESC);
    """)
    return conn


db = init_db(DB_PATH)

# Bounded RAM hot caches (invalidate immediately on writes for coherence)
_token_cache: dict[str, tuple[float, dict]] = {}
_lb_cache: dict = {"exp": 0.0, "byRating": [], "byScore": []}
_static_cache: dict | None = None
feedback_hits: dict[str, list[float]] = {}


def invalidate_user_cache(user_id: str) -> None:
    for tok, (_, u) in list(_token_cache.items()):
        if u.get("id") == user_id:
            _token_cache.pop(tok, None)


def invalidate_lb_cache() -> None:
    _lb_cache["exp"] = 0.0


def user_public(row) -> dict:
    try:
        cs = json.loads(row["cloud_save"] or "{}")
    except Exception:
        cs = {}
    rating = int(row["rating"])
    return {
        "id": row["id"], "username": row["username"] or "", "nickname": row["nickname"],
        "avatar": row["avatar"], "isGuest": bool(row["is_guest"]), "rating": rating,
        "rankName": rank_name(rating), "wins": int(row["wins"]), "losses": int(row["losses"]),
        "ties": int(row["ties"]), "bestScore": int(row["best_score"]),
        "stageCleared": int(row["stage_cleared"]), "cloudSave": cs,
    }


def create_session(user_id: str) -> str:
    tok = secrets.token_urlsafe(32)
    db.execute("INSERT INTO sessions (token, user_id, expires_at) VALUES (?, ?, ?)", (tok, user_id, now_s() + SESSION_TTL_S))
    return tok


def get_user_by_token(token: str):
    if not token or len(token) < 16:
        return None
    mono = time.monotonic()
    hit = _token_cache.get(token)
    if hit and hit[0] > mono:
        return hit[1]
    row = db.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token = ? AND s.expires_at > ?",
        (token, now_s()),
    ).fetchone()
    if not row:
        _token_cache.pop(token, None)
        return None
    d = dict(row)
    if len(_token_cache) >= TOKEN_CACHE_MAX:
        _token_cache.clear()
    _token_cache[token] = (mono + TOKEN_CACHE_TTL_S, d)
    return d


def get_user_matches(user_id: str, limit: int = 10) -> list[dict]:
    rows = db.execute(
        "SELECT room, p1_id, p1_name, p1_score, p2_id, p2_name, p2_score, winner_id, p1_delta, p2_delta, created_at "
        "FROM matches WHERE p1_id = ? OR p2_id = ? ORDER BY created_at DESC LIMIT ?",
        (user_id, user_id, limit),
    ).fetchall()
    out = []
    for r in rows:
        p1 = r["p1_id"] == user_id
        outcome = "tie" if r["winner_id"] is None else ("win" if r["winner_id"] == user_id else "lose")
        out.append({
            "room": r["room"], "outcome": outcome,
            "myScore": int(r["p1_score"] if p1 else r["p2_score"]),
            "rivalName": r["p2_name"] if p1 else r["p1_name"],
            "rivalScore": int(r["p2_score"] if p1 else r["p1_score"]),
            "delta": int(r["p1_delta"] if p1 else r["p2_delta"]),
            "createdAt": int(r["created_at"]),
        })
    return out


def merge_cloud_save(existing: dict, incoming: dict) -> dict:
    """Strictly monotonic cloud-save merge (fixes Formal Invariant I5)."""
    ex = existing if isinstance(existing, dict) else {}
    inc = incoming if isinstance(incoming, dict) else {}
    ex_u = list(dict.fromkeys(ex.get("unlockedSpecimens") or ["moon_glass"]))
    in_u = list(dict.fromkeys(inc.get("unlockedSpecimens") or []))
    unlocked = list(dict.fromkeys(ex_u + in_u))[:30]
    achs = list(dict.fromkeys((ex.get("achievements") or []) + (inc.get("achievements") or [])))[:40]
    ex_p = max(0, min(99, int(ex.get("codexProgress", 0) or 0)))
    in_p = max(0, min(99, int(inc.get("codexProgress", 0) or 0)))
    # Monotonicity on lexicographic pair (len(unlockedSpecimens), codexProgress)
    if len(ex_u) > len(in_u):
        codex_prog = ex_p
    elif len(in_u) > len(ex_u):
        codex_prog = in_p
    else:
        codex_prog = max(ex_p, in_p)
    return {
        "bestScore": max(int(ex.get("bestScore", 0) or 0), int(inc.get("bestScore", 0) or 0)),
        "stageCleared": max(int(ex.get("stageCleared", 0) or 0), int(inc.get("stageCleared", 0) or 0)),
        "unlockedSpecimens": unlocked,
        "achievements": achs,
        "activeSpecimenId": sanitize_avatar(inc.get("activeSpecimenId") or ex.get("activeSpecimenId") or "moon_glass"),
        "codexProgress": codex_prog,
        "tutorialDone": bool(ex.get("tutorialDone") or inc.get("tutorialDone")),
        "eggFound": bool(ex.get("eggFound") or inc.get("eggFound")),
        "wins1v1": max(int(ex.get("wins1v1", 0) or 0), int(inc.get("wins1v1", 0) or 0)),
    }


def _row_to_lb(r) -> dict:
    rt = int(r["rating"])
    return {
        "nickname": r["nickname"], "avatar": r["avatar"], "rating": rt,
        "rankName": rank_name(rt), "wins": int(r["wins"]),
        "losses": int(r["losses"]), "bestScore": int(r["best_score"]),
    }


def get_cached_leaderboard() -> tuple[list, list]:
    mono = time.monotonic()
    if _lb_cache["exp"] > mono:
        return _lb_cache["byRating"], _lb_cache["byScore"]
    by_r = [_row_to_lb(r) for r in db.execute(
        "SELECT nickname, avatar, rating, wins, losses, best_score FROM users ORDER BY rating DESC, wins DESC LIMIT 20"
    ).fetchall()]
    by_s = [_row_to_lb(r) for r in db.execute(
        "SELECT nickname, avatar, rating, wins, losses, best_score FROM users WHERE best_score > 0 ORDER BY best_score DESC LIMIT 20"
    ).fetchall()]
    _lb_cache.update(exp=mono + LB_CACHE_TTL_S, byRating=by_r, byScore=by_s)
    return by_r, by_s


def build_feedback_headers() -> dict:
    return {
        "Authorization": f"Bearer {RESEND_API_KEY}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "NebulaGel-Feedback/1.0",
    }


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
    text_body = f"编号: #{fb_id}\n分类: {category}\n时间: {ts_str}\n玩家: {who}\n联系方式: {contact or '未填写'}\nIP: {client_ip or 'unknown'}\n---\n{content}\n---\n{meta_pretty}\n"
    html_body = (
        f"<div style='font-family:-apple-system,PingFang SC,sans-serif;max-width:560px;margin:0 auto;padding:18px;border:1px solid #e6e8ee;border-radius:14px;color:#1b2030'>"
        f"<h2 style='margin:0 0 10px;font-size:18px'>星云捏捏 · 意见反馈 #{fb_id}</h2>"
        f"<p style='margin:4px 0;font-size:13px;color:#4a5568'><b>分类：</b>{html_lib.escape(category)} | <b>玩家：</b>{html_lib.escape(who)} | <b>联系：</b>{html_lib.escape(contact or '未填写')}</p>"
        f"<div style='margin:14px 0;padding:12px 14px;background:#f5f7fb;border-radius:10px;white-space:pre-wrap;font-size:14px;line-height:1.6'>{html_lib.escape(content)}</div>"
        f"<pre style='margin:10px 0 0;padding:10px;background:#0f1320;color:#c9d6ea;border-radius:8px;font-size:11px;overflow:auto'>{html_lib.escape(meta_pretty)}\nIP: {html_lib.escape(client_ip or 'unknown')}</pre></div>"
    )
    try:
        if SMTP_HOST and SMTP_USER and SMTP_PASS:
            msg = EmailMessage()
            msg["Subject"], msg["From"], msg["To"] = subject, SMTP_FROM, FEEDBACK_TO_EMAIL
            msg.set_content(text_body)
            msg.add_alternative(html_body, subtype="html")
            cls = smtplib.SMTP_SSL if SMTP_PORT == 465 else smtplib.SMTP
            kw = {"timeout": 12, "context": ssl.create_default_context()} if SMTP_PORT == 465 else {"timeout": 12}
            with cls(SMTP_HOST, SMTP_PORT, **kw) as srv:
                if SMTP_PORT != 465:
                    srv.ehlo(); srv.starttls(context=ssl.create_default_context())
                srv.login(SMTP_USER, SMTP_PASS)
                srv.send_message(msg)
        else:
            payload = json.dumps({"from": RESEND_FROM, "to": [FEEDBACK_TO_EMAIL], "subject": subject, "text": text_body, "html": html_body}).encode("utf-8")
            req = urllib.request.Request("https://api.resend.com/emails", data=payload, method="POST", headers=build_feedback_headers())
            with urllib.request.urlopen(req, timeout=12) as resp:
                resp.read()
        db.execute("UPDATE feedback SET email_status = 'sent' WHERE id = ?", (fb_id,))
        print(f"[Feedback] #{fb_id} email sent to {FEEDBACK_TO_EMAIL}", flush=True)
    except Exception as e:
        try:
            db.execute("UPDATE feedback SET email_status = ? WHERE id = ?", (f"failed:{str(e)[:120]}", fb_id))
        except Exception:
            pass
        print(f"[Feedback] #{fb_id} email error: {e}", flush=True)


def get_rss_mb() -> float:
    try:
        with open("/proc/self/statm", "r", encoding="ascii") as f:
            return round((int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE")) / 1048576, 1)
    except Exception:
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0, 1) if resource else 0.0


def load_static_index() -> dict | None:
    global _static_cache
    if _static_cache is not None or not SERVE_STATIC_DIR:
        return _static_cache
    fp = os.path.join(SERVE_STATIC_DIR, "index.html")
    if not os.path.isfile(fp):
        return None
    raw = open(fp, "rb").read()
    _static_cache = {"raw": raw, "gz": gzip.compress(raw, compresslevel=6), "etag": f'"{hashlib.sha1(raw).hexdigest()[:16]}"'}
    return _static_cache


class WsConn:
    __slots__ = ("reader", "writer", "closed", "last_seen", "last_sync_ms", "last_attack_ms", "win_start", "win_count", "player_id", "user_id", "name", "avatar", "rating", "room_code")

    def __init__(self, reader, writer, pid: str, name: str, user_id: str = "", avatar: str = "moon_glass", rating: int = 1000):
        self.reader, self.writer, self.closed = reader, writer, False
        self.last_seen = self.win_start = time.monotonic()
        self.last_sync_ms = self.last_attack_ms = self.win_count = 0
        self.player_id, self.user_id, self.name, self.avatar, self.rating, self.room_code = pid, user_id, name, avatar, rating, ""

    def send_text(self, data, droppable: bool = False) -> bool:
        if self.closed or self.writer.is_closing():
            return False
        if droppable and self.writer.transport and self.writer.transport.get_write_buffer_size() > BACKPRESSURE_HW:
            stats["droppedBackpressure"] += 1
            return False
        raw = data if isinstance(data, str) else json.dumps(data, separators=(",", ":"), ensure_ascii=False)
        try:
            self.writer.write(encode_frame(0x1, raw.encode("utf-8")))
            return True
        except Exception:
            return False

    def close_sync(self, code: int = 1000, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        try:
            self.writer.write(encode_frame(0x8, struct.pack("!H", code) + reason.encode("utf-8")[:120]))
            self.writer.close()
        except Exception:
            pass


class Player:
    __slots__ = ("id", "user_id", "name", "avatar", "rating", "score", "combo", "fever", "wax_layer", "max_combo", "finished", "ready", "conn")

    def __init__(self, conn: WsConn):
        self.id, self.user_id, self.name, self.avatar, self.rating, self.conn = conn.player_id, conn.user_id, conn.name, conn.avatar, conn.rating, conn
        self.score = self.combo = self.max_combo = 0
        self.wax_layer, self.fever, self.finished, self.ready = 1, False, False, False

    def to_dict(self):
        return {
            "id": self.id, "userId": self.user_id, "name": self.name, "avatar": self.avatar,
            "rating": self.rating, "rankName": rank_name(self.rating), "score": int(round(self.score)),
            "combo": self.combo, "fever": self.fever, "waxLayer": self.wax_layer,
            "maxCombo": self.max_combo, "ready": self.ready,
        }


class Room:
    __slots__ = ("code", "phase", "round", "start_at", "end_at", "created_mono", "updated_mono", "is_public", "finish_task", "players")

    def __init__(self, code: str, is_public: bool = False):
        self.code, self.phase, self.is_public = code, "waiting", is_public
        self.round = self.start_at = self.end_at = 0
        self.created_mono = self.updated_mono = time.monotonic()
        self.finish_task: asyncio.Task | None = None
        self.players: dict[str, Player] = {}

    def cancel_timer(self):
        if self.finish_task and not self.finish_task.done():
            self.finish_task.cancel()
        self.finish_task = None

    def broadcast(self, payload, exclude_id: str | None = None, droppable: bool = False):
        raw = payload if isinstance(payload, str) else json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        for pid, p in self.players.items():
            if pid != exclude_id:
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
    room.phase, room.updated_mono = "finished", time.monotonic()
    ps = sorted(room.players.values(), key=lambda p: p.score, reverse=True)
    tie = len(ps) >= 2 and int(round(ps[0].score)) == int(round(ps[1].score))
    winner_id = None if (tie or not ps) else ps[0].id
    winner_uid = None if (tie or not ps) else (ps[0].user_id or None)
    rating_deltas: dict[str, dict] = {}
    ts = now_s()
    if len(ps) == 2 and ps[0].user_id and ps[1].user_id and ps[0].user_id != ps[1].user_id:
        p1, p2 = ps[0], ps[1]
        d1, d2 = calc_elo(p1.rating, p2.rating, 0.5 if tie else 1.0)
        for p, d, w, l, t in ((p1, d1, 0 if tie else 1, 0, 1 if tie else 0), (p2, d2, 0, 0 if tie else 1, 1 if tie else 0)):
            p.rating = max(100, p.rating + d)
            p.conn.rating = p.rating
            rating_deltas[p.id] = {"delta": d, "newRating": p.rating, "rankName": rank_name(p.rating)}
            try:
                db.execute(
                    "UPDATE users SET rating = MAX(100, rating + ?), wins = wins + ?, losses = losses + ?, ties = ties + ?, best_score = MAX(best_score, ?), updated_at = ? WHERE id = ?",
                    (d, w, l, t, int(round(p.score)), ts, p.user_id),
                )
                invalidate_user_cache(p.user_id)
            except Exception as e:
                print(f"[DB] elo update err: {e}", flush=True)
        try:
            db.execute(
                "INSERT INTO matches (room, p1_id, p1_name, p1_score, p2_id, p2_name, p2_score, winner_id, p1_delta, p2_delta, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (room.code, p1.user_id, p1.name, int(round(p1.score)), p2.user_id, p2.name, int(round(p2.score)), winner_uid, d1, d2, ts),
            )
            invalidate_lb_cache()
        except Exception as e:
            print(f"[DB] match persist err: {e}", flush=True)
    else:
        for p in ps:
            if p.user_id:
                try:
                    db.execute("UPDATE users SET best_score = MAX(best_score, ?), updated_at = ? WHERE id = ?", (int(round(p.score)), ts, p.user_id))
                    invalidate_user_cache(p.user_id)
                    invalidate_lb_cache()
                except Exception:
                    pass
    room.broadcast({"type": "result", "room": room.code, "players": [p.to_dict() for p in ps], "winnerId": winner_id, "tie": tie, "ratingDeltas": rating_deltas, "serverNow": now_ms()})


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
    room.phase, room.start_at, room.end_at, room.updated_mono = "countdown", now + COUNTDOWN_MS, now + COUNTDOWN_MS + ROUND_MS, time.monotonic()
    for p in room.players.values():
        p.score = p.combo = p.max_combo = 0
        p.wax_layer, p.fever, p.finished, p.ready = 1, False, False, False
    room.broadcast({"type": "countdown", "room": room.code, "round": room.round, "serverNow": now, "startAt": room.start_at, "endAt": room.end_at, "players": [p.to_dict() for p in room.players.values()]})
    room.finish_task = asyncio.create_task(_finish_after_delay(room, (COUNTDOWN_MS + ROUND_MS + FINISH_GRACE_MS) / 1000.0))


def send_http(writer, status: int, text: str, body: bytes = b"", ctype: str = "application/json; charset=utf-8", extra: str = ""):
    hdr = f"HTTP/1.1 {status} {text}\r\nContent-Type: {ctype}\r\n{extra}{CORS}Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    writer.write(hdr.encode("ascii") + body)


def send_json(writer, status: int, text: str, obj: dict):
    send_http(writer, status, text, json.dumps(obj, separators=(",", ":"), ensure_ascii=False).encode("utf-8"), extra="Cache-Control: no-store\r\n")


async def read_body(reader, headers: dict) -> dict:
    clen = int(headers.get("content-length", "0") or "0")
    if clen <= 0:
        return {}
    if clen > MAX_HTTP_BODY:
        raise ValueError("BODY_TOO_LARGE")
    data = json.loads((await asyncio.wait_for(reader.readexactly(clen), timeout=8.0)).decode("utf-8", errors="ignore"))
    return data if isinstance(data, dict) else {}


def _bearer(headers: dict) -> str:
    a = headers.get("authorization", "")
    return a[7:].strip() if a.lower().startswith("bearer ") else ""


def check_feedback_rate(ip_key: str) -> bool:
    mono = time.monotonic()
    hits = [t for t in feedback_hits.get(ip_key, []) if mono - t < FB_WINDOW_S]
    if len(hits) >= FB_MAX_PER_WIN:
        feedback_hits[ip_key] = hits
        return False
    hits.append(mono)
    feedback_hits[ip_key] = hits
    return True


async def handle_api(method: str, path: str, headers: dict, reader, writer, client_ip: str = ""):
    if method == "OPTIONS":
        writer.write(f"HTTP/1.1 204 No Content\r\n{CORS}Connection: close\r\n\r\n".encode("ascii"))
        return
    api = path[path.find("/api/"):] if "/api/" in path else path
    try:
        body = await read_body(reader, headers) if method == "POST" else {}
    except Exception:
        return send_json(writer, 400, "Bad Request", {"ok": False, "error": "请求体过大或格式错误"})
    token = _bearer(headers)

    if api == "/api/guest" and method == "POST":
        uid, ts = "u_" + secrets.token_hex(6), now_s()
        db.execute("INSERT INTO users (id, username, nickname, avatar, pw_hash, is_guest, rating, created_at, updated_at) VALUES (?, NULL, ?, ?, '', 1, 1000, ?, ?)",
                   (uid, sanitize_name(body.get("nickname", "")), sanitize_avatar(body.get("avatar", "moon_glass")), ts, ts))
        invalidate_lb_cache()
        row = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        return send_json(writer, 200, "OK", {"ok": True, "token": create_session(uid), "user": user_public(row)})

    if api == "/api/register" and method == "POST":
        un, pw = str(body.get("username", "")).strip(), str(body.get("password", ""))
        if not USERNAME_RE.match(un):
            return send_json(writer, 400, "Bad Request", {"ok": False, "error": "账号需为 2-16 位中英文、数字或下划线"})
        if not (4 <= len(pw) <= 64):
            return send_json(writer, 400, "Bad Request", {"ok": False, "error": "密码至少需要 4 位"})
        if db.execute("SELECT 1 FROM users WHERE lower(username) = lower(?)", (un,)).fetchone():
            return send_json(writer, 409, "Conflict", {"ok": False, "error": "该账号已被注册，请换一个或直接登录"})
        uid, ts = "u_" + secrets.token_hex(6), now_s()
        db.execute("INSERT INTO users (id, username, nickname, avatar, pw_hash, is_guest, rating, created_at, updated_at) VALUES (?, ?, ?, ?, ?, 0, 1000, ?, ?)",
                   (uid, un, sanitize_name(body.get("nickname") or un), sanitize_avatar(body.get("avatar", "moon_glass")), hash_password(pw), ts, ts))
        invalidate_lb_cache()
        row = db.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone()
        return send_json(writer, 200, "OK", {"ok": True, "token": create_session(uid), "user": user_public(row)})

    if api == "/api/login" and method == "POST":
        row = db.execute("SELECT * FROM users WHERE lower(username) = lower(?)", (str(body.get("username", "")).strip(),)).fetchone()
        if not row or not verify_password(str(body.get("password", "")), row["pw_hash"]):
            return send_json(writer, 401, "Unauthorized", {"ok": False, "error": "账号或密码不正确"})
        return send_json(writer, 200, "OK", {"ok": True, "token": create_session(row["id"]), "user": user_public(row)})

    if api == "/api/me" and method == "GET":
        row = get_user_by_token(token)
        if not row:
            return send_json(writer, 401, "Unauthorized", {"ok": False, "error": "登录已过期，请重新登录"})
        return send_json(writer, 200, "OK", {"ok": True, "user": user_public(row), "matches": get_user_matches(row["id"], 10)})

    if api == "/api/profile" and method == "POST":
        row = get_user_by_token(token)
        if not row:
            return send_json(writer, 401, "Unauthorized", {"ok": False, "error": "请先登录"})
        nick, av, ts = sanitize_name(body.get("nickname") or row["nickname"]), sanitize_avatar(body.get("avatar") or row["avatar"]), now_s()
        new_u, new_p = str(body.get("username", "")).strip(), str(body.get("password", ""))
        if new_u or new_p:
            if not row["is_guest"]:
                return send_json(writer, 400, "Bad Request", {"ok": False, "error": "正式账号已绑定账号名"})
            if not USERNAME_RE.match(new_u):
                return send_json(writer, 400, "Bad Request", {"ok": False, "error": "账号需为 2-16 位中英文、数字或下划线"})
            if not (4 <= len(new_p) <= 64):
                return send_json(writer, 400, "Bad Request", {"ok": False, "error": "密码至少需要 4 位"})
            if db.execute("SELECT 1 FROM users WHERE lower(username) = lower(?) AND id != ?", (new_u, row["id"])).fetchone():
                return send_json(writer, 409, "Conflict", {"ok": False, "error": "该账号名已被占用"})
            db.execute("UPDATE users SET username=?, pw_hash=?, is_guest=0, nickname=?, avatar=?, updated_at=? WHERE id=?", (new_u, hash_password(new_p), nick, av, ts, row["id"]))
        else:
            db.execute("UPDATE users SET nickname=?, avatar=?, updated_at=? WHERE id=?", (nick, av, ts, row["id"]))
        invalidate_user_cache(row["id"]); invalidate_lb_cache()
        return send_json(writer, 200, "OK", {"ok": True, "user": user_public(db.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone())})

    if api == "/api/sync-save" and method == "POST":
        row = get_user_by_token(token)
        if not row:
            return send_json(writer, 401, "Unauthorized", {"ok": False, "error": "请先登录"})
        try:
            existing = json.loads(row["cloud_save"] or "{}")
        except Exception:
            existing = {}
        merged = merge_cloud_save(existing, body.get("save") or body)
        db.execute("UPDATE users SET cloud_save=?, best_score=MAX(best_score,?), stage_cleared=MAX(stage_cleared,?), updated_at=? WHERE id=?",
                   (json.dumps(merged, ensure_ascii=False), merged["bestScore"], merged["stageCleared"], now_s(), row["id"]))
        invalidate_user_cache(row["id"]); invalidate_lb_cache()
        return send_json(writer, 200, "OK", {"ok": True, "cloudSave": merged, "user": user_public(db.execute("SELECT * FROM users WHERE id=?", (row["id"],)).fetchone())})

    if api == "/api/leaderboard" and method == "GET":
        by_r, by_s = get_cached_leaderboard()
        mono = time.monotonic()
        open_rooms = sorted(
            [
                {"room": r.code, "hostName": h.name, "hostRating": h.rating, "hostRank": rank_name(h.rating), "hostAvatar": h.avatar, "waitSec": max(0, int(mono - r.created_mono))}
                for r in rooms.values() if r.is_public and r.phase == "waiting" and len(r.players) == 1
                for h in (next(iter(r.players.values())),)
            ],
            key=lambda x: x["waitSec"],
        )[:20]
        return send_json(writer, 200, "OK", {"ok": True, "onlineCount": len(live_conns), "activeRooms": len(rooms), "openRooms": open_rooms, "byRating": by_r, "byScore": by_s})

    if api == "/api/feedback" and method == "POST":
        ip_key = (headers.get("x-real-ip") or headers.get("x-forwarded-for", "").split(",")[0].strip() or client_ip or "unknown")[:64]
        if not check_feedback_rate(ip_key):
            return send_json(writer, 429, "Too Many Requests", {"ok": False, "error": "提交太频繁，请稍后再试"})
        cat = str(body.get("category", "体验建议")).strip()
        cat = cat if cat in FEEDBACK_CATEGORIES else "体验建议"
        content = str(body.get("content", "")).strip()
        if not (2 <= len(content) <= 600):
            return send_json(writer, 400, "Bad Request", {"ok": False, "error": "反馈内容需在 2 到 600 字之间"})
        contact = str(body.get("contact", "")).strip()[:80]
        meta = body.get("meta") if isinstance(body.get("meta"), dict) else {}
        urow = get_user_by_token(token) if token else None
        uid = urow["id"] if urow else ""
        nick = urow["nickname"] if urow else (sanitize_name(meta.get("nickname", "")) if meta.get("nickname") else "匿名玩家")
        cur = db.execute(
            "INSERT INTO feedback (category, content, contact, user_id, nickname, client_ip, meta_json, email_status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (cat, content, contact, uid, nick, ip_key, json.dumps(meta, ensure_ascii=False)[:1000], "pending" if is_email_configured() else "unconfigured", now_s()),
        )
        fb_id = int(cur.lastrowid or 0)
        if is_email_configured():
            asyncio.create_task(asyncio.to_thread(send_feedback_email_sync, fb_id, cat, content, contact, nick, uid, meta, ip_key))
        return send_json(writer, 200, "OK", {"ok": True, "id": fb_id, "emailConfigured": is_email_configured(), "message": "反馈已收到，感谢你的建议！"})

    send_json(writer, 404, "Not Found", {"ok": False, "error": "API not found"})


async def read_frame(reader):
    b0, b1 = await reader.readexactly(2)
    fin, op, masked, length = bool(b0 & 0x80), b0 & 0x0F, bool(b1 & 0x80), b1 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    if length > MAX_PAYLOAD:
        raise ValueError("FRAME_TOO_LARGE")
    mask = await reader.readexactly(4) if masked else b""
    raw = await reader.readexactly(length) if length else b""
    return fin, op, (unmask_payload(raw, mask) if (masked and raw) else raw)


async def handle_ws_loop(conn: WsConn, on_text):
    frag_op, frag_buf = 0, bytearray()
    try:
        while not conn.closed:
            fin, op, payload = await asyncio.wait_for(read_frame(conn.reader), timeout=IDLE_TIMEOUT_S)
            mono = time.monotonic()
            conn.last_seen = mono
            if op == 0x8:
                return conn.close_sync(1000)
            if op == 0x9:
                if not conn.closed and not conn.writer.is_closing():
                    conn.writer.write(encode_frame(0xA, payload[:125]))
                continue
            if op == 0xA:
                continue
            if mono - conn.win_start >= 1.0:
                conn.win_start, conn.win_count = mono, 0
            conn.win_count += 1
            if conn.win_count > RATE_MAX_MPS:
                stats["droppedRateLimit"] += 1
                return conn.close_sync(1008, "Rate limit exceeded")
            stats["totalMessages"] += 1
            if op == 0x0:
                frag_buf.extend(payload)
                if len(frag_buf) > MAX_PAYLOAD:
                    return conn.close_sync(1009, "Fragment too large")
                if fin and frag_op == 0x1:
                    on_text(frag_buf.decode("utf-8", errors="ignore")); frag_buf.clear(); frag_op = 0
            elif op == 0x1:
                if fin:
                    on_text(payload.decode("utf-8", errors="ignore"))
                else:
                    frag_op, frag_buf = 0x1, bytearray(payload)
    except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionResetError, BrokenPipeError, OSError):
        pass
    except ValueError:
        conn.close_sync(1009, "Frame too large")
    finally:
        conn.close_sync(1000)


async def handle_client(reader, writer):
    try:
        raw_hdr = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=10.0)
    except Exception:
        return writer.close()
    lines = raw_hdr.decode("latin-1", errors="ignore").split("\r\n")
    parts = lines[0].split(" ") if lines else []
    if len(parts) < 2:
        return writer.close()
    method, target = parts[0], parts[1]
    headers = {k.strip().lower(): v.strip() for l in lines[1:] if ":" in l for k, v in (l.split(":", 1),)}
    parsed = urlsplit(target)
    path, qs = parsed.path, parse_qs(parsed.query)

    if path.startswith("/api/") or "/api/" in path:
        peer = writer.get_extra_info("peername")
        await handle_api(method, path, headers, reader, writer, str(peer[0]) if isinstance(peer, (tuple, list)) and peer else "")
        await writer.drain(); return writer.close()

    if path.endswith("/health"):
        send_json(writer, 200, "OK", {
            "ok": True, "service": "nebula-gel-ecs-ws-v56", "emailConfigured": is_email_configured(),
            "activeSockets": len(live_conns), "rooms": len(rooms),
            "activeMatches": sum(1 for r in rooms.values() if r.phase in ("countdown", "playing")),
            "queue": len(quick_queue), **stats, "rssMB": get_rss_mb(), "uptimeSec": int(time.monotonic() - started_at),
        })
        await writer.drain(); return writer.close()

    # Optional RAM-cached static serving (replaces server-lan.mjs for Docker/LAN)
    if method == "GET" and path in ("/", "/index.html") and SERVE_STATIC_DIR:
        st = load_static_index()
        if st:
            if headers.get("if-none-match") == st["etag"]:
                writer.write(f"HTTP/1.1 304 Not Modified\r\nETag: {st['etag']}\r\nConnection: close\r\n\r\n".encode("ascii"))
            else:
                use_gz = "gzip" in headers.get("accept-encoding", "")
                extra = f"ETag: {st['etag']}\r\nCache-Control: public, max-age=60\r\n" + ("Content-Encoding: gzip\r\n" if use_gz else "")
                send_http(writer, 200, "OK", st["gz"] if use_gz else st["raw"], "text/html; charset=utf-8", extra)
            await writer.drain(); return writer.close()

    if not path.endswith("/ws") or headers.get("upgrade", "").lower() != "websocket":
        send_json(writer, 404 if not path.endswith("/ws") else 426, "Error", {"ok": False})
        await writer.drain(); return writer.close()
    if len(live_conns) >= MAX_CONNECTIONS:
        send_json(writer, 503, "Service Unavailable", {"ok": False, "error": "SERVER_BUSY"})
        await writer.drain(); return writer.close()
    ws_key = headers.get("sec-websocket-key", "")
    if not ws_key:
        return writer.close()
    accept = base64.b64encode(hashlib.sha1((ws_key + WS_GUID).encode("ascii")).digest()).decode("ascii")
    writer.write(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode("ascii"))
    await writer.drain()

    pid = secrets.token_hex(6)
    auth_row = get_user_by_token(qs.get("token", [""])[0])
    if auth_row:
        conn = WsConn(reader, writer, pid, auth_row["nickname"], auth_row["id"], auth_row["avatar"], int(auth_row["rating"]))
    else:
        conn = WsConn(reader, writer, pid, sanitize_name(qs.get("name", [""])[0]), "", sanitize_avatar(qs.get("avatar", ["moon_glass"])[0]), 1000)
    live_conns.add(conn)

    if qs.get("mode", [""])[0] == "quick":
        try:
            quick_queue[:] = [q for q in quick_queue if not q.closed]
            if quick_queue:
                peer = quick_queue.pop(0)
                code = gen_room_code()
                while code in rooms:
                    code = gen_room_code()
                msg = json.dumps({"type": "matched", "room": code, "serverNow": now_ms()}, separators=(",", ":"))
                peer.send_text(msg); conn.send_text(msg)
            else:
                quick_queue.append(conn)
            await writer.drain()
            await handle_ws_loop(conn, lambda raw: conn.send_text("pong") if raw == "ping" else None)
        finally:
            live_conns.discard(conn)
            if conn in quick_queue:
                quick_queue.remove(conn)
        return

    code = sanitize_room(qs.get("room", [""])[0]) or gen_room_code()
    room = rooms.get(code)
    if room is None:
        if len(rooms) >= MAX_ROOMS:
            conn.send_text({"type": "error", "code": "SERVER_BUSY", "message": "当前房间已满，请稍后再试"})
            await writer.drain(); conn.close_sync(1013, "Server busy"); live_conns.discard(conn); return
        room = Room(code, is_public=qs.get("public", ["1"])[0] != "0")
        rooms[code] = room
    if len(room.players) >= 2:
        conn.send_text({"type": "error", "code": "ROOM_FULL", "message": "房间已满（最多 2 人），请另建房间"})
        await writer.drain(); conn.close_sync(1000, "Room full"); live_conns.discard(conn); return

    conn.room_code = code
    player = Player(conn)
    room.players[pid] = player
    room.updated_mono = time.monotonic()
    conn.send_text({"type": "room_state", "room": code, "selfId": pid, "phase": room.phase, "isPublic": room.is_public,
                    "players": [p.to_dict() for p in room.players.values()], "serverNow": now_ms(), "startAt": room.start_at or None, "endAt": room.end_at or None})
    if len(room.players) == 2 and room.phase in ("waiting", "finished"):
        start_countdown(room)
    await writer.drain()

    def on_message(raw: str):
        if raw == "ping":
            return conn.send_text("pong")
        try:
            msg = json.loads(raw)
        except Exception:
            return
        if not isinstance(msg, dict):
            return
        mtype, cur_ms = msg.get("type"), now_ms()
        room.updated_mono = time.monotonic()
        if mtype == "sync" and cur_ms - conn.last_sync_ms >= SYNC_MIN_MS:
            conn.last_sync_ms = cur_ms
            player.score = max(0.0, min(9999999.0, float(msg.get("score", 0) or 0)))
            player.combo = max(0, int(msg.get("combo", 0) or 0))
            player.fever = bool(msg.get("fever", False))
            player.wax_layer = max(1, int(msg.get("waxLayer", 1) or 1))
            room.broadcast({"type": "rival", "id": pid, "name": player.name, "score": player.score, "combo": player.combo, "fever": player.fever, "waxLayer": player.wax_layer, "serverNow": cur_ms}, exclude_id=pid, droppable=True)
        elif mtype == "attack" and cur_ms - conn.last_attack_ms >= ATTACK_MIN_MS:
            conn.last_attack_ms = cur_ms
            kind = "freeze" if msg.get("kind") == "freeze" else "shock"
            dur = max(0.8, min(5.0, float(msg.get("duration", 2.0) or 2.0)))
            room.broadcast({"type": "under_attack", "kind": kind, "duration": dur, "fromName": player.name, "serverNow": cur_ms}, exclude_id=pid)
        elif mtype == "finish":
            player.score = max(player.score, min(9999999, int(round(float(msg.get("score", 0) or 0)))))
            player.max_combo = max(player.max_combo, int(msg.get("maxCombo", 0) or 0))
            player.wax_layer = max(player.wax_layer, int(msg.get("waxLayer", 1) or 1))
            player.finished = True
            if len(room.players) < 2 or all(p.finished for p in room.players.values()):
                finalize_room(room)
        elif mtype == "rematch":
            player.ready = True
            rids = [p.id for p in room.players.values() if p.ready]
            room.broadcast({"type": "rematch_status", "readyIds": rids, "serverNow": cur_ms})
            if len(room.players) == 2 and len(rids) == 2:
                start_countdown(room)

    try:
        await handle_ws_loop(conn, on_message)
    finally:
        live_conns.discard(conn)
        if pid in room.players:
            del room.players[pid]
            room.updated_mono = time.monotonic()
            room.broadcast({"type": "rival_left", "name": player.name, "serverNow": now_ms()})
            if not room.players:
                room.cancel_timer(); rooms.pop(code, None)
            elif room.phase in ("countdown", "playing"):
                finalize_room(room)
            else:
                room.phase = "waiting"


async def reaper_loop():
    while True:
        await asyncio.sleep(REAPER_S)
        mono = time.monotonic()
        for c in list(live_conns):
            if mono - c.last_seen > IDLE_TIMEOUT_S:
                c.close_sync(1001, "Idle timeout")
        for code, r in list(rooms.items()):
            if not r.players or (r.phase == "waiting" and mono - r.updated_mono > WAITING_TTL_S):
                r.cancel_timer(); rooms.pop(code, None)


async def main():
    asyncio.create_task(reaper_loop())
    server = await asyncio.start_server(handle_client, HOST, PORT, backlog=1024, reuse_address=True)
    print(f"[NebulaGel ECS WS v5.6] Listening on {HOST}:{PORT} db={DB_PATH}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
