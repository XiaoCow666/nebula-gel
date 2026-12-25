// Zero-dependency Local LAN HTTP + RFC 6455 WebSocket Server for 「星云捏捏」 1v1 PvP
import http from 'node:http';
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const INDEX_PATH = path.join(__dirname, 'index.html');
const PORT = Number(process.env.PORT || 8765);
const HOST = process.env.HOST || '0.0.0.0';

const COUNTDOWN_MS = 3300;
const ROUND_MS = 45000;
const FINISH_GRACE_MS = 1200;
const MAX_PAYLOAD = 65536;
const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';

function sanitizeRoom(raw) {
  return String(raw || '')
    .toUpperCase()
    .replace(/[^A-Z0-9]/g, '')
    .slice(0, 8);
}

function sanitizeName(raw) {
  const s = String(raw || '')
    .trim()
    .replace(/[\r\n\t<>]/g, '')
    .slice(0, 10);
  return s || `玩家${Math.floor(100 + Math.random() * 900)}`;
}

function genRoomCode() {
  const chars = '23456789ABCDEFGHJKLMNPQRSTUVWXYZ';
  let out = '';
  for (let i = 0; i < 4; i++) out += chars[Math.floor(Math.random() * chars.length)];
  return out;
}

// --- Minimal RFC 6455 WebSocket Wrapper ---
function encodeFrame(opcode, payloadBuf) {
  const len = payloadBuf.length;
  let header;
  if (len < 126) {
    header = Buffer.alloc(2);
    header[0] = 0x80 | opcode;
    header[1] = len;
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payloadBuf]);
}

function createWsClient(socket, onText, onClose) {
  let closed = false;
  let buffer = Buffer.alloc(0);
  let fragOpcode = 0;
  let fragChunks = [];

  function sendText(data) {
    if (closed || socket.destroyed) return;
    const str = typeof data === 'string' ? data : JSON.stringify(data);
    try {
      socket.write(encodeFrame(0x1, Buffer.from(str, 'utf8')));
    } catch (_) {}
  }

  function close(code = 1000, reason = '') {
    if (closed) return;
    closed = true;
    try {
      const reasonBuf = Buffer.from(reason, 'utf8');
      const payload = Buffer.alloc(2 + reasonBuf.length);
      payload.writeUInt16BE(code, 0);
      reasonBuf.copy(payload, 2);
      socket.write(encodeFrame(0x8, payload));
    } catch (_) {}
    try { socket.end(); } catch (_) {}
    onClose();
  }

  function handleData(chunk) {
    if (closed) return;
    buffer = Buffer.concat([buffer, chunk]);
    while (buffer.length >= 2) {
      const b0 = buffer[0];
      const b1 = buffer[1];
      const fin = (b0 & 0x80) !== 0;
      const opcode = b0 & 0x0f;
      const masked = (b1 & 0x80) !== 0;
      let payloadLen = b1 & 0x7f;
      let offset = 2;

      if (payloadLen === 126) {
        if (buffer.length < 4) return;
        payloadLen = buffer.readUInt16BE(2);
        offset = 4;
      } else if (payloadLen === 127) {
        if (buffer.length < 10) return;
        const bigLen = buffer.readBigUInt64BE(2);
        if (bigLen > BigInt(MAX_PAYLOAD)) { close(1009, 'Frame too large'); return; }
        payloadLen = Number(bigLen);
        offset = 10;
      }

      if (payloadLen > MAX_PAYLOAD) { close(1009, 'Frame too large'); return; }
      const maskBytes = masked ? 4 : 0;
      if (buffer.length < offset + maskBytes + payloadLen) return;

      let mask = null;
      if (masked) {
        mask = buffer.subarray(offset, offset + 4);
        offset += 4;
      }
      const raw = buffer.subarray(offset, offset + payloadLen);
      buffer = buffer.subarray(offset + payloadLen);

      let payload;
      if (masked) {
        payload = Buffer.alloc(payloadLen);
        for (let i = 0; i < payloadLen; i++) payload[i] = raw[i] ^ mask[i & 3];
      } else {
        payload = raw;
      }

      if (opcode === 0x8) {
        close(1000);
        return;
      }
      if (opcode === 0x9) {
        if (!closed && !socket.destroyed) {
          try { socket.write(encodeFrame(0xA, payload)); } catch (_) {}
        }
        continue;
      }
      if (opcode === 0xA) continue;

      if (opcode === 0x0) {
        fragChunks.push(payload);
        if (fin && fragOpcode === 0x1) {
          const full = Buffer.concat(fragChunks).toString('utf8');
          fragChunks = [];
          fragOpcode = 0;
          onText(full);
        }
      } else if (opcode === 0x1) {
        if (fin) {
          onText(payload.toString('utf8'));
        } else {
          fragOpcode = 0x1;
          fragChunks = [payload];
        }
      }
    }
  }

  socket.on('data', handleData);
  socket.on('error', () => {
    if (!closed) {
      closed = true;
      onClose();
    }
  });
  socket.on('close', () => {
    if (!closed) {
      closed = true;
      onClose();
    }
  });

  return { sendText, close, isClosed: () => closed };
}

