import { Elysia, t } from "elysia";
import { Database } from "bun:sqlite";

const args = process.argv.slice(2);
function getArg(name: string, dflt: string): string {
  const i = args.indexOf(name);
  return i >= 0 && i + 1 < args.length ? args[i + 1] : dflt;
}

const host = getArg("--host", "0.0.0.0");
const port = Number(getArg("--port", "18081"));
const dbPath = getArg("--db", "/tmp/elysia_bench.sqlite3");
const upPort = Number(getArg("--upstream-port", "18099"));

const db = new Database(dbPath);
db.exec("PRAGMA journal_mode=WAL; PRAGMA busy_timeout=500;");
db.exec(`
  CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    body TEXT NOT NULL
  );
`);
const rowCount = (db.query("SELECT COUNT(*) AS n FROM notes").get() as { n: number }).n;
if (rowCount === 0) {
  const ins = db.prepare("INSERT INTO notes (title, body) VALUES (?, ?)");
  for (let i = 1; i <= 10; i++) {
    ins.run(`Note ${i}`, `Benchmark field observation number ${i}.`);
  }
}
const selectNotes = db.prepare("SELECT id, title, body FROM notes ORDER BY id ASC LIMIT 10");

const EXPECTED_AUTH = "Basic " + Buffer.from("bench:bench-secret-pass").toString("base64");

function escHtml(s: string): string {
  return s.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}

function renderSsr(notes: { id: number; title: string; body: string }[]): string {
  const items = notes.map(n => `<li class="note"><h3>${escHtml(n.title)}</h3><p>${escHtml(n.body)}</p></li>`).join("");
  return `<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Elysia Bench SSR</title></head><body><main><h1>Edvin Fieldnotes Bench</h1><p id="count">${notes.length} notes</p><ul id="notes">${items}</ul></main></body></html>`;
}

const app = new Elysia()
  .get("/health", () => new Response("ok", { headers: { "content-type": "text/plain" } }))
  .get("/plaintext", () => new Response("Hello, World!", { headers: { "content-type": "text/plain" } }))
  .post("/api/validate", ({ body, set }) => {
    const raw = body as { title?: unknown; body?: unknown } | null;
    if (!raw || typeof raw.title !== "string" || typeof raw.body !== "string") {
      set.status = 400;
      return { error: "bad_request" };
    }
    const title = raw.title.trim();
    const text = raw.body.trim();
    if (title.length < 3 || title.length > 80 || text.length === 0 || text.length > 1000) {
      set.status = 422;
      return { error: "validation_failed" };
    }
    return { ok: true, title, len: text.length };
  })
  .get("/api/notes", ({ request, set }) => {
    if (request.headers.get("authorization") !== EXPECTED_AUTH) {
      set.status = 401;
      set.headers["www-authenticate"] = 'Basic realm="bench"';
      return { error: "unauthorized" };
    }
    const notes = selectNotes.all() as { id: number; title: string; body: string }[];
    return { notes, count: notes.length };
  })
  .get("/ssr", () => {
    const notes = selectNotes.all() as { id: number; title: string; body: string }[];
    return new Response(renderSsr(notes), { headers: { "content-type": "text/html; charset=utf-8" } });
  })
  .get("/proxy", async () => {
    const res = await fetch(`http://127.0.0.1:${upPort}/fast`, { signal: AbortSignal.timeout(2000) });
    return new Response(await res.text(), { status: res.status, headers: { "content-type": "application/json" } });
  })
  .get("/proxy-slow", async () => {
    try {
      const res = await fetch(`http://127.0.0.1:${upPort}/slow?ms=600`, { signal: AbortSignal.timeout(150) });
      return new Response(await res.text(), { status: res.status, headers: { "content-type": "application/json" } });
    } catch {
      return new Response("upstream timeout", { status: 504 });
    }
  })
  .get("/events", () => new Response("retry: 1250\nid: 1\nevent: board\ndata: 1\n\n", {
    headers: { "content-type": "text/event-stream", "cache-control": "no-cache" },
  }))
  .listen({ hostname: host, port, reusePort: true });

console.log(`elysia listening on ${app.server?.hostname}:${app.server?.port}`);
