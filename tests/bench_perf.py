#!/usr/bin/env python3
"""Reproducible BEFORE vs AFTER hot-path benchmark for Nebula Gel backend."""
import json, os, secrets, sqlite3, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ecs-deploy"))
_tmp = tempfile.TemporaryDirectory()
os.environ["DB_PATH"] = os.path.join(_tmp.name, "bench.db")
import ws_server  # noqa: E402

# 1. WS 4KB frame unmask
raw, mask = os.urandom(4096), os.urandom(4)
t0 = time.perf_counter()
for _ in range(500):
    out = bytearray(len(raw))
    for i in range(len(raw)):
        out[i] = raw[i] ^ mask[i & 3]
    _ = bytes(out)
u_before = (time.perf_counter() - t0) / 500 * 1e6

t0 = time.perf_counter()
for _ in range(20000):
    _ = ws_server.unmask_payload(raw, mask)
u_after = (time.perf_counter() - t0) / 20000 * 1e6

# Seed 500 users
now = ws_server.now_s()
ws_server.db.execute("BEGIN")
toks = []
for i in range(500):
    uid = f"u_{i:04d}"
    ws_server.db.execute(
        "INSERT INTO users (id, username, nickname, avatar, pw_hash, is_guest, rating, wins, losses, ties, best_score, stage_cleared, cloud_save, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (uid, f"user{i}", f"玩家{i}", "moon_glass", "", 0, 800 + (i * 17) % 1200, i % 40, i % 30, i % 5, (i * 13731) % 650000, i % 7, "{}", now, now),
    )
    tok = secrets.token_urlsafe(32)
    toks.append(tok)
    ws_server.db.execute("INSERT INTO sessions VALUES (?,?,?)", (tok, uid, now + 86400))
ws_server.db.execute("COMMIT")
sample = toks[250]

# 2. Token auth lookup
t0 = time.perf_counter()
for _ in range(2000):
    _ = ws_server.db.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.expires_at>?", (sample, now)).fetchone()
tok_before = (time.perf_counter() - t0) / 2000 * 1e6

ws_server.get_user_by_token(sample)
t0 = time.perf_counter()
for _ in range(200000):
    _ = ws_server.get_user_by_token(sample)
tok_after = (time.perf_counter() - t0) / 200000 * 1e6

# 3. Leaderboard query + serialization
t0 = time.perf_counter()
for _ in range(500):
    br = [ws_server._row_to_lb(r) for r in ws_server.db.execute("SELECT nickname, avatar, rating, wins, losses, best_score FROM users ORDER BY rating DESC, wins DESC LIMIT 20").fetchall()]
    bs = [ws_server._row_to_lb(r) for r in ws_server.db.execute("SELECT nickname, avatar, rating, wins, losses, best_score FROM users WHERE best_score > 0 ORDER BY best_score DESC LIMIT 20").fetchall()]
    _ = json.dumps({"byRating": br, "byScore": bs}, separators=(",", ":"))
lb_before = (time.perf_counter() - t0) / 500 * 1e6

ws_server.get_cached_leaderboard()
t0 = time.perf_counter()
for _ in range(200000):
    _ = ws_server.get_cached_leaderboard()
lb_after = (time.perf_counter() - t0) / 200000 * 1e6

print(f"WS unmask 4KB  : {u_before:8.2f} us -> {u_after:6.2f} us  ({u_before/u_after:7.1f}x faster)")
print(f"Token lookup   : {tok_before:8.2f} us -> {tok_after:6.3f} us  ({tok_before/tok_after:7.1f}x faster)")
print(f"Leaderboard    : {lb_before:8.2f} us -> {lb_after:6.3f} us  ({lb_before/lb_after:7.1f}x faster)")
ws_server.db.close()
_tmp.cleanup()
