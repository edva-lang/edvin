# Edvin Configuration Guide

Edvin is configured using **CCL (Categorical Configuration Language)**, a declarative, indentation-based configuration format that maps directly to structured typed schemas.

The default configuration file is `edvin.ccl` in the current working directory. You can specify a different configuration path using the `-c` or `--config` command-line option:

```bash
./edvin -c /etc/edvin/production.ccl -w 4
```

---

## Configuration Architecture

A valid Edvin configuration contains three main sections:
1. `listen` — Socket binding and network listener settings.
2. `limits` — Security bounds, buffer limits, and connection timeouts.
3. `sites` — Virtual host mapping, document roots, and routing tables.

---

## 1. `listen` Section

The `listen` section controls the TCP socket and network interface that Edvin binds to.

```ccl
listen =
  address = 127.0.0.1
  port = 8080
```

| Option | Type | Default | Description |
|---|---|---|---|
| `address` | String | `127.0.0.1` | The IPv4 dotted-decimal address to bind the listener to. Typically `127.0.0.1` when deployed behind a reverse proxy (e.g., Nginx, HAProxy, Envoy) or `0.0.0.0` for all interfaces. |
| `port` | Integer | `8080` | TCP port number to listen on (`1` to `65535`). Ports `< 1024` require elevated privileges (`CAP_NET_BIND_SERVICE` or root). |

> **Note**: Worker processes automatically utilize `SO_REUSEPORT` and `SO_REUSEADDR` for lock-free parallel accept distribution across kernel socket queues.

---

## 2. `limits` Section

The `limits` section configures resource bounds, denial-of-service protection thresholds, and connection lifecycle deadlines.

```ccl
limits =
  max_req_line = 8192
  max_headers_size = 32768
  max_headers_count = 100
  max_body_size = 16777216
  keep_alive_idle_timeout = 30
  time_to_complete_headers = 10
  body_no_progress_timeout = 30
  blocking_handler_deadline = 30
  requests_per_connection = 100000
```

| Option | Type | Default | Description |
|---|---|---|---|
| `max_req_line` | Integer (bytes) | `8192` (8 KiB) | Maximum allowed length of the HTTP request line (`METHOD /uri HTTP/1.1`). Requests exceeding this limit receive `414 URI Too Long`. |
| `max_headers_size` | Integer (bytes) | `32768` (32 KiB) | Maximum cumulative size permitted for all incoming HTTP request headers combined. Rejects larger headers with `431 Request Header Fields Too Large`. |
| `max_headers_count` | Integer | `100` | Maximum count of distinct request headers allowed per request. Excess headers trigger `431 Request Header Fields Too Large`. |
| `max_body_size` | Integer (bytes) | `16777216` (16 MiB) | Maximum allowed request body size (`Content-Length` or chunked). Requests exceeding this limit are rejected with `413 Payload Too Large`. |
| `keep_alive_idle_timeout` | Integer (seconds) | `30` | Inactivity deadline for idle keep-alive connections waiting for subsequent requests before the connection is closed. |
| `time_to_complete_headers` | Integer (seconds) | `10` | Maximum duration allowed for a client to finish transmitting HTTP headers after establishing a connection (mitigates slowloris attacks). |
| `body_no_progress_timeout` | Integer (seconds) | `30` | Maximum inactivity duration between receiving body chunks during an active request transfer. |
| `blocking_handler_deadline` | Integer (seconds) | `30` | Maximum execution time allowed for handlers running in `blocking` mode. |
| `requests_per_connection` | Integer | `100000` | Maximum number of HTTP requests allowed over a single keep-alive connection before the server terminates the connection with `Connection: close`. |

---

## 3. `sites` Section

The `sites` section defines virtual hosts, document roots for static assets, and dynamic request routes. At least one site must be defined.

A site key specifies the `Host` header to match (e.g. `api.example.com`). The wildcard `*` acts as the default fallback site for unmatched hosts.

