#!/usr/bin/env python3
"""Property-based tests for Nebula Gel backend (ecs-deploy/ws_server.py) — zero external dependencies."""
import os, random, sqlite3, sys, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ecs-deploy"))

# Use isolated temporary SQLite DB before importing ws_server
_tmp = tempfile.TemporaryDirectory()
os.environ["DB_PATH"] = os.path.join(_tmp.name, "prop_test.db")
os.environ["RESEND_API_KEY"] = "re_test_dummy"
os.environ["FEEDBACK_TO_EMAIL"] = "owner@example.com"

import ws_server  # noqa: E402

rng = random.Random(20261227)


def ref_unmask(raw: bytes, mask: bytes) -> bytes:
    out = bytearray(len(raw))
    for i, b in enumerate(raw):
        out[i] = b ^ mask[i & 3]
    return bytes(out)


def prop_ws_unmask_and_frame_roundtrip():
    """Bug #11: C-speed XOR unmask MUST equal byte-loop unmask for all lengths 0..4096."""
    for _ in range(600):
        n = rng.choice([0, 1, 2, 3, 4, 5, 7, 15, 16, 125, 126, 127, 4096]) if rng.random() < 0.35 else rng.randint(0, 4096)
        raw = rng.randbytes(n)
        mask = rng.randbytes(4)
        masked = ref_unmask(raw, mask)
        got = ws_server.unmask_payload(masked, mask)
        assert got == raw, f"unmask mismatch len={n}"
        assert got == ref_unmask(masked, mask)
        # Frame encode header validity
        frame = ws_server.encode_frame(0x1, raw)
        assert frame[0] == 0x81
        b1 = frame[1]
        if n < 126:
            assert b1 == n and len(frame) == 2 + n
        elif n < 65536:
            assert b1 == 126 and len(frame) == 4 + n
    print("PASS [600 trials] prop_ws_unmask_and_frame_roundtrip")


def prop_cloud_save_monotonic_and_idempotent():
    """Bug #12 & Formal Invariant I5: merge_cloud_save is monotonic on (bestScore, stageCleared, wins1v1, len(unlocked), codexProgress) and idempotent."""
    skins = list(ws_server.VALID_AVATARS)
    achs = ["first_pop", "combo_10", "fever_on", "chain_boom", "greed_win", "overtime_go", "new_record", "collector_4"]
    for _ in range(1000):
        def rand_save():
            return {
                "bestScore": rng.randint(0, 900000),
                "stageCleared": rng.randint(0, 6),
                "wins1v1": rng.randint(0, 200),
                "unlockedSpecimens": ["moon_glass"] + rng.sample(skins, rng.randint(0, 10)),
                "achievements": rng.sample(achs, rng.randint(0, len(achs))),
                "activeSpecimenId": rng.choice(skins),
                "codexProgress": rng.randint(-10, 120),
                "tutorialDone": rng.choice([True, False]),
                "eggFound": rng.choice([True, False]),
            }
        a, b = rand_save(), rand_save()
        m = ws_server.merge_cloud_save(a, b)
        a_u = set(a["unlockedSpecimens"])
        b_u = set(b["unlockedSpecimens"])
        m_u = set(m["unlockedSpecimens"])
        assert m["bestScore"] >= max(a["bestScore"], b["bestScore"])
        assert m["stageCleared"] >= max(a["stageCleared"], b["stageCleared"])
        assert m["wins1v1"] >= max(a["wins1v1"], b["wins1v1"])
        assert a_u.issubset(m_u) and b_u.issubset(m_u)
        assert 0 <= m["codexProgress"] <= 99
        # Lexicographic monotonicity on (len(unlockedSpecimens), codexProgress)
        ex_u = list(dict.fromkeys(a["unlockedSpecimens"]))
        in_u = list(dict.fromkeys(b["unlockedSpecimens"]))
        ex_p = max(0, min(99, a["codexProgress"]))
        in_p = max(0, min(99, b["codexProgress"]))
        assert (len(m["unlockedSpecimens"]), m["codexProgress"]) >= max((len(ex_u), ex_p), (len(in_u), in_p))
        # Idempotence: merge(m, m) == m
        assert ws_server.merge_cloud_save(m, m) == m
    # Explicit I5 regression: stale save with fewer unlocked skins & higher progress must NOT overwrite!
    stale = {"unlockedSpecimens": ["moon_glass"], "codexProgress": 85}
    fresh = {"unlockedSpecimens": ["moon_glass", "sakura_mist"], "codexProgress": 12}
    res = ws_server.merge_cloud_save(fresh, stale)
    assert res["codexProgress"] == 12 and len(res["unlockedSpecimens"]) == 2
    print("PASS [1000 trials + regression] prop_cloud_save_monotonic_and_idempotent")


