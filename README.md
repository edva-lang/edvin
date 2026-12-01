# Edvin

Edvin is a high-performance, asynchronous HTTP/1.1 web server and native web framework
implemented in the [Edva](https://github.com/edva-lang/edva) systems programming language.

It uses Linux `io_uring` for asynchronous socket operations, `SO_REUSEPORT`
for distributing connections across listeners, and Linux `openat2` with `RESOLVE_BENEATH` for
provably sandboxed static file resolution. Applications can use Edvin programmatically as a library
via `#use @edvin` or run it as a standalone configuration-driven server (`edvin.ccl`).

## Architecture

- **Worker State**: Each worker owns an independent `io_uring` instance, connection
  table, and `SO_REUSEPORT` listener. The standalone server runs one worker per process, supervised by a parent
  process when `-w` exceeds one. Workers execute in parallel on available cores.
- **Connection Lifecycle**: Constant-time lookup through reusable slots and
  generation-tagged completion IDs. Closing connections retain their descriptors
  and buffers until queued and in-flight socket operations have completed.
- **Bounded Buffer Engine**: Circular ring buffers with linear viewing windows decouple
  streaming network socket reads from protocol parsing and response writes.
- **Bounded HTTP/1.1 Parser**: Incremental finite-state parser supporting pipelined requests,
  chunked transfer encoding, and configurable limits for request lines, headers, and bodies.
- **URL Router & Handler Registry**: Deterministic segment router supporting static paths,
  `:name` route captures with automatic percent-decoding, and pre-registered fast and blocking
  handler callbacks.
- **Ergonomic Web Framework API (`@edvin` & `@vid/browser`)**: Fluent programmatic route builder (`get`, `post`, `put`,
  `delete`, `patch`, `ws`), typed request extractors (`param_int`, `query`, `header`, `bearer_token`,
  `cookie`, `signed_cookie`, `encrypted_cookie`, `decode_json`, `json_body`, `form_body`) with `--!` error short-circuiting,
  RFC 6455 WebSockets (`ws`, `upgrade_websocket`, `ws_encode_text`, `ws_decode_frame`), dynamic PNG/QOI image responses
  (`ok_png`, `ok_qoi` via `std/img`), composable middleware (`with_cors`, `with_security_headers`, `with_bearer_auth`,
  `with_bearer_token`, `with_hmac_sha256`), single-pass HTML escaping & document shell (`escape_html`, `html_page`,
  `ok_html`, `ok_html_file`), `.vid` templating via `@vid/web`, and a client-side
  **WebAssembly 2D Canvas / WebSocket bridge** (`#use dom` + `#use @vid/browser` + `vid::loader_script`).
- **Sandboxed Static Files**: Static files are resolved relative to opened site directory
  descriptors using `openat2` (`SYS_OPENAT2` 437) with `RESOLVE_BENEATH` and
  `RESOLVE_NO_MAGICLINKS`. Path traversal sequences (`..`), embedded NUL bytes, and escaping
  symlinks are rejected before filesystem operations.
- **HTTP Caching & Ranges**: Supports `ETag` and `Last-Modified` validators, `304 Not Modified`
  conditional responses (`If-None-Match`, `If-Modified-Since`), single byte ranges (`206 Partial Content`,
  `416 Range Not Satisfiable`), and `HEAD` requests.
- **Static Metadata Cache**: Each worker uses 256 fixed slots (1.13 MiB) to reuse
  ETag, Last-Modified, and MIME formatting. Every request still uses `openat2` and
  `fstat`; identity, size, and nanosecond modification/change times validate each hit.
  Entries own their storage independently of request arenas and retain no file descriptors.
- **Graceful Lifecycle**: Intercepts `SIGINT` and `SIGTERM` to close listeners, drain and
  close active connections, and release ring and directory descriptor resources.

## Web Framework Quickstart (`#use @edvin`)

Create a new Edva package and add `edvin` as a dependency:

```bash
edva pkg init my_app
edva pkg add edvin --path ../edvin my_app
```

Write `my_app/src/main.dva`:

```dva
#use(import) @edvin

get_user: RequestContext => < Response | HttpError >
get_user = ctx =>
   uid = param_int(ctx, "id")--!
   lang = query_opt(ctx, "lang") |_| "en"
   body = """
      {
         "id": ${uid},
         "lang": "${lang}"
      }
      """
   <+ ok_json(body) ->

a = app("0.0.0.0", 8080)
get(a, "/users/:id", (with_security_headers, with_cors("*"), get_user))
serve(a, 2)
```

Build and run:

```bash
edva pkg build my_app
./my_app/my_app
```

For full documentation on extractors, JSON/form bodies, responses, signed/encrypted cookies, middleware, WebSockets, dynamic PNG/QOI images (`std/img`), persistent key-value storage (`std/kv`), `@vid/web` HTML templating, and client-side WebAssembly frontends (`@vid/browser` + `vid::loader_script`), see the [Web Application Development Guide](WEBAPP_DEVELOPMENT.md) and the runnable [WebSocket Demo (`examples/websocket_demo.dva`)](examples/websocket_demo.dva).

## Request/Task Ownership, Cancellation-Safe Lifetimes & Suspendable Outbound I/O

Edvin defines explicit ownership and cancellation rules (`DVA-84` / `DVA-85`) so handlers can suspend across nonblocking outbound HTTP/1.1 operations on the worker's `io_uring` loop without head-of-line blocking, stale memory access, or leaked arenas:

### 1. Request Buffer vs. Task Arena Ownership (`detach_request`)
- **`RequestContext` (Borrowed Request Window)**: During initial synchronous handler invocation, `ctx.raw_buf` and `ctx.head.headers` (`HeaderSpans`) borrow directly from the connection's circular `RingBuf`.
- **`OwnedRequest` (`detach_request(ctx)`)**: Any state that must outlive the initial synchronous turn (across `TaskStep(AwaitHttp, ...)` suspension points or isolated `BlockingHandler` execution) is transferred via `detach_request(ctx)`. `detach_request` deep-copies the request path, query, raw target, route parameters, extracted headers (`owned_header_opt`, `owned_param_opt`), and body into `c.req_arena` and clears `head.headers` (`HeaderSpans()`) so borrowed `RingBuf` offsets cannot escape or be indexed after `RingBuf` compaction.
- **Drain-Before-Release Arena Invariant**: A connection's `req_arena` and slot in `ConnTable` are never rewound, released, or reused while **either** client socket operations (`c.pending_ops > 0`) **or** outbound I/O operations (`c.outbound_pending_ops > 0`) remain in flight in the kernel.
- **Monotonic Task Generation & Single Cleanup**: Every task dispatch, keep-alive reset, slot reuse, timeout, or disconnect advances `c.task_gen` and transitions `c.task_state` (`Idle`, `Active`, `Suspended`, `Cancelling`, `Completed`). Late completions from cancelled or timed-out outbound operations are deterministically rejected via `conn_verify_outbound_completion(c, expected_gen)`. Optional task cleanup callbacks (`task_await_http_with_cleanup`) are guaranteed to run **at most once** per task lifecycle.

### 2. Suspendable Handlers (`TaskStep`) Without Language Syntax Changes
Explicit state-machine steps (`TaskStep`: `Done(Response)` | `AwaitHttp(AwaitHttpSpec)`) compose directly with existing `FastHandler`, `AppHandler`, and `BlockingHandler` routes without requiring coroutine/async language syntax:
- Each suspension point is an explicit function continuation `OutboundOutcome => TaskStep` allocated in `c.req_arena`.
- Returning `task_await_http(req, next)` from a `next` continuation chains arbitrarily many sequential outbound HTTP/1.1 calls per client request on the worker's `io_uring` ring (`OP_OUTBOUND_CONNECT_TAG`, `OP_OUTBOUND_SEND_TAG`, `OP_OUTBOUND_RECV_TAG`) while unrelated requests on the same worker continue progressing.
- Concurrent suspended outbound tasks per worker are bounded by `w.max_outbound_tasks` (default `64`, returning `503 Service Unavailable` when full), and per-hop deadlines (`with_outbound_timeout(req, ms)`) resume the handler with `OutboundOutcome(Timeout)` when an upstream stalls.

```dva
#use(import) @edvin

fetch_profile: RequestContext => TaskStep
fetch_profile = ctx =>
   owned = detach_request(ctx)
   uid = owned_param_opt(owned, "id") |_| "0"
   req1 = outbound_get("127.0.0.1", 9001, "/auth/${uid}")
      $> with_outbound_timeout(1500)
   task_await_http(req1,
      [Response r1]
         req2 = outbound_post("127.0.0.1", 9002, "/enrich", "application/json", "{\"uid\":\"${uid}\"}")
         task_await_http(req2,
            [Response r2] task_done(ok_json("{\"status\":\"ok\"}"))
            [Timeout]     task_done(with_status(ok_text("Upstream enrich timeout"), 504))
            |             task_done(with_status(ok_text("Upstream enrich error"), 502))
         )
      [Timeout] task_done(with_status(ok_text("Upstream auth timeout"), 504))
      |         task_done(with_status(ok_text("Upstream auth error"), 502))
   )

a = app("127.0.0.1", 8080)
get_task(a, "/profile/:id", fetch_profile)
```

## PostgreSQL & SQLite Integration, Bounded Pooling & Transactions (`db` & `edvin`)

Edvin integrates with the standalone **`db` package (`../db`)** (`DVA-87`) to provide parameterized queries, compile-time typed row decoding (`db::decode_rows`), bounded connection pooling, schema migrations, and transaction lifecycle management for **PostgreSQL** and **SQLite**:

### 1. Nonblocking PostgreSQL Queries & Transactions (`task_await_pg_query` / `task_await_pg_tx`)
- **Pure-Edva PostgreSQL v3 Wire Protocol (`db::pg`)**: Drives nonblocking connections directly on the worker's `io_uring` event loop (`OP_OUTBOUND_CONNECT_TAG`, `OP_OUTBOUND_SEND_TAG`, `OP_OUTBOUND_RECV_TAG`) using the Extended Query protocol (`Parse` / `Bind` / `Describe` / `Execute` / `Close` / `Sync`) with out-of-line `$1..$N` parameter binding, SCRAM-SHA-256 / MD5 / cleartext authentication, and a per-connection LRU prepared statement cache.
- **Bounded Connection Pooling (`db::PgPool`)**: Enforces `max_conns`, `max_waiters`, `acquire_timeout_ms`, and `idle_timeout_ms`. When all `max_conns` slots are leased, up to `max_waiters` requests queue in FIFO order on the worker loop; requests beyond `max_conns + max_waiters` fail immediately with `PoolExhausted` (`503 Service Unavailable` via `edvin::db_error_to_response`). Released slots are handed off directly to the next queued FIFO waiter.
- **Automatic Transaction Rollback & Fault Recovery (`task_await_pg_tx`)**: Multi-step nonblocking transactions (`pg_tx_query`, `pg_tx_commit`, `pg_tx_rollback`) execute inside `BEGIN` ... `COMMIT` on a single leased pool connection. If any step returns a query error, times out (`504 Gateway Timeout`), or the client abruptly disconnects (`conn_cancel_task`), Edvin automatically issues `ROLLBACK` (or evicts and closes the socket if mid-wire) before returning the slot to the pool. Broken idle connections transparently reconnect once on retry.

### 2. Isolated SQLite Execution (`db::sqlite` + `BlockingHandler`)
- **WAL & Single-Writer Concurrency**: `db::sqlite_open` configures `PRAGMA journal_mode = WAL; PRAGMA foreign_keys = ON;` and `sqlite3_busy_timeout` (default `5000ms`), with `?1..?N` parameter binding and a per-connection LRU `sqlite3_stmt*` cache.
- **Worker Event-Loop Isolation**: Blocking SQLite disk I/O runs inside Edvin's isolated `BlockingHandler` routes (`get_blocking`, `post_blocking`) with `db::sqlite_tx` / `db::sqlite_with_tx` (`BEGIN IMMEDIATE` ... `COMMIT` / `ROLLBACK`), ensuring unrelated fast HTTP routes on the `io_uring` worker loop never stall on disk I/O.

### 3. Schema Migrations (`db::migrate`)
- Supports both in-memory `db::Migrations` and directory-based `NNNN_name.sql` files (`db::load_migrations_dir`) tracked in `_edva_migrations` with transactional execution and SHA-256 checksum verification (`db::pg_pool_migrate`, `db::sqlite_migrate`).

## Streaming Backpressure, Overload Admission & Protocol Hardening (`DVA-88`)

- **Bounded Streaming Uploads (`post_upload` / `put_upload` / `mode = stream`)**: Upload handlers run at `HeadReady` and return a `BodyConsumer` (`on_chunk`, `on_end`), streaming incoming chunks directly from the compacted `RingBuf` in constant memory without buffering the full request body, and supporting immediate header or mid-stream rejection (`Connection: close`).
- **Bounded Streaming Responses & Live Channels (`ok_stream`, `ok_sse_stream`, WebSockets)**: Chunked HTTP/1.1 streams, live SSE feeds (`ok_sse_event_stream`), and RFC 6455 WebSocket channels enforce a per-connection `max_stream_buf` high-water mark (default `64 KiB`), pausing chunk production and incoming WebSocket frame consumption until `io_uring` socket sends drain.
- **Observable Admission Limits & Graceful Drain Deadlines**: Configurable per-worker caps (`max_connections`, `max_blocking_jobs`, `max_outbound_tasks`, `drain_timeout`) emit predictable `503 Service Unavailable` + `Retry-After: 1` responses on pool saturation, expose live counters via `edvin::server_stats(srv)` (`ServerStats`), and enforce bounded graceful drain (`edvin::server_drain`) so stalled clients or upstream dependencies cannot block shutdown.
- **RFC 9112 Protocol Hardening & Trusted Proxy / CSRF Boundaries**: Rejects bare `LF`, embedded `CR`, `obs-fold`, header-colon whitespace, conflicting/duplicate `Content-Length` / `Transfer-Encoding` / `Host` headers, and forbidden chunk trailers (verified by differential coverage-guided `test::fuzz_opts`). Provides right-to-left CIDR trusted proxy resolution (`client_ip`, `client_proto`, `is_https`, `with_require_https`) and layered Fetch Metadata (`Sec-Fetch-Site`) + `Origin` + signed double-submit `with_csrf_protection`.

## Unified Endpoint Validation, OpenAPI 3.1.0 & Typed Clients (`DVA-86`)

Edvin's target-neutral `edvin::contract` module (`src/contract.dva`, zero `vid` or `libc` dependencies) provides a single source of truth for typed endpoint validation, OpenAPI 3.1.0 schema generation, and typed `@vid/fetch` + optional TypeScript client bindings:

- **Typed Handler Derivation (`edvin::endpoint` / `edvin::endpoint_with`)**: Registering a route with `(PathT, QueryT, HeaderT, BodyT, OutT)` automatically decodes path captures, query parameters, case-insensitive headers (`_` $\leftrightarrow$ `-`), and JSON request bodies, runs declarative `FieldRules` (`rule_len`, `rule_non_empty`, `rule_int_range`, `rule_float_range`, `rule_items`, `rule_prefix`, `rule_suffix`, `rule_contains`, `rule_one_of`) plus optional cross-field application validators, serializes `OutT` with the documented success status (`200` / `201` / `204`), and returns consistent JSON `ApiError` envelopes (`400` on malformed JSON/query syntax, `422` with structured `issues` on validation failures, plus documented `ContractError` statuses such as `401`/`404`/`409`).
- **Compatible Contract Evolution**: Extra unknown JSON fields are ignored during decoding and omitted `< T | >` optional fields default to `<-->` on both the Edvin server and `@vid/fetch` clients.
- **OpenAPI 3.1.0 & Codegen (`edvin::openapi_json`, `edvin::serve_openapi`, `edvin::generate_vid_client`, `edvin::generate_ts_client`)**: Every registered contract endpoint is recorded in `app.api_spec` so OpenAPI schemas and generated `@vid/fetch` (`fetch::call_contract` / `fetch::call_contract_remote`) or optional TypeScript (`ApiClient`) clients cannot drift from live routes. API-only builds remain completely independent of `vid`.
- **Explicitly Unsupported Schema Constructs (`contract::check_schema_support`)**: Constructs that JSON Schema / OpenAPI 3.1.0 cannot faithfully represent are explicitly reported by `check_schema_support` and annotated with `"x-edva-unsupported"`:
  - Function / closure types (`type::is_fn`),
  - Raw pointers / `Addr` (`type::is_pointer`),
  - Maps with non-`String` keys (`K ^ V` where `K != String`),
  - Unnamed positional tuple fields (`(Int, String)` without field names),
  - Two-sided non-optional ramification types (`< A | B >` where `B != ()`; optional `< T | >` is supported).

## Structured Request Errors, Redacted Logs, Metrics & Tracing (`DVA-89`)

Edvin provides built-in, bounded-overhead observability (`src/observability.dva`):

- **Request ID Propagation (`with_request_id`, `with_observability`, `request_id`, `owned_request_id`)**: Validates incoming `X-Request-Id` headers (`[A-Za-z0-9._-]`, 1–128 chars) or mints a fresh 128-bit random hex ID, echoes `X-Request-Id` on both success and error responses, and automatically injects `X-Request-Id` into suspended outbound `TaskStep(AwaitHttp)` requests on the worker loop.
- **Structured Secret-Safe Errors & Redacted JSON Logs (`AppError`, `error_to_response`, `format_log_json`, `redact_value`, `redact_inline_secrets`)**: Maps application errors consistently to JSON responses without ever leaking `internal_detail` or secrets on `5xx` responses; structured JSON logs automatically redact sensitive keys (`password`, `secret`, `token`, `authorization`, `cookie`, `api_key`, `dsn`, `jwt`, `session`, etc.) and inline `Bearer`/`Basic`/DSN credentials.
- **Bounded-Cardinality Metrics & Worker Aggregation (`edvin::server_metrics`, `snapshot_with_pg_pool`, `render_prometheus`, `render_metrics_json`)**: Fixed-cardinality per-worker counters (zero per-request heap allocations, zero per-URL or per-request-ID label explosion) track status classes (`2xx`/`3xx`/`4xx`/`5xx`), latency histogram buckets (`<=1ms`..`>500ms`), active connections/jobs/tasks, rejections, timeouts, task cancellations, outbound counts/errors, active/capacity arena bytes, and optional `db::PgPool` occupancy. Multi-worker servers aggregate per-worker counters via `observability::snapshot_add` (and multi-process deployments aggregate per-process Prometheus/JSON snapshots at the scraper or parent boundary).
- **Tracing Hooks (`TraceHook`, `SpanRecord`, `TraceEvent`)**: `with_observability` emits `RequestStart`, `RequestEnd`, and `Error` spans carrying the propagated `request_id`, route, status, and duration to user-provided tracing sinks.

## Scaffolding, Dev Workflow & Socket-Free App Tests (`DVA-90`)

- **Dedicated `edvin-cli` Binary (`src/edvin_cli.dva`, `src/scaffold.dva`)**: Keeps the `edvin` server binary strictly serve-only while providing `edvin-cli new <dir> [--template api|fullstack]`, `edvin-cli dev [dir] [--watch]`, `edvin-cli build [dir] [--release]`, and `edvin-cli test [dir]`. API-only projects remain 100% independent of `vid`; `--watch` delegates to `vid watch` (`DVA-49`) when available.
- **Socket-Free Application Test Harness (`edvin::test_client` in `src/testing.dva`)**: Exercises Edvin's full in-memory HTTP/1.1 pipeline (`parser` -> `router` -> `middleware` -> `contract` validation -> handler -> `serializer`) with zero sockets or `io_uring` (`test_get`, `test_post_json`, `test_put_json`, `test_delete`, `test_dispatch_raw`, `test_header_opt`, `test_json_decode`).
- **Deployment Guide**: See [DEPLOYMENT.md](DEPLOYMENT.md) for production builds, Nginx/Caddy/systemd reverse-proxy setup, and development-to-production differences.

## Standalone Server Quickstart

### Build

Compile the standalone binary using the native `edva` compiler:

```bash
edva build
```

This produces the native binary `./edvin`.

### Run Test Suite

Run every test layer (build, native Dva suites, Python integration and
benchmark-tool tests, resource-exhaustion tests, and the long memory soaks), failing on the first failure:

```bash
tests/run_all.sh
```

`edva test` alone runs only the native Dva suites. The allocation-failure tests
require Linux with glibc and a C compiler (`cc`) to build their fault injector.

### Run Server

```bash
# Zero-config static web server (serves current directory '.' on 127.0.0.1:8080 if no edvin.ccl exists)
./edvin

# Serve a specific directory on port 3000 without any config file
./edvin -p 3000 ./public

# Start with custom config and 4 parallel worker processes
./edvin -c edvin.ccl -w 4
```

### CLI Options

```
Usage:
  edvin [options] [root_dir | config.ccl]

Options:
  -r, --root <dir>      Static document root directory (default: .)
  -p, --port <port>     TCP port to listen on (1-65535; default: 8080)
  -b, --bind <addr>     IPv4 bind address (default: 127.0.0.1)
  -w, --workers <count> Number of worker processes (1-256; default: 1)
  -c, --config <path>   Path to configuration file (optional)
  -v, --version         Display version and exit
  -h, --help            Display this help and exit
```

## Configuration (`edvin.ccl`)

Edvin configurations are written in CCL (Categorical Configuration Language):

```ccl
listen =
  address = 127.0.0.1
  port = 8080

limits =
  keep_alive_idle_timeout = 30
  time_to_complete_headers = 10
  body_no_progress_timeout = 30
  max_req_line = 8192
  max_headers_size = 32768
  max_headers_count = 100
  max_body_size = 16777216

sites =
  * =
    root = public
    routes =
      greeting =
        method = GET
        path = /hello/:name
        handler = app::greeting
        mode = fast
      plaintext =
        method = GET
        path = /plaintext
        handler = bench::plaintext
        mode = fast
      json =
        method = GET
        path = /json
        handler = bench::json
        mode = fast
```

#### Virtual Hosts (Multi-Site `edvin.ccl`)

Declare multiple hostnames under `sites =` to serve independent document roots and route tables from a single Edvin instance (evaluated in order; place specific hosts before `*`):

```ccl
sites =
  edva.dev =
    root = /srv/edva-site/public
    routes =
      health =
        method = GET
        path = /health
        handler = app::health
        mode = fast

  api.edva.dev =
    root =
    routes =
      notes =
        method = GET
        path = /v1/notes
        handler = api::list_notes
        mode = fast

  * =
    root = /srv/default/public
```

See [DEPLOYMENT.md](DEPLOYMENT.md) for the full programmatic `config::parse_config` + `process_workers::run` example, direct TLS, HTTP/2, and portable I/O backends.

For full details on all options, thresholds, timeouts, and route configuration, see the [Configuration Guide](CONFIGURATION.md).

## Deployment

Edvin is designed to sit behind a TLS-terminating reverse proxy (e.g. Nginx, HAProxy, Caddy,
or Cloudflare) on loopback (`127.0.0.1` or `[::1]`).

### System Tuning

To achieve 10,000+ concurrent connections, ensure system resource limits are configured:

```bash
# Raise maximum open file descriptors
ulimit -n 65536

# Tune socket listen backlog and local port range
sysctl -w net.core.somaxconn=65535
sysctl -w net.ipv4.ip_local_port_range="1024 65535"
```

When accept encounters descriptor exhaustion or kernel memory pressure, the worker
backs off until the next monotonic-second boundary and continues servicing existing
connections. Failed socket setup closes only that client and continues accepting;
connection-arena allocation failure closes the client and uses the retry delay.
Failure to allocate startup poll storage returns an initialization error.

Interrupted io_uring submissions are retried. EAGAIN and EBUSY receive bounded
retries with a short pause. Other submission errors log a failure and exit the
worker with status 1; in supervised mode this stops the worker pool.
This avoids waiting indefinitely for operations that could not be submitted.

### Nginx Reverse Proxy Example

```nginx
upstream edvin_backend {
    server 127.0.0.1:8080;
    keepalive 256;
}

server {
    listen 443 ssl http2;
    server_name example.com;

    ssl_certificate /etc/ssl/certs/example.com.crt;
    ssl_certificate_key /etc/ssl/private/example.com.key;

    location / {
        proxy_pass http://edvin_backend;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

## Performance & Benchmarks

Run repeated, alternating warm-cache comparisons against nginx:

```bash
python3 bench/nginx_comparison.py --duration 10 --repeats 4 --output bench/runs/current
python3 bench/generate_report.py bench/runs/current/results.json
```

Compare against a saved Edvin binary with `--baseline-bin /path/to/edvin-baseline`.
Use `--max-regression-percent 10` to fail when any workload's median throughput
falls more than 10% below that baseline. Results include binary hashes, host and
toolchain details, exact configurations, raw output, error counts, CPU use, and RSS.

See [bench/README.md](bench/README.md) for validation checks, limitations, and
CPU allocation options, and [bench/BACKLOG.md](bench/BACKLOG.md) for remaining
performance work. [Historical results](bench/RESULTS.md) are not measurements of
the current revision.
