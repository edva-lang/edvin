# Edvin

Edvin is a high-performance, asynchronous HTTP/1.1 web server implemented natively
in the [Dva](https://github.com/edva-lang/edva) systems programming language.

It uses Linux `io_uring` for asynchronous socket operations, `SO_REUSEPORT`
for distributing connections across listeners, and Linux `openat2` with `RESOLVE_BENEATH` for
provably sandboxed static file resolution.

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

# Start with custom config and 4 parallel worker processes
./edvin -c edvin.ccl -w 4
```

### CLI Options

```
Usage:
  edvin [options] [config_path]

Options:
  -c, --config <path>   Path to configuration file (default: edvin.ccl)
  -w, --workers <count> Number of worker processes (1–256; default: 1)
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

Run a validated request/churn check against an isolated server:

```bash
python3 bench/run.py -- --requests 20000 --per-connection 1
python3 bench/run.py -- --warmup 3 --duration 30
```

Use `wrk` for throughput measurements:

```bash
python3 bench/run.py --wrk --keep-alive-requests 100000 -- -t2 -c100 -d10s --latency
```

To run the automated side-by-side benchmark comparison against Nginx:

```bash
python3 bench/nginx_comparison.py --duration 10
```

### Benchmark Summary (vs. Nginx 1.30.5)

Direct HTTP/1.1 loopback benchmarks conducted on Linux 6.18 (x86_64, Intel Core i5-5350U @ 1.80GHz, 2 cores / 4 threads) with matching configurations (access logging disabled, 100k keepalive limit, identical response payloads):

| Workload | Concurrency | Workers | Edvin 0.1.0 | Nginx 1.30.5 | Delta |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Plaintext (latency)** | 1 | 1 | **30,946 req/s** (27 µs p50) | 28,382 req/s (31 µs p50) | **+9.0%** (lower latency) |
| **Plaintext** | 100 | 1 | **106,752 req/s** (826 µs p50) | 75,934 req/s (1.25 ms p50) | **+40.6%** |
| **Plaintext (peak)** | 100 | 2 | **146,966 req/s** (511 µs p50) | 116,936 req/s (745 µs p50) | **+25.7%** |
| **JSON** | 100 | 2 | **145,922 req/s** (506 µs p50) | 116,358 req/s (801 µs p50) | **+25.4%** |
| **Static index.html (225B)** | 100 | 4 | **89,741 req/s** (0.94 ms p50) | 72,308 req/s (1.24 ms p50) | **+24.1%** |
| **Static small.txt (1KB)** | 100 | 4 | **84,367 req/s** (0.99 ms p50) | 65,673 req/s (1.30 ms p50) | **+28.5%** |
| **Static medium.txt (64KB)** | 100 | 4 | **40,246 req/s** (1.67 ms p50, 6.7ms p99) | 40,259 req/s (1.82 ms p50, 34.5ms p99) | Parity (5.1x lower p99 latency via kernel `sendfile`) |
| **Sustained Soak (30s)** | 100 | 4 | **141,378 req/s** (4.24M reqs, 0 err) | 127,397 req/s (3.82M reqs, 0 err) | **+11.0%** |

See [PERFORMANCE_PLAN.md](PERFORMANCE_PLAN.md) for full implementation details and [bench/RESULTS.md](bench/RESULTS.md) for detailed latency percentiles, error rates, and analysis.