```ccl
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

### Site Properties

| Option | Type | Default | Description |
|---|---|---|---|
| `root` | String | `""` | Directory path containing static files to serve. If empty, static file serving is disabled for this site. Relative paths resolve from Edvin's working directory. |
| `routes` | Block | `{}` | Mapping of route names to route definition blocks. |

### Route Properties

Each route block has a unique identifier key (e.g. `greeting`, `plaintext`) and contains the following fields:

| Option | Type | Allowed Values | Description |
|---|---|---|---|
| `method` | String | `GET`, `HEAD`, `POST`, `PUT`, `DELETE`, `OPTIONS`, `PATCH` | HTTP verb matched by this route. |
| `path` | String | `/path` or `/path/:param` | Request URI pattern. Must start with `/`. Segments prefixed with `:` (e.g. `:name`, `:id`) are extracted as named route parameters accessible via `ctx.params`. |
| `handler` | String | Registered handler name | Identifier corresponding to a handler registered in the application handler registry (e.g. `app::greeting`, `bench::plaintext`). Missing or unregistered handlers cause server startup failure. |
| `mode` | String | `fast`, `blocking` | Execution model for this route (default: `fast`):<br>• `fast`: Nonblocking, zero-copy handler executed synchronously on the worker's `io_uring` event loop.<br>• `blocking`: Offloaded execution for handlers that perform synchronous I/O or heavy computation. |

Blocking callbacks run in isolated subprocesses, with at most 32 outstanding
jobs per worker context. Saturation returns `503`; a failed callback or a response
larger than 16 MiB returns `500`. The configured `blocking_handler_deadline`
terminates overdue jobs and closes their client connections. Shutdown cancels
and reaps outstanding jobs.

Callbacks receive a snapshot of request and captured state. Changes to captured
memory do not propagate back to the server. Only standard input/output/error
are inherited; callbacks must open their own external resources. Blocking
callbacks currently return byte or empty responses; file/stream responses return
`501`. Fast callbacks still run directly on the event loop.


---

## Static File Serving Behavior

When a request does not match an explicit dynamic route in `routes`, Edvin resolves the request against the site's `root` directory:

1. **Security & Path Traversal Prevention**:
   - Paths are verified to reject relative directory escapes (`..`), control characters, and null bytes (`\0`).
   - Sockets and directories resolve using Linux `openat2` with the `RESOLVE_BENEATH` and `RESOLVE_NO_MAGICLINKS` kernel flags. Requests attempting to escape the document root are immediately rejected with `404 Not Found`.

2. **Directory Index**:
   - If the resolved path is a directory, Edvin automatically searches for and serves `index.html` within that directory.

3. **HTTP Caching**:
   - Computes ETags from device/inode identity, size, and nanosecond modification/change timestamps. Treat the returned value as opaque.
   - Generates UTC `Last-Modified` timestamps, including dates before 1970. Timestamps outside four-digit calendar years omit this header.
   - Evaluates `If-None-Match` (including weak tags, lists, and `*`) before `If-Modified-Since`. When an ETag condition is present, the date condition is ignored. Date conditions accept the standard and legacy HTTP date formats. Matches return `304 Not Modified` with no body.

4. **Range Requests**:
   - Supports `Range: bytes=start-end`, open-ended (`start-`), and suffix (`-N`) ranges with `206 Partial Content` and `Content-Range` headers.
   - Rejects out-of-bounds ranges with `416 Range Not Satisfiable`. Malformed fields and unsupported multiple ranges are ignored and receive the full response. Oversized numeric fields never wrap: large ends/suffixes clamp to the representation, and large starts are unsatisfiable.
   - Applies `Range` only when `If-Range` is absent or matches the current strong ETag or exact modification date. A weak, invalid, or nonmatching `If-Range` returns the full `200` response.

5. **Kernel Zero-Copy Acceleration**:
   - Small static files (`<= 4 KiB`) are served directly from buffered storage.
   - Files larger than `4 KiB` stream directly from kernel page cache to the nonblocking socket descriptor via Linux `sendfile`, bypassing userspace copy buffers entirely.

---

## CLI Options

Command-line parameters override or augment configuration settings, or run `edvin` as a zero-configuration static file server when no config file is used:

```text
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

---

## Complete Production Example

Below is a production-ready `edvin.ccl` demonstrating virtual hosting, custom limits, and static asset delivery:

```ccl
listen =
  address = 127.0.0.1
  port = 8080

limits =
  # Request parsing thresholds
  max_req_line = 8192
  max_headers_size = 32768
  max_headers_count = 100
  max_body_size = 16777216

  # Connection timeouts
  keep_alive_idle_timeout = 60
  time_to_complete_headers = 10
  body_no_progress_timeout = 30
  blocking_handler_deadline = 30

  # Connection reuse
  requests_per_connection = 100000

sites =
  api.local =
    root = ""
    routes =
      json_status =
        method = GET
        path = /api/v1/status
        handler = bench::json
        mode = fast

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
```


## Parallel Workers

`edvin -w N` runs N independent worker processes (1–256). For N greater than
one, a supervisor starts every worker and waits for all listeners/rings to be
ready before releasing the startup barrier. Each worker owns its connection
state and `io_uring`; `SO_REUSEPORT` distributes new connections. Existing
keep-alive connections stay with their assigned worker.

SIGINT/SIGTERM sent to the supervisor stops and reaps the entire pool. Startup
failure or an unexpected worker exit stops the pool and returns a nonzero exit
status; workers are not silently respawned. The supervisor allows five seconds
for shutdown before killing an unresponsive worker. Workers stop if the
supervisor dies, and blocking callbacks are killed if their worker dies.

A single worker runs in the original process. The embedded `server_new` /
`server_step` API remains a manually driven, sequential set of worker contexts;
the standalone supervisor is implemented separately in `process_workers.dva`.
Application memory and handler state are private to each process. Cross-worker
state must use an external service or explicit IPC. Process-tree RSS includes
shared pages in each process; use PSS when measuring physical memory usage.
