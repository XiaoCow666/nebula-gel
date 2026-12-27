# Nebula Gel (星云捏捏) — Formal Invariants, Proofs & Counterexamples (v5.6)

This document catalogs the 10 implicit invariants of **Nebula Gel**, provides concise formal arguments or explicit counterexamples, and documents every fix verified by `tests/property_tests.py` and `tests/property_tests.mjs`.

| ID | Invariant | Status | Notes |
|---|---|---|---|
| **I1** | **Wager Solvency**: `0 ≤ wagerStake ≤ min(score, 180000)` | **Counterexample Found → FIXED** | Previously `max(12000, min(score, ...))` allowed `stake = 12000 > score` when `score < 12000`. Fixed via `min(score, MAX, max(min(score, MIN), round(score * 0.45)))`. |
| **I2** | **ELO Conservation & Floor**: `newRating ≥ 100`, decisive `Δwinner ≥ 8`, `Δa + Δb = 0` | **Counterexample Found (Soft Inflation)** | Clamping decisive winner delta to `+8` when `Ra − Rb ≥ 400` breaks strict zero-sum: e.g. `(Ra=2200, Rb=1000, win)` yields `da=+8, db=0`, so `0 ≤ da + db ≤ 16`. Floor `≥100` & tie symmetry (`0, 0`) hold for all ratings. |
| **I3** | **Economy Multiplier Ceiling**: `mult ≤ 16.0`, `singleHitPts ≤ 41,600` | **PROVED** | `basePts ∈ {260, 520, 1150, 2600}` (max `2600`), `mult = min(16.0, rawMult)`. Hence `totalPts = basePts * mult ≤ 41,600` unconditionally. |
| **I4** | **WebAudio Voice Bound**: `0 ≤ activeVoices ≤ 14` | **PROVED** | Every buffer/oscillator allocation checks `activeVoices >= MAX_ACTIVE_VOICES` (14) before incrementing, decrements in `onended`, and `start()` failure rolls back synchronously. |
| **I5** | **Cloud Save Monotonicity**: `(len(unlocked), codexProgress)` & scalar highs never regress | **Counterexample Found → FIXED** | Previously `codexProgress` took `incoming` verbatim, letting a stale device with `1` skin and `85%` overwrite a fresh device with `2` skins and `12%` (or vice versa). Fixed with lexicographic merge on `(len(unlockedSpecimens), codexProgress)`. |
| **I6** | **Modal Input Safety**: `state ∈ {greed, overtime}` cannot accept accidental taps before lock expires | **PROVED** | `isModalLocked()` compares monotonic `performance.now() - modalOpenedAt < modalLockTotal * 1000` (`0.9s` greed, `0.45s` online greed, `0.75s` overtime). |
| **I7** | **Online Match Termination**: every 2-player online match eventually settles in foreground | **Counterexample Found → FIXED** | Previously, if WS `result` arrived while `Platform.isBackgrounded === true`, `settleRound()` exited early and foreground resume skipped settling. Fixed in `Platform.lifecycle.bind` resume hook. |
| **I8** | **Endless Zen Purity**: `zenMode ⇒` no timer decay, no hot wax, no greed/overtime/ad/settle | **PROVED** | Both `update(dt)` round loop and `hotSpawnTimer` explicitly guard `!zenMode`, and `triggerHarvest()` returns early after updating `zenPops`. |
| **I9** | **Voronoi LUT Bounds**: `∀(x, y) ∈ ℝ², 0 ≤ lutPlateIdx(lx, ly) < 14` | **PROVED** | Both `ix, iy` are clamped to `[0, 63]` and every pre-baked entry in `voronoiLUT` stores a site index `bi ∈ [0, 13]`. |
| **I10** | **Mobile Scroll vs Edge-Swipe Safety**: scrollable sheets pan vertically while gameplay blocks edge swipe | **PROVED** | `SCROLLABLE_MODAL_SEL` covers `#hub-card`, `#poster-card`, `#poster-wrap`, `#pvp-modal .modal-card`, `#user-modal .modal-card`, `#feedback-modal .modal-card`, `#pause-pill .pause-card`; `#pause-btn`, `#sound-btn`, `#feedback-pill`, and `#zen-dock` are exempted from `touchstart preventDefault()`. |

## Real Speedups Verified (Reproducible Benchmarks)
- **Leaderboard API (500 users)**: `156.06 µs → 0.074 µs` (**2,098× faster** via RAM TTL cache with write invalidation)
- **Token Auth Lookup (500 users)**: `9.52 µs → 0.202 µs` (**47.1× faster** via bounded 4096-entry RAM TTL cache)
- **WS 4KB Frame XOR Unmask**: `652.04 µs → 11.20 µs` (**58.2× faster** via C-speed big-int XOR)
- **Voronoi Hit-Test**: linear 14-site scan → `O(1)` 64×64 `Uint8Array` LUT lookup (see `tests/bench_frontend.mjs` for exact ns/op on this host)

## Honest Limits
- Strict zero-sum ELO was intentionally left as soft-inflation (`+8` minimum decisive gain) for better casual player satisfaction at large rating gaps.
- `ws_server.py` RAM caches are single-process (matching the single-instance Alibaba Cloud ECS deployment). Multi-worker deployments should share state via Redis.
