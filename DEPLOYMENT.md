# Edvin Production Build & Linux Reverse-Proxy Deployment Guide

This guide covers scaffolding, testing, building, and deploying Edvin (API-only or Edvin + `vid` fullstack) applications on Linux.

## 1. Scaffolding & Local Workflows (`edvin-cli`)

Build the dedicated scaffolding/workflow CLI (keeping the `edvin` server binary strictly serve-only):

```bash
edva build -o edvin-cli src/edvin_cli.dva
```

Scaffold a new project:

```bash
# API-only service (zero vid dependency)
./edvin-cli new my_api --template api --edvin-path ../edvin

# Fullstack Edvin + vid SSR/Wasm application
./edvin-cli new my_app --template fullstack --edvin-path ../edvin --vid-path ../vid

# Use Git URLs instead of local path dependencies
./edvin-cli new my_api --template api --git
```

Run tests, development builds, and release builds:

```bash
./edvin-cli test my_api             # Socket-free app tests (+ Wasm typecheck for fullstack)
./edvin-cli dev my_api              # Compile templates/Wasm (if present), build, and run
./edvin-cli build my_api --release  # Optimized production build
```

> **Live reload (`--watch`)**: `edvin-cli dev --watch` delegates to `vid watch` (`DVA-49`) when installed on `PATH` instead of running a duplicate watcher.

## 2. Socket-Free Application Testing (`edvin::test_client`)

Write fast, deterministic integration tests without binding any TCP port or opening `io_uring` rings:

```dva
a = app::build_app("127.0.0.1", 0)
tc = edvin::test_client(a)
res = edvin::test_post_json(tc, "/api/v1/items", "{\"name\":\"widget\",\"quantity\":5}")
test::check(res.status == 201, "expected 201 Created")
```

`edvin::test_client` executes requests through Edvin's real HTTP/1.1 `parser` -> `router` -> `middleware` -> `contract` validator -> handler -> `serializer` in memory. Use `edvin::test_dispatch_raw(tc, raw_http)` to test protocol edge cases (bare LF, malformed headers, etc.).

## 3. Development vs. Production Differences

| Aspect | Development (`edvin-cli dev`) | Production (`edvin-cli build --release`) |
|---|---|---|
| Workers | `EDVIN_WORKERS=1` (single process) | `EDVIN_WORKERS=$(nproc)` (`SO_REUSEPORT` multi-process) |
| Bind address | `127.0.0.1:8080` | `127.0.0.1:8080` behind TLS reverse proxy |
| Trusted proxies | Loopback default | Explicit CIDR list via `with_trusted_proxies` |
| Cookies / CSRF | `secure = <->` on local HTTP | `secure = <+>`, `__Host-` prefix, `with_require_https`, `with_csrf_protection` |
| Error responses | Structured JSON + redacted logs | Structured JSON + redacted logs (`5xx` never leaks `internal_detail`) |
| Metrics | `edvin::server_metrics` / JSON | Scrape `render_prometheus` on internal loopback/metrics port |
| File descriptors | Shell default | `LimitNOFILE=65536` in systemd unit |

## 4. Linux Reverse-Proxy Deployment

Edvin serves HTTP/1.1 on loopback (`127.0.0.1:8080`) behind a TLS-terminating reverse proxy.

### Nginx Example

```nginx
upstream edvin_backend {
    server 127.0.0.1:8080;
    keepalive 64;
}

server {
    listen 443 ssl http2;
    server_name api.example.com;

    ssl_certificate     /etc/letsencrypt/live/api.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/api.example.com/privkey.pem;

    location / {
        proxy_pass http://edvin_backend;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Request-Id $request_id;
        proxy_buffering off;
    }
}
```

### Caddy Example

```caddyfile
api.example.com {
    reverse_proxy 127.0.0.1:8080 {
        header_up X-Forwarded-Proto {scheme}
    }
}
```

### systemd Service Unit

```ini
[Unit]
Description=Edvin Application Service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=edvin
Group=edvin
WorkingDirectory=/srv/my_app
Environment=EDVIN_HOST=127.0.0.1
Environment=EDVIN_PORT=8080
Environment=EDVIN_WORKERS=4
ExecStart=/srv/my_app/my_app
Restart=on-failure
RestartSec=2s
LimitNOFILE=65536
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
```
