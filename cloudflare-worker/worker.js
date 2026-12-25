import { DurableObject } from "cloudflare:workers";

const COUNTDOWN_MS = 3300;
const ROUND_MS = 45000;
const FINISH_GRACE_MS = 1200;

let cachedHtml = null;

function sanitizeRoom(raw) {
  return String(raw || "")
    .toUpperCase()
    .replace(/[^A-Z0-9]/g, "")
    .slice(0, 8);
}

function sanitizeName(raw) {
  const s = String(raw || "")
    .trim()
    .replace(/[\r\n\t<>]/g, "")
    .slice(0, 10);
  return s || `玩家${Math.floor(100 + Math.random() * 900)}`;
}

function genRoomCode() {
  const chars = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ";
  let out = "";
  for (let i = 0; i < 4; i++) out += chars[Math.floor(Math.random() * chars.length)];
  return out;
}

export class PvpRoom extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.ctx.blockConcurrencyWhile(async () => {
      this.ctx.storage.sql.exec(`
        CREATE TABLE IF NOT EXISTS kv (
          k TEXT PRIMARY KEY,
          v TEXT NOT NULL
        )
      `);
    });
    this.ctx.setWebSocketAutoResponse(
      new WebSocketRequestResponsePair("ping", "pong")
    );
  }

  async getSiteHtml() {
    const rows = this.ctx.storage.sql
      .exec("SELECT v FROM kv WHERE k = 'site_html'")
      .toArray();
    return rows.length ? rows[0].v : null;
  }

  async setSiteHtml(html) {
    this.ctx.storage.sql.exec(
      "INSERT INTO kv (k, v) VALUES ('site_html', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
      html
    );
    return html.length;
  }

  getState(defaultVal) {
    const rows = this.ctx.storage.sql
      .exec("SELECT v FROM kv WHERE k = 'state'")
      .toArray();
    if (!rows.length) return defaultVal;
    try {
      return JSON.parse(rows[0].v);
    } catch (_) {
      return defaultVal;
    }
  }

  saveState(state) {
    this.ctx.storage.sql.exec(
      "INSERT INTO kv (k, v) VALUES ('state', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
      JSON.stringify(state)
    );
  }

  getQueue() {
    const rows = this.ctx.storage.sql
      .exec("SELECT v FROM kv WHERE k = 'queue'")
      .toArray();
    if (!rows.length) return [];
    try {
      return JSON.parse(rows[0].v);
    } catch (_) {
      return [];
    }
  }

  saveQueue(q) {
    this.ctx.storage.sql.exec(
      "INSERT INTO kv (k, v) VALUES ('queue', ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
      JSON.stringify(q)
    );
  }

  safeSend(ws, data) {
    try {
      ws.send(typeof data === "string" ? data : JSON.stringify(data));
      return true;
    } catch (_) {
      return false;
    }
  }

  broadcast(payload, excludeId = null) {
    const raw = typeof payload === "string" ? payload : JSON.stringify(payload);
    for (const ws of this.ctx.getWebSockets()) {
      const att = ws.deserializeAttachment() || {};
      if (excludeId && att.id === excludeId) continue;
      this.safeSend(ws, raw);
    }
  }

  activeSocketsById() {
    const map = new Map();
    for (const ws of this.ctx.getWebSockets()) {
      const att = ws.deserializeAttachment();
      if (att && att.id) map.set(att.id, ws);
    }
    return map;
  }

  async finalizeMatch(state) {
    if (state.phase === "finished") return;
    state.phase = "finished";
    const list = Object.values(state.players).map((p) => ({
      id: p.id,
      name: p.name,
      score: Math.round(Number(p.score) || 0),
      maxCombo: Number(p.maxCombo) || 0,
      waxLayer: Number(p.waxLayer) || 1,
    }));
    list.sort((a, b) => b.score - a.score);
    const tie = list.length >= 2 && list[0].score === list[1].score;
    const winnerId = tie || list.length === 0 ? null : list[0].id;
    this.saveState(state);
    try {
      await this.ctx.storage.deleteAlarm();
    } catch (_) {}
    this.broadcast({
      type: "result",
      room: state.room,
      players: list,
      winnerId,
      tie,
      serverNow: Date.now(),
    });
    console.log(
      JSON.stringify({
        event: "match_result",
        room: state.room,
        round: state.round,
        winnerId,
        tie,
        scores: list.map((p) => p.score),
      })
    );
  }

  async startCountdown(state) {
    const now = Date.now();
    state.round = (state.round || 0) + 1;
    state.phase = "countdown";
    state.startAt = now + COUNTDOWN_MS;
    state.endAt = state.startAt + ROUND_MS;
    for (const p of Object.values(state.players)) {
      p.score = 0;
      p.combo = 0;
      p.fever = false;
      p.waxLayer = 1;
      p.maxCombo = 0;
      p.finished = false;
      p.ready = false;
    }
    this.saveState(state);
    await this.ctx.storage.setAlarm(state.endAt + FINISH_GRACE_MS);
    this.broadcast({
      type: "countdown",
      room: state.room,
      round: state.round,
      serverNow: now,
      startAt: state.startAt,
      endAt: state.endAt,
      players: Object.values(state.players),
    });
    console.log(
      JSON.stringify({
        event: "match_countdown",
        room: state.room,
        round: state.round,
        playerCount: Object.keys(state.players).length,
      })
    );
  }

  async fetch(request) {
    const upgradeHeader = request.headers.get("Upgrade");
    if (!upgradeHeader || upgradeHeader.toLowerCase() !== "websocket") {
      return new Response("Expected WebSocket upgrade", { status: 426 });
    }

    const url = new URL(request.url);
    const mode = url.searchParams.get("mode");
    const name = sanitizeName(url.searchParams.get("name"));
    const id = crypto.randomUUID().slice(0, 12);

    const pair = new WebSocketPair();
    const [client, server] = Object.values(pair);

    if (mode === "quick") {
      this.ctx.acceptWebSocket(server);
      server.serializeAttachment({ id, name, lobby: true });

      const sockets = this.activeSocketsById();
      const q = this.getQueue().filter((entry) => entry.id !== id && sockets.has(entry.id));

      if (q.length > 0) {
        const peer = q.shift();
        this.saveQueue(q);
        const room = genRoomCode();
        const peerWs = sockets.get(peer.id);
        const payload = JSON.stringify({
          type: "matched",
          room,
          serverNow: Date.now(),
        });
        if (peerWs) this.safeSend(peerWs, payload);
        this.safeSend(server, payload);
        console.log(JSON.stringify({ event: "quick_matched", room }));
      } else {
        q.push({ id, name });
        this.saveQueue(q);
      }

      return new Response(null, { status: 101, webSocket: client });
    }

    const roomCode = sanitizeRoom(url.searchParams.get("room")) || genRoomCode();
    const sockets = this.activeSocketsById();
    const state = this.getState({
      room: roomCode,
      phase: "waiting",
      round: 0,
      startAt: 0,
      endAt: 0,
      players: {},
    });
    state.room = roomCode;

    for (const pid of Object.keys(state.players)) {
      if (!sockets.has(pid)) {
        delete state.players[pid];
      }
    }

    if (Object.keys(state.players).length >= 2) {
      server.accept();
      this.safeSend(server, {
        type: "error",
        code: "ROOM_FULL",
        message: "房间已满（最多 2 人），请另建房间",
      });
      server.close(1000, "Room full");
      return new Response(null, { status: 101, webSocket: client });
    }

    this.ctx.acceptWebSocket(server);
    server.serializeAttachment({ id, name, room: roomCode, lobby: false });

    state.players[id] = {
      id,
      name,
      score: 0,
      combo: 0,
      fever: false,
      waxLayer: 1,
      maxCombo: 0,
      finished: false,
      ready: false,
    };
    this.saveState(state);

    this.safeSend(server, {
      type: "room_state",
      room: roomCode,
      selfId: id,
      phase: state.phase,
      players: Object.values(state.players),
      serverNow: Date.now(),
      startAt: state.startAt || undefined,
      endAt: state.endAt || undefined,
    });

    const count = Object.keys(state.players).length;
    if (count === 2 && (state.phase === "waiting" || state.phase === "finished")) {
      await this.startCountdown(state);
    }

    return new Response(null, { status: 101, webSocket: client });
  }

  async webSocketMessage(ws, message) {
    const raw = typeof message === "string" ? message : new TextDecoder().decode(message);
    if (raw === "ping") {
      this.safeSend(ws, "pong");
      return;
    }

    const att = ws.deserializeAttachment() || {};
    if (att.lobby || !att.id) return;

    let msg;
    try {
      msg = JSON.parse(raw);
    } catch (_) {
      return;
    }
    if (!msg || typeof msg !== "object") return;

    const state = this.getState({
      room: att.room || "",
      phase: "waiting",
      round: 0,
      startAt: 0,
      endAt: 0,
      players: {},
    });
    const player = state.players[att.id];
    if (!player) return;

    if (msg.type === "sync") {
      player.score = Math.max(0, Math.min(9999999, Number(msg.score) || 0));
      player.combo = Math.max(0, Number(msg.combo) || 0);
      player.fever = !!msg.fever;
      player.waxLayer = Math.max(1, Number(msg.waxLayer) || 1);
      this.saveState(state);
      this.broadcast(
        {
          type: "rival",
          id: player.id,
          name: player.name,
          score: player.score,
          combo: player.combo,
          fever: player.fever,
          waxLayer: player.waxLayer,
          serverNow: Date.now(),
        },
        player.id
      );
      return;
    }

    if (msg.type === "attack") {
      const kind = msg.kind === "freeze" ? "freeze" : "shock";
      const duration = Math.max(0.8, Math.min(4.5, Number(msg.duration) || 2.0));
      this.broadcast(
        {
          type: "under_attack",
          kind,
          duration,
          fromName: player.name,
          serverNow: Date.now(),
        },
        player.id
      );
      return;
    }

    if (msg.type === "finish") {
      player.score = Math.max(
        player.score,
        Math.min(9999999, Math.round(Number(msg.score) || 0))
      );
      player.maxCombo = Math.max(player.maxCombo, Number(msg.maxCombo) || 0);
      player.waxLayer = Math.max(player.waxLayer, Number(msg.waxLayer) || 1);
      player.finished = true;
      this.saveState(state);

      const players = Object.values(state.players);
      if (players.length < 2 || players.every((p) => p.finished)) {
        await this.finalizeMatch(state);
      }
      return;
    }

    if (msg.type === "rematch") {
      player.ready = true;
      this.saveState(state);
      const players = Object.values(state.players);
      const readyIds = players.filter((p) => p.ready).map((p) => p.id);
      this.broadcast({
        type: "rematch_status",
        readyIds,
        serverNow: Date.now(),
      });
      if (players.length === 2 && readyIds.length === 2) {
        await this.startCountdown(state);
      }
    }
  }

  async handleDisconnect(ws) {
    const att = ws.deserializeAttachment() || {};
    if (!att.id) return;

    if (att.lobby) {
      const q = this.getQueue().filter((entry) => entry.id !== att.id);
      this.saveQueue(q);
      return;
    }

    const state = this.getState(null);
    if (!state || !state.players[att.id]) return;

    const leftName = state.players[att.id].name || "对手";
    delete state.players[att.id];
    const remaining = Object.keys(state.players).length;
    if (remaining === 0) {
      state.phase = "waiting";
      this.saveState(state);
      try {
        await this.ctx.storage.deleteAlarm();
      } catch (_) {}
      return;
    }

    this.saveState(state);
    this.broadcast({
      type: "rival_left",
      name: leftName,
      serverNow: Date.now(),
    });
    if (state.phase === "countdown" || state.phase === "playing") {
      await this.finalizeMatch(state);
    }
  }

  async webSocketClose(ws) {
    await this.handleDisconnect(ws);
  }

  async webSocketError(ws) {
    await this.handleDisconnect(ws);
  }

  async alarm() {
    const state = this.getState(null);
    if (!state) return;
    if (state.phase === "countdown" || state.phase === "playing") {
      await this.finalizeMatch(state);
    }
  }
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.pathname === "/health") {
      return Response.json(
        { ok: true, service: "nebula-gel-pvp" },
        { headers: { "Cache-Control": "no-store" } }
      );
    }

    if (url.pathname === "/ws") {
      const upgrade = request.headers.get("Upgrade");
      if (!upgrade || upgrade.toLowerCase() !== "websocket") {
        return new Response("Expected WebSocket upgrade", { status: 426 });
      }
      const mode = url.searchParams.get("mode");
      const key =
        mode === "quick"
          ? "lobby:quickmatch"
          : `room:${sanitizeRoom(url.searchParams.get("room")) || genRoomCode()}`;
      const stub = env.PVP_ROOM.getByName(key);
      return stub.fetch(request);
    }

    if (url.pathname === "/" || url.pathname === "/index.html") {
      if (!cachedHtml) {
        const site = env.PVP_ROOM.getByName("meta:site");
        cachedHtml = await site.getSiteHtml();
      }
      if (!cachedHtml) {
        return new Response("Site HTML not seeded yet", { status: 503 });
      }
      return new Response(cachedHtml, {
        status: 200,
        headers: {
          "Content-Type": "text/html; charset=utf-8",
          "Cache-Control": "no-cache, must-revalidate",
        },
      });
    }

    if (url.pathname === "/favicon.ico") {
      return new Response(null, { status: 204 });
    }

    return new Response("Not Found", { status: 404 });
  },
};