// --- Shared Room & Quick-Match State ---
const quickQueue = []; // [{ id, name, client }]
const rooms = new Map(); // code -> room

function getOrCreateRoom(code) {
  let room = rooms.get(code);
  if (!room) {
    room = {
      code,
      phase: 'waiting', // waiting | countdown | playing | finished
      round: 0,
      startAt: 0,
      endAt: 0,
      finishTimer: null,
      players: new Map(), // id -> { id, name, score, combo, fever, waxLayer, maxCombo, finished, ready, client }
    };
    rooms.set(code, room);
  }
  return room;
}

function serializePlayers(room) {
  return [...room.players.values()].map(p => ({
    id: p.id,
    name: p.name,
    score: p.score,
    combo: p.combo,
    fever: p.fever,
    waxLayer: p.waxLayer,
    maxCombo: p.maxCombo,
    ready: p.ready,
  }));
}

function broadcast(room, payload, excludeId = null) {
  for (const p of room.players.values()) {
    if (excludeId && p.id === excludeId) continue;
    p.client.sendText(payload);
  }
}

function clearRoomTimer(room) {
  if (room.finishTimer) {
    clearTimeout(room.finishTimer);
    room.finishTimer = null;
  }
}

function finalizeRoom(room) {
  if (room.phase === 'finished') return;
  clearRoomTimer(room);
  room.phase = 'finished';
  const list = [...room.players.values()].map(p => ({
    id: p.id,
    name: p.name,
    score: Math.round(p.score),
    maxCombo: p.maxCombo,
    waxLayer: p.waxLayer,
  }));
  list.sort((a, b) => b.score - a.score);
  const tie = list.length >= 2 && list[0].score === list[1].score;
  const winnerId = tie || list.length === 0 ? null : list[0].id;
  broadcast(room, {
    type: 'result',
    room: room.code,
    players: list,
    winnerId,
    tie,
    serverNow: Date.now(),
  });
}

function startCountdown(room) {
  clearRoomTimer(room);
  const now = Date.now();
  room.round += 1;
  room.phase = 'countdown';
  room.startAt = now + COUNTDOWN_MS;
  room.endAt = room.startAt + ROUND_MS;
  for (const p of room.players.values()) {
    p.score = 0;
    p.combo = 0;
    p.fever = false;
    p.waxLayer = 1;
    p.maxCombo = 0;
    p.finished = false;
    p.ready = false;
  }
  broadcast(room, {
    type: 'countdown',
    room: room.code,
    round: room.round,
    serverNow: now,
    startAt: room.startAt,
    endAt: room.endAt,
    players: serializePlayers(room),
  });
  room.finishTimer = setTimeout(() => finalizeRoom(room), COUNTDOWN_MS + ROUND_MS + FINISH_GRACE_MS);
}

