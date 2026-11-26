use base64::Engine;
use ntex::web::{self, App, HttpRequest, HttpResponse, HttpServer};
use rusqlite::Connection;
use serde::{Deserialize, Serialize};
use std::sync::{Arc, Mutex};
use std::time::Duration;

#[derive(Deserialize)]
struct Draft {
    title: String,
    body: String,
}

#[derive(Serialize)]
struct ValidOk {
    ok: bool,
    title: String,
    len: usize,
}

#[derive(Serialize)]
struct Note {
    id: i64,
    title: String,
    body: String,
}

#[derive(Serialize)]
struct Board {
    notes: Vec<Note>,
    count: usize,
}

struct AppState {
    db: Mutex<Connection>,
    expected_auth: String,
    fast_url: String,
    slow_url: String,
    client: reqwest::Client,
}

fn read_board(state: &AppState) -> Result<Board, String> {
    let conn = state.db.lock().map_err(|e| e.to_string())?;
    let mut stmt = conn
        .prepare_cached("SELECT id, title, body FROM notes ORDER BY id ASC LIMIT 10")
        .map_err(|e| e.to_string())?;
    let rows = stmt
        .query_map([], |r| {
            Ok(Note {
                id: r.get(0)?,
                title: r.get(1)?,
                body: r.get(2)?,
            })
        })
        .map_err(|e| e.to_string())?;
    let mut items = Vec::with_capacity(10);
    for row in rows {
        if let Ok(n) = row {
            items.push(n);
        }
    }
    let count = items.len();
    Ok(Board { notes: items, count })
}

