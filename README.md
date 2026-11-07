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
  `with_bearer_token`, `with_hmac_sha256`), a built-in **Pug** HTML template engine (`pug`, `ok_pug`, `pug_with`,
  `pug_json`, `ok_pug_json`, `pug_file`, `ok_pug_file_with`), single-pass HTML escaping, and a client-side
  **WebAssembly 2D Canvas / WebSocket bridge** (`#use dom` + `#use "@vid/browser"` + `vid::loader_script`).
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

For full documentation on extractors, JSON/form bodies, responses, signed/encrypted cookies, middleware, WebSockets, dynamic PNG/QOI images (`std/img`), persistent key-value storage (`std/kv`), Pug/HTML templating, and client-side WebAssembly frontends (`@vid/browser` + `vid::loader_script`), see the [Web Application Development Guide](WEBAPP_DEVELOPMENT.md) and the runnable [WebSocket Demo (`examples/websocket_demo.dva`)](examples/websocket_demo.dva).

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
