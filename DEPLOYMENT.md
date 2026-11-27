# Edvin Deployment Matrix & Transport Guide (`DVA-93`)

## Supported Deployment Matrix

| Capability | Target / Mode | Status | Notes |
| --- | --- | --- | --- |
| **Primary I/O backend** | Linux 5.1+ `io_uring` (`io_backend = "uring"` / `"auto"`) | **Supported (default)** | Zero-copy submission/completion rings, `SO_REUSEPORT` multi-worker processes. |
| **Portable readiness backend** | Linux `epoll(7)` (`io_backend = "epoll"` / `"auto"` fallback) | **Supported** | Automatic fallback when `io_uring_setup` is blocked (containers, seccomp, older kernels). Decouples worker scheduling from `io_uring` via `src/io_backend.dva`. |
| **Next platform backend** | macOS / FreeBSD `kqueue(2)` | **Selected next** | Chosen for local macOS developer workflows and BSD deployments; plugs directly into `src/io_backend.dva` without modifying `src/worker.dva`. |
| **TLS termination (proxy)** | Reverse proxy (Nginx, Caddy, HAProxy) + `with_trusted_proxies` | **Supported (recommended for edge)** | Zero TLS library dependency in the Edvin binary. |
| **Direct TLS 1.2 / 1.3** | `@edvin/tls` (OpenSSL 3 `libssl` / `libcrypto` memory BIOs) | **Supported (opt-in)** | No custom cryptography. Runs identically over `io_uring` and `epoll` with configurable `handshake_timeout_sec` and clean session teardown on cancellation/shutdown. |
| **HTTP/1.1 + WebSocket + SSE** | Cleartext & TLS | **Supported** | Bounded keep-alive, chunked streaming uploads/responses, per-worker outbound HTTP/1.1 keep-alive pool (`DVA-130`). |
| **HTTP/2 (`h2c` / `h2`)** | RFC 9113 + RFC 7541 HPACK (`src/h2.dva`) | **Supported** | Cleartext prior-knowledge (`h2c`) and TLS ALPN (`h2`), bounded `MAX_CONCURRENT_STREAMS`, connection & stream flow-control windows, `SETTINGS`/`PING`/`RST_STREAM`/`GOAWAY`. |
| **HTTP/3 (QUIC)** | UDP + QUIC | **Deferred** | Deferred to a separately justified follow-up once direct TLS + HTTP/2 deployment demand is established. |

---

## Independent Delivery & Usage

### 1. Selecting the I/O Backend
```edva
a = edvin::app("0.0.0.0", 8080)
   $> edvin::with_io_backend("auto")   // "auto" (default), "uring", or "epoll"
```
- `"auto"` tries `io_uring` first and transparently falls back to `epoll` if `io_uring_setup` is unavailable.
- `"epoll"` forces the readiness backend (useful in restricted container profiles and CI).

### 2. Enabling Direct TLS (OpenSSL 3)
Direct TLS lives in `@edvin/tls` (`src/tls.dva`) behind `config::TlsHooks` so applications that do not enable direct TLS never link `libssl` or `libcrypto`:

```edva
#use @edvin
#use @edvin/tls

tcfg = tls::tls_config("/etc/certs/fullchain.pem", "/etc/certs/privkey.pem")
   $> tls::with_handshake_timeout(5)

app = edvin::app("0.0.0.0", 8443)
   $> edvin::get("/health", health_h)
   $> tls::with_tls(tcfg)
```

### 3. HTTP/2 (`h2c` & `h2`)
- **Prior-knowledge `h2c`** is detected automatically on connections starting with the 24-byte RFC 9113 client preface (`PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n`).
- **Over TLS (`h2`)**, connections negotiating ALPN `"h2"` route directly into `step_h2`.
- Streams are bounded by `MAX_CONCURRENT_STREAMS` (excess streams are rejected with `RST_STREAM(REFUSED_STREAM)`) and enforce connection/stream flow-control windows (`FLOW_CONTROL_ERROR` on overflow, automatic `WINDOW_UPDATE` replenishment).

---

## Verification Matrix

| Suite | Command | Coverage |
| --- | --- | --- |
| Core + HTTP/2 + I/O backends + TLS | `LIBRARY_PATH="$(nix eval --raw nixpkgs#sqlite.out)/lib:$(nix eval --raw nixpkgs#openssl.out)/lib" LD_LIBRARY_PATH="$LIBRARY_PATH" edva test` | All 22 test files including `test_io_backend.dva` (`uring`, `epoll`, `auto`), `test_h2.dva` (RFC 9113 conformance + live `curl --http2-prior-knowledge`), and `test_tls.dva` (OpenSSL 3 HTTPS + handshake timeout over both backends). |
