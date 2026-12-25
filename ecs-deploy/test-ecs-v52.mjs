// Automated E2E verification for Nebula Gel v5.2 on domestic ECS (https://saucodesense.com/nebula/)
const BASE = 'https://saucodesense.com/nebula';
const WS_BASE = 'wss://saucodesense.com/nebula/ws';
const RUN_ID = Date.now().toString(36).slice(-5);
const UA = `_v52a_${RUN_ID}`;
const UB = `_v52b_${RUN_ID}`;
const UG = `_v52g_${RUN_ID}`;
const PW = 'testPass123!';
const ROOM = `V${RUN_ID.slice(-3).toUpperCase()}`.slice(0, 6);

function assert(cond, msg) {
  if (!cond) throw new Error(`ASSERT FAIL: ${msg}`);
}

async function httpJson(url, opts = {}) {
  const res = await fetch(url, opts);
  const text = await res.text();
  let json = null;
  try { json = JSON.parse(text); } catch (_) {}
  return { status: res.status, headers: res.headers, text, json };
}

function connectWs(url) {
  return new Promise((resolve, reject) => {
    const ws = new WebSocket(url);
    const msgs = [];
    const waiters = [];
    ws.addEventListener('message', (ev) => {
      const data = String(ev.data || '');
      let parsed = data;
      try { parsed = JSON.parse(data); } catch (_) {}
      msgs.push(parsed);
      for (let i = waiters.length - 1; i >= 0; i--) {
        if (waiters[i].pred(parsed)) {
          const w = waiters.splice(i, 1)[0];
          clearTimeout(w.timer);
          w.res(parsed);
        }
      }
    });
    ws.addEventListener('open', () => resolve({
      ws,
      msgs,
      waitFor(pred, ms = 8000, label = 'msg') {
        const hit = msgs.find(pred);
        if (hit) return Promise.resolve(hit);
        return new Promise((res, rej) => {
          const timer = setTimeout(() => rej(new Error(`Timeout waiting for ${label}`)), ms);
          waiters.push({ pred, res, timer });
        });
      },
      send(obj) { ws.send(typeof obj === 'string' ? obj : JSON.stringify(obj)); },
      close() { try { ws.close(); } catch (_) {} },
    }));
    ws.addEventListener('error', (e) => reject(e.error || new Error('WS error')));
  });
}