fn esc_html(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

#[web::get("/health")]
async fn health() -> HttpResponse {
    HttpResponse::Ok().content_type("text/plain").body("ok")
}

#[web::get("/plaintext")]
async fn plaintext() -> HttpResponse {
    HttpResponse::Ok()
        .content_type("text/plain")
        .body("Hello, World!")
}

#[web::post("/api/validate")]
async fn validate(body: ntex::util::Bytes) -> HttpResponse {
    let draft: Draft = match serde_json::from_slice(&body) {
        Ok(d) => d,
        Err(_) => {
            return HttpResponse::BadRequest()
                .content_type("application/json")
                .body(r#"{"error":"bad_request"}"#);
        }
    };
    let t = draft.title.trim();
    let b = draft.body.trim();
    if t.len() < 3 || t.len() > 80 || b.is_empty() || b.len() > 1000 {
        return HttpResponse::UnprocessableEntity()
            .content_type("application/json")
            .body(r#"{"error":"validation_failed"}"#);
    }
    HttpResponse::Ok().json(&ValidOk {
        ok: true,
        title: t.to_string(),
        len: b.len(),
    })
}

#[web::get("/api/notes")]
async fn notes(req: HttpRequest, state: web::types::State<Arc<AppState>>) -> HttpResponse {
    let auth = req
        .headers()
        .get("authorization")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    if auth != state.expected_auth {
        return HttpResponse::Unauthorized()
            .header("WWW-Authenticate", r#"Basic realm="bench""#)
            .content_type("application/json")
            .body(r#"{"error":"unauthorized"}"#);
    }
    match read_board(&state) {
        Ok(board) => HttpResponse::Ok().json(&board),
        Err(_) => HttpResponse::ServiceUnavailable().body("db error"),
    }
}

#[web::get("/ssr")]
async fn ssr(state: web::types::State<Arc<AppState>>) -> HttpResponse {
    match read_board(&state) {
        Ok(board) => {
            let mut html = String::with_capacity(2048);
            html.push_str("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>ntex Bench SSR</title></head><body><main><h1>Edvin Fieldnotes Bench</h1><p id=\"count\">");
            html.push_str(&board.count.to_string());
            html.push_str(" notes</p><ul id=\"notes\">");
            for n in &board.notes {
                html.push_str("<li class=\"note\"><h3>");
                html.push_str(&esc_html(&n.title));
                html.push_str("</h3><p>");
                html.push_str(&esc_html(&n.body));
                html.push_str("</p></li>");
            }
            html.push_str("</ul></main></body></html>");
            HttpResponse::Ok()
                .content_type("text/html; charset=utf-8")
                .body(html)
        }
        Err(_) => HttpResponse::ServiceUnavailable().body("db error"),
    }
}

#[web::get("/proxy")]
async fn proxy(state: web::types::State<Arc<AppState>>) -> HttpResponse {
    match state
        .client
        .get(&state.fast_url)
        .timeout(Duration::from_millis(2000))
        .send()
        .await
    {
        Ok(resp) => {
            let body = resp.bytes().await.unwrap_or_default().to_vec();
            HttpResponse::Ok()
                .content_type("application/json")
                .body(body)
        }
        Err(_) => HttpResponse::BadGateway().body("upstream error"),
    }
}

#[web::get("/proxy-slow")]
async fn proxy_slow(state: web::types::State<Arc<AppState>>) -> HttpResponse {
    match state
        .client
        .get(&state.slow_url)
        .timeout(Duration::from_millis(150))
        .send()
        .await
    {
        Ok(resp) => {
            let body = resp.bytes().await.unwrap_or_default().to_vec();
            HttpResponse::Ok()
                .content_type("application/json")
                .body(body)
        }
        Err(_) => HttpResponse::GatewayTimeout().body("upstream timeout"),
    }
}

#[web::get("/events")]
async fn events() -> HttpResponse {
    HttpResponse::Ok()
        .content_type("text/event-stream")
        .header("Cache-Control", "no-cache")
        .body("retry: 1250\nid: 1\nevent: board\ndata: 1\n\n")
}

#[ntex::main]
async fn main() -> std::io::Result<()> {
    let args: Vec<String> = std::env::args().collect();
    let get_arg = |name: &str, dflt: &str| -> String {
        args.iter()
            .position(|a| a == name)
            .and_then(|i| args.get(i + 1))
            .cloned()
            .unwrap_or_else(|| dflt.to_string())
    };
    let host = get_arg("--host", "0.0.0.0");
    let port: u16 = get_arg("--port", "18083").parse().unwrap_or(18083);
    let workers: usize = get_arg("--workers", "1").parse().unwrap_or(1);
    let db_path = get_arg("--db", "/tmp/ntex_bench.sqlite3");
    let up_port: u16 = get_arg("--upstream-port", "18099").parse().unwrap_or(18099);

    let conn = Connection::open(&db_path).expect("sqlite open");
    conn.execute_batch(
        "PRAGMA journal_mode=WAL; PRAGMA busy_timeout=500;
         CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL);",
    )
    .expect("sqlite init");
    let cnt: i64 = conn
        .query_row("SELECT COUNT(*) FROM notes", [], |r| r.get(0))
        .unwrap_or(0);
    if cnt == 0 {
        for i in 1..=10 {
            let _ = conn.execute(
                "INSERT INTO notes (title, body) VALUES (?1, ?2)",
                (
                    format!("Note {}", i),
                    format!("Benchmark field observation number {}.", i),
                ),
            );
        }
    }

    let expected_auth = format!(
        "Basic {}",
        base64::engine::general_purpose::STANDARD.encode("bench:bench-secret-pass")
    );
    let client = reqwest::Client::builder()
        .pool_max_idle_per_host(128)
        .build()
        .expect("reqwest client");

    let state = Arc::new(AppState {
        db: Mutex::new(conn),
        expected_auth,
        fast_url: format!("http://127.0.0.1:{}/fast", up_port),
        slow_url: format!("http://127.0.0.1:{}/slow?ms=600", up_port),
        client,
    });

    HttpServer::new(move || {
        App::new()
            .state(state.clone())
            .service(health)
            .service(plaintext)
            .service(validate)
            .service(notes)
            .service(ssr)
            .service(proxy)
            .service(proxy_slow)
            .service(events)
    })
    .workers(workers)
    .bind((host.as_str(), port))?
    .run()
    .await
}
