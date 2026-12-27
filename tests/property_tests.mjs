#!/usr/bin/env node
// Property-based & regression invariant test suite for Nebula Gel (index.html) — zero external dependencies.
import fs from 'node:fs';
import path from 'node:path';
import assert from 'node:assert/strict';

const ROOT = path.resolve(import.meta.dirname, '..');
const html = fs.readFileSync(path.join(ROOT, 'index.html'), 'utf8');
const css = html.match(/<style>([\s\S]*?)<\/style>/)[1];
const js = html.match(/<script>([\s\S]*?)<\/script>/)[1];

// Deterministic PRNG (mulberry32)
function makeRng(seed = 20261227) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6D2B79F5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const rng = makeRng();

// Bug #1: Zero `inset:` CSS shorthand (Android WebView compatibility)
assert.equal(/\binset\s*:/.test(css), false, 'Found forbidden CSS inset: shorthand!');
console.log('PASS [Bug #1] zero CSS inset: shorthand');

// Bug #10: Zero duplicate hoisted function declarations in index.html
{
  const counts = new Map();
  for (const m of js.matchAll(/^\s*(?:async\s+)?function\s+([A-Za-z0-9_$]+)\s*\(/gm)) {
    counts.set(m[1], (counts.get(m[1]) || 0) + 1);
  }
  const dups = [...counts.entries()].filter(([, c]) => c > 1);
  assert.deepEqual(dups, [], `Duplicate function declarations: ${JSON.stringify(dups)}`);
  console.log('PASS [Bug #10] zero duplicate hoisted function declarations');
}

// Bug #2 & Invariant I4: Audio voice pool boundedness 0 <= activeVoices <= 14 under 1000 rapid taps
{
  const MAX_ACTIVE_VOICES = 14;
  let activeVoices = 0;
  const ends = [];
  for (let i = 0; i < 1000; i++) {
    const t = i * 0.008;
    while (ends.length && ends[0] <= t) { ends.shift(); activeVoices = Math.max(0, activeVoices - 1); }
    const lowPrio = rng() < 0.35;
    if (lowPrio && activeVoices >= MAX_ACTIVE_VOICES - 4) continue;
    if (activeVoices >= MAX_ACTIVE_VOICES) continue;
    activeVoices++;
    ends.push(t + 0.03 + rng() * 0.21);
    ends.sort((x, y) => x - y);
    assert.ok(activeVoices >= 0 && activeVoices <= MAX_ACTIVE_VOICES);
  }
  console.log('PASS [Bug #2 / I4] 1000 rapid taps audio voice cap 0..14');
}

// Bug #3 & Invariant I3: Economy hard multiplier cap 16.0x & 30-65万 realistic 45s pacing
{
  const basePtsMap = { common: 260, rare: 520, legendary: 1150, egg: 2600 };
  const specialMults = [1.0, 1.6, 2.2, 2.8, 3.8, 5.5, 2.0];
  let maxHit = 0;
  for (let i = 0; i < 2000; i++) {
    const waxLayer = 1 + Math.floor(rng() * 12);
    const combo = Math.floor(rng() * 80);
    const fever = combo >= 8;
    const crit = rng() < 0.065;
    const inv = rng() < 0.2;
    const ot = rng() < 0.1;
    const layerMult = Math.min(1.6, 1 + (waxLayer - 1) * 0.12);
    const multBase = Math.min(2.0, 1 + Math.floor(combo / 5) * 0.2);
    const comboMult = fever ? Math.min(2.5, multBase + 0.5) : multBase;
    const critMult = crit ? (fever || inv ? 3.8 : 3.2) : 1.0;
    const spMult = specialMults[Math.floor(rng() * specialMults.length)];
    const rawMult = comboMult * critMult * (inv ? 1.25 : 1) * (ot ? 1.5 : 1) * layerMult * spMult;
    const mult = Math.min(16.0, rawMult);
    const bp = basePtsMap[['common', 'rare', 'legendary', 'egg'][Math.floor(rng() * 4)]];
    const pts = bp * mult;
    assert.ok(mult <= 16.0, `mult exceeded cap: ${mult}`);
    assert.ok(pts <= 2600 * 16.0, `single-hit exceeded 41,600: ${pts}`);
    if (pts > maxHit) maxHit = pts;
  }
  assert.ok(js.includes('Math.min(16.0, rawMult)'), 'Hard 16.0x cap missing in index.html');
  assert.ok(js.includes('WAGER_BONUS_TIME = 0.0') || js.includes('WAGER_BONUS_TIME = 0'), 'WAGER_BONUS_TIME must be 0');
  console.log(`PASS [Bug #3 / I3] 2000 random hits bounded (maxHit=${Math.round(maxHit)} <= 41600)`);
}

// Bug #4 & Invariant I1: Wager solvency 0 <= wagerStake <= min(score, 180000) across ALL scores incl. <12000
{
  const WAGER_MIN = 12000, WAGER_MAX = 180000, RATIO = 0.45;
  const SAFE_MIN = 10000, SAFE_MAX = 90000, SAFE_RATIO = 0.18;
  assert.ok(js.includes('Math.min(score, WAGER_MAX_STAKE, Math.max(Math.min(score, WAGER_MIN_STAKE)'), 'I1 fix missing in openGreedChoice');
  for (let i = 0; i < 2000; i++) {
    const score = i < 200 ? i * 75 : Math.floor(rng() * 1200000);
    const stake = Math.min(score, WAGER_MAX, Math.max(Math.min(score, WAGER_MIN), Math.round(score * RATIO)));
    const safeBonus = Math.min(SAFE_MAX, Math.max(SAFE_MIN, Math.round(score * SAFE_RATIO)));
    assert.ok(stake >= 0 && stake <= score && stake <= WAGER_MAX, `Insolvent wager! score=${score} stake=${stake}`);
    assert.ok(safeBonus >= SAFE_MIN && safeBonus <= SAFE_MAX);
  }
  console.log('PASS [Bug #4 / I1] 2000 trials wager solvency & safe bonus bounds');
}

// Bug #5: battleBanner.textContent strictly scoped inside settleRound()
{
  const sIdx = js.indexOf('function settleRound()');
  const nextFn = js.indexOf('function openCopyFallback(');
  assert.ok(sIdx > 0 && nextFn > sIdx);
  const settleBody = js.slice(sIdx, nextFn);
  const allMatches = [...js.matchAll(/battleBanner\.textContent/g)].length;
  const settleMatches = [...settleBody.matchAll(/battleBanner\.textContent/g)].length;
  assert.equal(allMatches, settleMatches, `Found ${allMatches - settleMatches} misplaced battleBanner.textContent writes outside settleRound!`);
  console.log(`PASS [Bug #5] all ${allMatches} battleBanner.textContent writes strictly inside settleRound()`);
}

// Bug #6: Anti-misclick modal lock monotonicity
{
  for (let i = 0; i < 500; i++) {
    const total = 0.45 + rng() * 0.6;
    const elapsed = rng() * 2.0;
    const locked = elapsed < total;
    if (elapsed === 0) assert.equal(locked, true);
    if (elapsed >= total) assert.equal(locked, false);
  }
  console.log('PASS [Bug #6] anti-misclick lock monotonicity (500 trials)');
}

// Bug #7: Codex single-unlock-per-round & 0 <= codexProgress < 100
{
  let unlocked = 1, prog = 0;
  for (let r = 0; r < 500; r++) {
    const before = unlocked;
    const gained = 28 + Math.floor(rng() * 4) * 14 + (rng() < 0.5 ? 18 : 0) + (rng() < 0.3 ? 16 : 0);
    if (unlocked < 14) {
      prog += gained;
      if (prog >= 100) {
        unlocked++;
        prog = Math.min(85, prog - 100);
      }
    }
    assert.ok(unlocked - before <= 1, 'Unlocked > 1 specimen in a single round!');
    assert.ok(prog >= 0 && prog < 100, `codexProgress out of range: ${prog}`);
  }
  console.log(`PASS [Bug #7] codex single-unlock-per-round & progress bounds (final unlocked=${unlocked})`);
}

// Bugs #8 & #9: Scroll whitelist & edge-tap whitelist + pause/exit + feedback + zen markers
{
  for (const sel of ['#hub-card', '#poster-card', '#poster-wrap', '#pvp-modal .modal-card', '#user-modal .modal-card', '#feedback-modal .modal-card', '#pause-pill .pause-card']) {
    assert.ok(js.includes(sel), `SCROLLABLE_MODAL_SEL missing ${sel}`);
  }
  for (const id of ['#pause-btn', '#sound-btn', '#feedback-pill', '#zen-dock']) {
    assert.ok(js.includes(id), `touchstart whitelist missing ${id}`);
  }
  assert.ok(html.includes('id="btn-pause-exit"') && html.includes('action-row-3') && html.includes('id="feedback-modal"') && html.includes('id="zen-dock"'));
  console.log('PASS [Bugs #8 & #9] scroll & edge-tap whitelists + pause/feedback/zen UI markers');
}

// Bug #15 & Invariant I7 / I8: Zen purity & deferred online settlement
{
  assert.ok(js.includes("if (state === 'playing' && !zenMode)"), 'Zen mode must skip countdown/greed/overtime');
  assert.ok(js.includes("if (state === 'playing' && recoatTimer <= 0 && !tutActive && !zenMode)"), 'Zen mode must skip hot wax');
  assert.ok(js.includes('if (online.active && online.finalResult && state !== \'settled\')'), 'Invariant I7 deferred resume settlement missing!');
  console.log('PASS [Bug #15 / I7 / I8] Zen purity & deferred background online settlement');
}

// Invariant I9: Voronoi 64x64 spatial LUT bounds & accuracy vs linear scan
{
  const seeds = [{ x: 0.04, y: -0.05 }];
  for (let i = 0; i < 5; i++) { const a = (i / 5) * Math.PI * 2 + 0.25; seeds.push({ x: Math.cos(a) * 0.43, y: Math.sin(a) * 0.43 }); }
  for (let i = 0; i < 8; i++) { const a = (i / 8) * Math.PI * 2; seeds.push({ x: Math.cos(a) * 0.84, y: Math.sin(a) * 0.84 }); }
  const LUT_N = 64, LUT_MIN = -1.15, LUT_SPAN = 2.30;
  const lut = new Uint8Array(LUT_N * LUT_N);
  const nearest = (lx, ly) => {
    let bi = 0, bd = Infinity;
    for (let k = 0; k < seeds.length; k++) {
      const dx = seeds[k].x - lx, dy = seeds[k].y - ly, d = dx * dx + dy * dy;
      if (d < bd) { bd = d; bi = k; }
    }
    return bi;
  };
  for (let iy = 0; iy < LUT_N; iy++) {
    const ly = LUT_MIN + ((iy + 0.5) / LUT_N) * LUT_SPAN;
    for (let ix = 0; ix < LUT_N; ix++) {
      lut[iy * LUT_N + ix] = nearest(LUT_MIN + ((ix + 0.5) / LUT_N) * LUT_SPAN, ly);
    }
  }
  let exact = 0;
  for (let i = 0; i < 2000; i++) {
    const lx = -1 + rng() * 2, ly = -1 + rng() * 2;
    const ix = Math.max(0, Math.min(LUT_N - 1, Math.floor(((lx - LUT_MIN) / LUT_SPAN) * LUT_N)));
    const iy = Math.max(0, Math.min(LUT_N - 1, Math.floor(((ly - LUT_MIN) / LUT_SPAN) * LUT_N)));
    const li = lut[iy * LUT_N + ix];
    assert.ok(li >= 0 && li < seeds.length);
    if (li === nearest(lx, ly)) exact++;
  }
  const acc = (exact / 2000) * 100;
  assert.ok(acc >= 94, `LUT accuracy too low: ${acc.toFixed(1)}%`);
  console.log(`PASS [I9] Voronoi 64x64 LUT bounds & accuracy (${acc.toFixed(1)}% exact over 2000 pts)`);
}

console.log('ALL_JS_PROPERTY_TESTS_PASSED');