(async () => {
  console.log('=== Nebula Gel v5.2 ECS E2E Test ===', { RUN_ID, ROOM });

  // 1. Existing root app untouched
  const rootRes = await fetch('https://saucodesense.com/', { redirect: 'manual' });
  console.log('1. Existing root status:', rootRes.status, 'location:', rootRes.headers.get('location'));
  assert([200, 301, 302].includes(rootRes.status), `root status ${rootRes.status}`);

  // 2. Static page + asset headers
  const pageRes = await fetch(`${BASE}/`);
  assert(pageRes.status === 200, `nebula page ${pageRes.status}`);
  const html = await pageRes.text();
  assert(html.includes('user-modal') && html.includes('pvp-open-rooms'), 'v5.2 HTML markers missing');
  console.log('2. Page OK:', pageRes.status, html.length, 'bytes, cache-control:', pageRes.headers.get('cache-control'));

  const assetRes = await fetch(`${BASE}/assets/skins_atlas.v5.webp`, { method: 'HEAD' });
  assert(assetRes.status === 200, `atlas ${assetRes.status}`);
  console.log('   Atlas OK:', assetRes.status, 'cache-control:', assetRes.headers.get('cache-control'));

  // 3. Health
  const health = await httpJson(`${BASE}/health`);
  assert(health.status === 200 && health.json?.ok, 'health failed');
  console.log('3. Health OK:', health.json);

  // 4. Register 2 users
  const regA = await httpJson(`${BASE}/api/register`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: UA, password: PW, nickname: `测试甲${RUN_ID}`, avatar: 'cosmic_opal' }),
  });
  assert(regA.status === 200 && regA.json?.token, `regA failed: ${regA.text}`);
  const regB = await httpJson(`${BASE}/api/register`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: UB, password: PW, nickname: `测试乙${RUN_ID}`, avatar: 'sakura_mist' }),
  });
  assert(regB.status === 200 && regB.json?.token, `regB failed: ${regB.text}`);
  console.log('4. Registered A & B:', regA.json.user.id, regB.json.user.id);

  // 5. Login A
  const loginA = await httpJson(`${BASE}/api/login`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username: UA, password: PW }),
  });
  assert(loginA.status === 200 && loginA.json?.token, `loginA failed: ${loginA.text}`);
  const tokA = loginA.json.token;
  const tokB = regB.json.token;
  console.log('5. Login A OK:', loginA.json.user.nickname, loginA.json.user.rankName, loginA.json.user.rating);

  // 6. Guest + upgrade
  const guest = await httpJson(`${BASE}/api/guest`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ nickname: `游客${RUN_ID}` }),
  });
  assert(guest.status === 200 && guest.json?.user?.isGuest, `guest failed: ${guest.text}`);
  const upg = await httpJson(`${BASE}/api/profile`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${guest.json.token}` },
    body: JSON.stringify({ nickname: `升级${RUN_ID}`, username: UG, password: PW, avatar: 'amber_gold' }),
  });
  assert(upg.status === 200 && upg.json?.user?.isGuest === false, `upgrade failed: ${upg.text}`);
  console.log('6. Guest -> Upgrade OK:', upg.json.user.username, upg.json.user.isGuest);

  // 7. Cloud Save monotonic merge
  const sync1 = await httpJson(`${BASE}/api/sync-save`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${tokA}` },
    body: JSON.stringify({ save: { bestScore: 385000, stageCleared: 3, unlockedSpecimens: ['moon_glass', 'sakura_mist'], achievements: ['first_pop'] } }),
  });
  assert(sync1.status === 200 && sync1.json?.cloudSave?.bestScore === 385000, `sync1 failed: ${sync1.text}`);
  const sync2 = await httpJson(`${BASE}/api/sync-save`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${tokA}` },
    body: JSON.stringify({ save: { bestScore: 120000, stageCleared: 1, unlockedSpecimens: ['moon_glass'] } }),
  });
  assert(sync2.status === 200 && sync2.json?.cloudSave?.bestScore === 385000 && sync2.json?.cloudSave?.stageCleared === 3, 'monotonic merge regressed!');
  console.log('7. Cloud Save monotonic merge OK:', sync2.json.cloudSave);

  // 8. Authenticated WSS Match + Open-room visibility in /api/leaderboard
  const cA = await connectWs(`${WS_BASE}?room=${ROOM}&public=1&token=${encodeURIComponent(tokA)}`);
  const rsA = await cA.waitFor(m => m.type === 'room_state', 5000, 'room_state A');
  console.log('8. A joined room:', rsA.room, 'selfId:', rsA.selfId, 'isPublic:', rsA.isPublic);

  const lbWait = await httpJson(`${BASE}/api/leaderboard`);
  assert(lbWait.status === 200 && lbWait.json?.onlineCount >= 1, `lb failed: ${lbWait.text}`);
  const foundOpen = (lbWait.json.openRooms || []).find(r => r.room === ROOM);
  assert(!!foundOpen, `public room ${ROOM} missing from openRooms: ${JSON.stringify(lbWait.json.openRooms)}`);
  console.log('   Open room visible in lobby:', foundOpen, 'onlineCount:', lbWait.json.onlineCount);

  const cB = await connectWs(`${WS_BASE}?room=${ROOM}&public=1&token=${encodeURIComponent(tokB)}`);
  const [cdA, cdB] = await Promise.all([
    cA.waitFor(m => m.type === 'countdown', 5000, 'countdown A'),
    cB.waitFor(m => m.type === 'countdown', 5000, 'countdown B'),
  ]);
  const selfA = cdA.players.find(p => p.userId === regA.json.user.id);
  const selfB = cdB.players.find(p => p.userId === regB.json.user.id);
  assert(selfA && selfB && selfA.rankName && selfB.rankName, 'countdown missing rankName');
  console.log('9. Countdown OK:', cdA.players.map(p => `${p.name}(${p.rankName} ${p.rating})`).join(' vs '));

  const t0 = Date.now();
  cA.send('ping');
  await cA.waitFor(m => m === 'pong', 3000, 'pong');
  console.log('   WSS ping RTT:', Date.now() - t0, 'ms');

  cA.send({ type: 'sync', score: 385000, combo: 12, fever: true, waxLayer: 3 });
  const rvB = await cB.waitFor(m => m.type === 'rival', 5000, 'rival B');
  assert(rvB.score === 385000, `rival score mismatch ${rvB.score}`);

  cA.send({ type: 'finish', score: 385000, maxCombo: 20, waxLayer: 3 });
  cB.send({ type: 'finish', score: 290000, maxCombo: 14, waxLayer: 2 });
  const [resA, resB] = await Promise.all([
    cA.waitFor(m => m.type === 'result', 6000, 'result A'),
    cB.waitFor(m => m.type === 'result', 6000, 'result B'),
  ]);
  const dA = resA.ratingDeltas?.[selfA.id];
  const dB = resB.ratingDeltas?.[selfB.id];
  assert(dA && dA.delta > 0 && dB && dB.delta < 0, `unexpected ratingDeltas: ${JSON.stringify(resA.ratingDeltas)}`);
  console.log('10. Result ELO OK:', { winnerDelta: dA, loserDelta: dB });

  cA.close();
  cB.close();

  // 11. Verify match history persistence in /api/me
  const meA = await httpJson(`${BASE}/api/me`, { headers: { Authorization: `Bearer ${tokA}` } });
  const meB = await httpJson(`${BASE}/api/me`, { headers: { Authorization: `Bearer ${tokB}` } });
  assert(meA.status === 200 && meA.json.matches?.length >= 1 && meA.json.user.wins === 1, 'meA match/wins not persisted');
  assert(meB.status === 200 && meB.json.matches?.length >= 1 && meB.json.user.losses === 1, 'meB match/losses not persisted');
  console.log('11. Match history OK:', {
    userA: { rating: meA.json.user.rating, wins: meA.json.user.wins, match0: meA.json.matches[0] },
    userB: { rating: meB.json.user.rating, losses: meB.json.user.losses, match0: meB.json.matches[0] },
  });

  console.log('ALL_V52_TESTS_PASSED', JSON.stringify({ usernames: [UA, UB, UG], room: ROOM }));
})().catch((err) => {
  console.error('TEST_FAILED:', err);
  process.exit(1);
});