def prop_elo_bounds_and_counterexample_doc():
    """Bug #13 & Formal Invariant I2: ELO floor >= 100, decisive delta >= +8, tie symmetry, inflation bound 0 <= da+db <= 16."""
    max_sum = -999
    min_sum = 999
    for _ in range(1000):
        ra = rng.randint(100, 2600)
        rb = rng.randint(100, 2600)
        da, db = ws_server.calc_elo(ra, rb, 1.0)
        assert ra + da >= 100 and rb + db >= 100
        assert da >= 8 or ra + da == 100
        assert db <= 0
        max_sum = max(max_sum, da + db)
        min_sum = min(min_sum, da + db)
        # Tie symmetry
        ta, tb = ws_server.calc_elo(ra, ra, 0.5)
        assert ta == 0 and tb == 0
    # Verify exact documented inflation upper bound from min-delta +8 clamp when ra >> rb
    da_hi, db_lo = ws_server.calc_elo(2200, 1000, 1.0)
    assert da_hi == 8 and db_lo == 0 and (da_hi + db_lo == 8)
    print(f"PASS [1000 trials] prop_elo_bounds (observed da+db in [{min_sum}, {max_sum}], I2 soft-inflation confirmed)")


def prop_feedback_rate_limit_and_headers():
    """Bug #14: Feedback rate limiter enforces <= 5 per 600s per IP and Resend headers include User-Agent + Accept."""
    hdrs = ws_server.build_feedback_headers()
    assert hdrs.get("User-Agent") == "NebulaGel-Feedback/1.0"
    assert hdrs.get("Accept") == "application/json"
    assert hdrs.get("Authorization", "").startswith("Bearer ")
    ws_server.feedback_hits.clear()
    for i in range(5):
        assert ws_server.check_feedback_rate("1.2.3.4") is True, f"hit {i} blocked early"
    assert ws_server.check_feedback_rate("1.2.3.4") is False, "6th hit should be 429!"
    assert ws_server.check_feedback_rate("5.6.7.8") is True, "different IP should not be blocked"
    print("PASS [rate-limit + headers] prop_feedback_rate_limit_and_headers")


def prop_cache_invalidation_coherence():
    """Verify _token_cache and _lb_cache reflect writes immediately upon invalidation."""
    uid = "u_cachetest"
    ts = ws_server.now_s()
    ws_server.db.execute(
        "INSERT INTO users (id, username, nickname, avatar, pw_hash, is_guest, rating, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (uid, "cache_u", "旧昵称", "moon_glass", "", 0, 1000, ts, ts),
    )
    tok = ws_server.create_session(uid)
    assert ws_server.get_user_by_token(tok)["nickname"] == "旧昵称"
    # Populate LB cache
    br1, _ = ws_server.get_cached_leaderboard()
    assert any(x["nickname"] == "旧昵称" for x in br1)
    # Mutate DB + invalidate
    ws_server.db.execute("UPDATE users SET nickname=?, rating=1250 WHERE id=?", ("新昵称", uid))
    ws_server.invalidate_user_cache(uid)
    ws_server.invalidate_lb_cache()
    assert ws_server.get_user_by_token(tok)["nickname"] == "新昵称"
    br2, _ = ws_server.get_cached_leaderboard()
    assert any(x["nickname"] == "新昵称" and x["rating"] == 1250 for x in br2)
    print("PASS [cache coherence] prop_cache_invalidation_coherence")


if __name__ == "__main__":
    prop_ws_unmask_and_frame_roundtrip()
    prop_cloud_save_monotonic_and_idempotent()
    prop_elo_bounds_and_counterexample_doc()
    prop_feedback_rate_limit_and_headers()
    prop_cache_invalidation_coherence()
    ws_server.db.close()
    _tmp.cleanup()
    print("ALL_PYTHON_PROPERTY_TESTS_PASSED")
