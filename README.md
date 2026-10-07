# Edvin

Edvin is a high-performance, asynchronous HTTP/1.1 web server implemented natively
in the [Dva](https://github.com/edva-lang/edva) systems programming language.

It leverages Linux `io_uring` for asynchronous zero-copy network operations, `SO_REUSEPORT`
for per-core kernel load distribution, and Linux `openat2` with `RESOLVE_BENEATH` for
provably sandboxed static file resolution.

## Architecture

- **Throughput & Concurrency**: Multi-worker shared-nothing architecture. Each worker
  runs an independent `io_uring` instance and a listening socket configured with
  `SO_REUSEPORT`, bound to the same port. Connections are handled on their owning worker
  with zero cross-worker locks.
- **Bounded Buffer Engine**: Circular ring buffers with linear viewing windows decouple
  streaming network socket reads from protocol parsing and response writes.
- **Bounded HTTP/1.1 Parser**: Non-allocating finite-state parser supporting pipelined requests,
  chunked transfer encoding, and configurable limits for request lines, headers, and bodies.
- **URL Router & Handler Registry**: Deterministic segment router supporting static paths,
  `:name` route captures with automatic percent-decoding, and pre-registered fast and blocking
  handler callbacks.
- **Sandboxed Static Files**: Static files are resolved relative to opened site directory
  descriptors using `openat2` (`SYS_OPENAT2` 437) with `RESOLVE_BENEATH` and
  `RESOLVE_NO_MAGICLINKS`. Path traversal sequences (`..`), embedded NUL bytes, and escaping
  symlinks are rejected before filesystem operations.
- **HTTP Caching & Ranges**: Supports `ETag` and `Last-Modified` validators, `304 Not Modified`
  conditional responses (`If-None-Match`, `If-Modified-Since`), single byte ranges (`206 Partial Content`,
  `416 Range Not Satisfiable`), and `HEAD` requests.
- **Graceful Lifecycle**: Intercepts `SIGINT` and `SIGTERM` to close listeners, drain and
  close active connections, and release ring and directory descriptor resources.

## Quickstart

### Build

Compile the standalone binary using the native `edva` compiler:

```bash
edva build
```

This produces the native binary `./edvin`.

### Run Test Suite

Run all unit, integration, and CLI test suites:

```bash
edva test
```

### Run Server

```bash
# Start server with default config (edvin.ccl)
./edvin

# Start with custom config and 4 worker threads
./edvin -c edvin.ccl -w 4
```

### CLI Options

```
Usage:
  edvin [options] [config_path]

Options:
  -c, --config <path>   Path to configuration file (default: edvin.ccl)
  -w, --workers <count> Number of worker threads (default: 1)
  -v, --version         Display version and exit
  -h, --help            Display this help and exit
```

## Configuration (`edvin.ccl`)

Edvin configurations are written in CCL (Compact Configuration Language):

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

Run the integrated Nushell benchmark driver:

```bash
nu bench/bench.nu
```

Or using Python directly:

```bash
./edvin -c edvin.ccl -w 4 &
python3 bench/load_test.py 8080
```

### Sample Results

- **Throughput**: ~38,000+ requests/sec (single host loopback, 4 workers)
- **Latency**: p50: ~2.3 ms, p99: ~3.3 ms
- **Concurrency**: Verified 10,000 concurrent idle/active connections held with 0 connection drops.