// --- HTTP Server ---
const server = http.createServer((req, res) => {
  const url = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);
  if (url.pathname === '/health') {
    res.writeHead(200, { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' });
    res.end(JSON.stringify({ ok: true, service: 'nebula-gel-lan-pvp', rooms: rooms.size, queue: quickQueue.length }));
    return;
  }
  if (url.pathname === '/' || url.pathname === '/index.html') {
    fs.readFile(INDEX_PATH, (err, data) => {
      if (err) {
        res.writeHead(500, { 'Content-Type': 'text/plain; charset=utf-8' });
        res.end('Failed to load index.html');
        return;
      }
      res.writeHead(200, {
        'Content-Type': 'text/html; charset=utf-8',
        'Cache-Control': 'no-cache, no-store, must-revalidate',
      });
      res.end(data);
    });
    return;
  }
  if (url.pathname === '/favicon.ico') {
    res.writeHead(204);
    res.end();
    return;
  }
  res.writeHead(404, { 'Content-Type': 'text/plain; charset=utf-8' });
  res.end('Not found');
});

server.on('upgrade', (req, socket) => {
  const url = new URL(req.url || '/', `http://${req.headers.host || 'localhost'}`);
  if (url.pathname !== '/ws') {
    socket.destroy();
    return;
  }
  const key = req.headers['sec-websocket-key'];
  if (!key) {
    socket.destroy();
    return;
  }
  const accept = crypto.createHash('sha1').update(key + WS_GUID).digest('base64');
  socket.write(
    'HTTP/1.1 101 Switching Protocols\r\n' +
    'Upgrade: websocket\r\n' +
    'Connection: Upgrade\r\n' +
    `Sec-WebSocket-Accept: ${accept}\r\n` +
    '\r\n'
  );
  socket.setNoDelay(true);

  const playerId = crypto.randomUUID().slice(0, 12);
  const name = sanitizeName(url.searchParams.get('name'));
  const mode = url.searchParams.get('mode');

  if (mode === 'quick') {
    let client;
    const removeFromQueue = () => {
      const idx = quickQueue.findIndex(q => q.id === playerId);
      if (idx >= 0) quickQueue.splice(idx, 1);
    };
    client = createWsClient(
      socket,
      (raw) => {
        if (raw === 'ping') client.sendText('pong');
      },
      removeFromQueue
    );
    // Clean any stale closed entries
    for (let i = quickQueue.length - 1; i >= 0; i--) {
      if (quickQueue[i].client.isClosed()) quickQueue.splice(i, 1);
    }
    if (quickQueue.length > 0) {
      const peer = quickQueue.shift();
      let code = genRoomCode();
      while (rooms.has(code)) code = genRoomCode();
      peer.client.sendText({ type: 'matched', room: code, serverNow: Date.now() });
      client.sendText({ type: 'matched', room: code, serverNow: Date.now() });
    } else {
      quickQueue.push({ id: playerId, name, client });
    }
    return;
  }

  const roomCode = sanitizeRoom(url.searchParams.get('room')) || genRoomCode();
  const room = getOrCreateRoom(roomCode);

  if (room.players.size >= 2) {
    const temp = createWsClient(socket, () => {}, () => {});
    temp.sendText({ type: 'error', code: 'ROOM_FULL', message: '房间已满（最多 2 人），请另建房间' });
    setTimeout(() => temp.close(1000, 'Room full'), 80);
    return;
  }

  const player = {
    id: playerId,
    name,
    score: 0,
    combo: 0,
    fever: false,
    waxLayer: 1,
    maxCombo: 0,
    finished: false,
    ready: false,
    client: null,
  };

  player.client = createWsClient(
    socket,
    (raw) => {
      if (raw === 'ping') {
        player.client.sendText('pong');
        return;
      }
      let msg;
      try { msg = JSON.parse(raw); } catch (_) { return; }
      if (!msg || typeof msg !== 'object') return;

      if (msg.type === 'sync') {
        player.score = Math.max(0, Math.min(9999999, Number(msg.score) || 0));
        player.combo = Math.max(0, Number(msg.combo) || 0);
        player.fever = !!msg.fever;
        player.waxLayer = Math.max(1, Number(msg.waxLayer) || 1);
        broadcast(room, {
          type: 'rival',
          id: player.id,
          name: player.name,
          score: player.score,
          combo: player.combo,
          fever: player.fever,
          waxLayer: player.waxLayer,
          serverNow: Date.now(),
        }, player.id);
        return;
      }

      if (msg.type === 'attack') {
        const kind = msg.kind === 'freeze' ? 'freeze' : 'shock';
        const duration = Math.max(0.8, Math.min(4.5, Number(msg.duration) || 2.0));
        broadcast(room, {
          type: 'under_attack',
          kind,
          duration,
          fromName: player.name,
          serverNow: Date.now(),
        }, player.id);
        return;
      }

      if (msg.type === 'finish') {
        player.score = Math.max(player.score, Math.min(9999999, Math.round(Number(msg.score) || 0)));
        player.maxCombo = Math.max(player.maxCombo, Number(msg.maxCombo) || 0);
        player.waxLayer = Math.max(player.waxLayer, Number(msg.waxLayer) || 1);
        player.finished = true;
        const allFinished = [...room.players.values()].every(p => p.finished);
        if (allFinished || room.players.size < 2) {
          finalizeRoom(room);
        }
        return;
      }

      if (msg.type === 'rematch') {
        player.ready = true;
        const readyIds = [...room.players.values()].filter(p => p.ready).map(p => p.id);
        broadcast(room, { type: 'rematch_status', readyIds, serverNow: Date.now() });
        if (room.players.size === 2 && readyIds.length === 2) {
          startCountdown(room);
        }
      }
    },
    () => {
      if (!room.players.has(playerId)) return;
      room.players.delete(playerId);
      broadcast(room, { type: 'rival_left', name: player.name, serverNow: Date.now() });
      if (room.players.size === 0) {
        clearRoomTimer(room);
        rooms.delete(roomCode);
      } else if (room.phase === 'countdown' || room.phase === 'playing') {
        finalizeRoom(room);
      } else {
        room.phase = 'waiting';
      }
    }
  );

  room.players.set(playerId, player);
  player.client.sendText({
    type: 'room_state',
    room: roomCode,
    selfId: playerId,
    phase: room.phase,
    players: serializePlayers(room),
    serverNow: Date.now(),
    startAt: room.startAt || undefined,
    endAt: room.endAt || undefined,
  });

  if (room.players.size === 2 && (room.phase === 'waiting' || room.phase === 'finished')) {
    startCountdown(room);
  }
});

server.listen(PORT, HOST, () => {
  console.log(`[NebulaGel LAN PvP] Listening on http://${HOST}:${PORT} (HTTP + WebSocket /ws)`);
});
