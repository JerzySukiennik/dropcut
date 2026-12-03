// dropcut relay: serves the app shell and pipes /api and /media to the studio machine, which connects outward over one WebSocket.
import { DurableObject } from "cloudflare:workers";

const enc = new TextEncoder();
const dec = new TextDecoder();
const PASS = ["cookie", "content-type", "range", "if-range", "if-none-match", "if-modified-since", "accept"];
const DROP = new Set(["connection", "keep-alive", "transfer-encoding", "upgrade", "server", "date"]);
const CHUNK = 256 << 10;
const WINDOW = 4 << 20;
const ACK = 256 << 10;

async function same(a, b) {
  const [x, y] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(a)),
    crypto.subtle.digest("SHA-256", enc.encode(b)),
  ]);
  return crypto.subtle.timingSafeEqual(x, y);
}

function frame(type, id, data) {
  const out = new Uint8Array(5 + (data ? data.length : 0));
  out[0] = type.charCodeAt(0);
  new DataView(out.buffer).setUint32(1, id);
  if (data) out.set(data, 5);
  return out;
}

const offline = (status) => Response.json({ error: "offline" }, { status, headers: { "Cache-Control": "no-store" } });

export default {
  async fetch(req, env) {
    const path = new URL(req.url).pathname;
    const hub = env.HUB.get(env.HUB.idFromName("studio"));
    if (path === "/studio") {
      const offered = (req.headers.get("Sec-WebSocket-Protocol") || "").split(",").map((s) => s.trim());
      const ok = req.headers.get("Upgrade") === "websocket" && env.STUDIO_TOKEN && offered[1] && (await same(offered[1], env.STUDIO_TOKEN));
      return ok ? hub.fetch(req) : new Response("not found", { status: 404 });
    }
    if (path.startsWith("/api/") || path.startsWith("/media/")) return hub.fetch(req);
    return env.ASSETS.fetch(req);
  },
};

export class Hub extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.calls = new Map();
    this.awake = null;
    this.ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair("p", "q"));
  }

  studio() {
    return this.ctx.getWebSockets("studio").find((ws) => ws.readyState === 1) || null;
  }

  hold() {
    if (this.calls.size && !this.awake) this.awake = setInterval(() => this.hold(), 5000);
    if (!this.calls.size && this.awake) {
      clearInterval(this.awake);
      this.awake = null;
    }
  }

  async fetch(req) {
    const url = new URL(req.url);
    if (url.pathname === "/studio") {
      for (const old of this.ctx.getWebSockets("studio")) {
        try { old.close(1000, "replaced"); } catch {}
      }
      this.fail();
      const [outer, inner] = Object.values(new WebSocketPair());
      this.ctx.acceptWebSocket(inner, ["studio"]);
      return new Response(null, { status: 101, webSocket: outer, headers: { "Sec-WebSocket-Protocol": "dropcut" } });
    }
    const ws = this.studio();
    if (!ws) return offline(503);
    let id = 0;
    while (!id || this.calls.has(id)) id = crypto.getRandomValues(new Uint32Array(1))[0];
    const call = { head: null, writer: null, bare: req.method === "HEAD", sent: 0, acked: 0, wake: null, got: 0, told: 0, done: false };
    const ready = new Promise((res) => (call.head = res));
    this.calls.set(id, call);
    this.hold();
    const h = [];
    for (const k of PASS) {
      const v = req.headers.get(k);
      if (v) h.push([k, v]);
    }
    h.push(["x-forwarded-proto", "https"]);
    try {
      ws.send(frame("Q", id, enc.encode(JSON.stringify({ m: req.method, u: url.pathname + url.search, h }))));
    } catch {
      this.calls.delete(id);
      this.hold();
      return offline(503);
    }
    this.pump(ws, id, call, req);
    const timer = setTimeout(() => call.head && call.head(null), 60000);
    const res = await ready;
    clearTimeout(timer);
    if (res) return res;
    this.drop(ws, id, call);
    return offline(504);
  }

  async pump(ws, id, call, req) {
    try {
      if (req.body) {
        const reader = req.body.getReader();
        for (;;) {
          const { done, value } = await reader.read();
          if (done || call.done) break;
          for (let o = 0; o < value.length; o += CHUNK) {
            while (call.sent - call.acked > WINDOW && !call.done) await new Promise((r) => (call.wake = r));
            if (call.done) return;
            const part = value.subarray(o, o + CHUNK);
            ws.send(frame("B", id, part));
            call.sent += part.length;
          }
        }
      }
      if (!call.done) ws.send(frame("E", id));
    } catch {
      this.drop(ws, id, call);
    }
  }

  webSocketMessage(ws, msg) {
    if (typeof msg === "string" || msg.byteLength < 5) return;
    const view = new Uint8Array(msg);
    const type = String.fromCharCode(view[0]);
    const id = new DataView(msg).getUint32(1);
    const call = this.calls.get(id);
    if (!call) return;
    const data = view.subarray(5);
    if (type === "a") {
      call.acked = Number(dec.decode(data));
      if (call.wake) {
        const wake = call.wake;
        call.wake = null;
        wake();
      }
    } else if (type === "H" && call.head) {
      const { s, h } = JSON.parse(dec.decode(data));
      const headers = new Headers();
      for (const [k, v] of h) if (!DROP.has(k.toLowerCase())) headers.append(k, v);
      const head = call.head;
      call.head = null;
      if (call.bare || s === 204 || s === 304 || s < 200) {
        head(new Response(null, { status: s, headers }));
        return;
      }
      const len = headers.get("content-length");
      const { readable, writable } = len !== null && /^\d+$/.test(len) ? new FixedLengthStream(Number(len)) : new TransformStream();
      call.writer = writable.getWriter();
      head(new Response(readable, { status: s, headers }));
    } else if (type === "D" && call.writer) {
      const copy = data.slice();
      call.writer.write(copy).then(
        () => {
          call.got += copy.length;
          if (call.got - call.told >= ACK && !call.done) {
            call.told = call.got;
            try { ws.send(frame("A", id, enc.encode(String(call.got)))); } catch {}
          }
        },
        () => this.drop(ws, id, call),
      );
    } else if (type === "F") {
      call.done = true;
      this.calls.delete(id);
      this.hold();
      if (call.head) call.head(new Response(null, { status: 502 }));
      if (call.writer) call.writer.close().catch(() => {});
      if (call.wake) call.wake();
    }
  }

  drop(ws, id, call) {
    if (call.done) return;
    call.done = true;
    this.calls.delete(id);
    this.hold();
    try { ws.send(frame("X", id)); } catch {}
    if (call.writer) call.writer.abort("closed").catch(() => {});
    if (call.wake) call.wake();
  }

  fail() {
    for (const call of this.calls.values()) {
      call.done = true;
      if (call.head) call.head(offline(502));
      if (call.writer) call.writer.abort("studio gone").catch(() => {});
      if (call.wake) call.wake();
    }
    this.calls.clear();
    this.hold();
  }

  webSocketClose() {
    if (!this.studio()) this.fail();
  }

  webSocketError() {
    if (!this.studio()) this.fail();
  }
}
