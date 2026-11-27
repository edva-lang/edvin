# DVA-92 Realistic Framework Benchmarks (`edvin` vs Elysia, Atreugo, ntex)

Generated: `2026-11-27T10:03:14Z` on `sholl` (`Intel Core i5-10600KF`, 6 cores / 12 threads) with separate LAN load host `xigu.local` (`192.168.22.202` → `192.168.1.71`, `0.36 ms` LAN RTT).

## Test Configuration & Pinned Toolchains

| Parameter | Value |
| --- | --- |
| **Server CPU pinning** | `taskset -c 0-3` (4 logical CPUs) |
| **Load generator CPU pinning** | `taskset -c 6-11` (6 logical CPUs) or remote `xigu.local` (4 cores, LAN) |
| **Upstream stub CPU pinning** | `taskset -c 4-5` (`loadgen --upstream 18099`) |
| **Concurrency / Warmup / Duration** | `c=32`, `0.6s` warmup, `2.5s` measured per workload |
| **Run order** | `edvin` → `elysia` → `atreugo` → `ntex` |
| **Payload verification** | Every workload verifies HTTP status (`200`, `401`, `422`) and expected body content before recording |
| **Edva / Edvin** | `edva 1.6.3+40ae953-dirty` (`-O2`, `@vid` compiled SSR, `io_uring`, SQLite WAL) |
| **Elysia (Bun)** | `bun 1.4.4`, `elysia 1.2.25`, `bun:sqlite` WAL |
| **Atreugo (Go)** | `go 1.26.10`, `atreugo v11.13.2`, `modernc.org/sqlite` WAL |
| **ntex (Rust)** | `rustc 1.99.0`, `ntex 2.18.0`, `rusqlite 0.32` (bundled) WAL, `reqwest 0.12` |

Raw JSON: [results/latest.json](results/latest.json) · Reproducible Nushell runner: [run.nu](run.nu)

---

## 1. Warmed Steady-State Throughput & Latency (1 Worker, `c=32`)

| Workload | Edvin (Edva) | Elysia (Bun) | Atreugo (Go) | ntex (Rust) |
| --- | ---: | ---: | ---: | ---: |
| **`plaintext`** (`GET /plaintext`) | **139,180 rps** (`0.213 / 0.547 ms`) | 79,472 rps (`0.376 / 0.852 ms`) | 93,539 rps (`0.325 / 0.777 ms`) | 120,722 rps (`0.253 / 0.615 ms`) |
| **`json_valid`** (`POST /api/validate`, 200) | **120,926 rps** (`0.243 / 0.616 ms`) | 60,673 rps (`0.507 / 1.102 ms`) | 65,690 rps (`0.469 / 1.027 ms`) | 97,184 rps (`0.314 / 0.663 ms`) |
| **`json_422`** (`POST /api/validate`, 422) | **113,905 rps** (`0.259 / 0.630 ms`) | 57,805 rps (`0.533 / 1.157 ms`) | 65,068 rps (`0.475 / 1.045 ms`) | 99,446 rps (`0.306 / 0.663 ms`) |
| **`streaming_sse`** (`GET /events`) | **135,999 rps** (`0.217 / 0.580 ms`) | 73,076 rps (`0.418 / 0.915 ms`) | 89,045 rps (`0.342 / 0.809 ms`) | 116,245 rps (`0.263 / 0.639 ms`) |
| **`outbound_http`** (`GET /proxy`) | **60,223 rps** (`0.400 / 4.566 ms`) | 54,640 rps (`0.531 / 1.355 ms`) | 26,442 rps (`1.125 / 2.424 ms`) | 37,486 rps (`0.865 / 1.039 ms`) |
| **`auth_sql`** (`GET /api/notes`, Basic + SQLite) | 59,088 rps (`0.527 / 0.744 ms`) | 47,777 rps (`0.647 / 1.376 ms`) | 20,531 rps (`1.536 / 3.284 ms`) | **69,362 rps** (`0.457 / 0.766 ms`) |
| **`ssr`** (`GET /ssr`, SQLite + HTML) | **66,648 rps** (`0.467 / 0.714 ms`) | 40,411 rps (`0.768 / 1.632 ms`) | 14,661 rps (`2.184 / 4.432 ms`) | 61,030 rps (`0.514 / 0.824 ms`) |
| **Error rate** | `0.00%` | `0.00%` | `0.00%` | `0.00%` |

*(Latencies shown as `p50 / p99 ms`. Edvin updated after `DVA-127`, `DVA-128`, `DVA-129`, and `DVA-130` outbound keep-alive pool.)*

---

## 2. Worker Scaling (1 / 2 / 4 Workers) & Memory

| Framework | `plaintext` 1w → 2w → 4w (rps) | `auth_sql` 1w → 2w → 4w (rps) | Peak RSS 1w → 4w |
| --- | --- | --- | --- |
| **Edvin** | **138,715 → 195,508 → 198,885** | **58,977 → 97,141 → 138,888** | **7.7–10.3 MiB** → 29.1 MiB |
| **Elysia (Bun)** | 79,472 → 81,436 → 80,220 | 47,777 → 47,352 → 47,443 | 56.7–76.7 MiB → 65.0 MiB |
| **Atreugo (Go)** | 93,539 → 164,128 → 189,764 | 20,531 → 29,169 → 43,951 | 13.7–21.0 MiB → 29.0 MiB |
| **ntex (Rust)** | 120,722 → 189,565 → 196,083 | 69,362 → 99,463 → 103,955 | 9.2–10.8 MiB → **9.4 MiB** |

---

## 3. Separate Load Host (`xigu.local` → `192.168.1.71`, 1 Worker, `c=32`)

| Framework | LAN `plaintext` (rps / p50) | LAN `auth_sql` (rps / p50) |
| --- | ---: | ---: |
| **Edvin** | 22,954 rps (`0.895 ms`) | **22,496 rps** (`0.932 ms`) |
| **Elysia** | **23,476 rps** (`0.875 ms`) | 22,404 rps (`0.911 ms`) |
| **Atreugo** | 20,624 rps (`0.969 ms`) | 20,592 rps (`1.130 ms`) |
| **ntex** | 23,342 rps (`0.883 ms`) | 21,080 rps (`0.969 ms`) |

*(LAN plaintext ceiling is bounded by `xigu.local`'s 4-core client + 1 GbE link at ~23.5k rps.)*

---

## 4. Resilience & Fault Injection

| Framework | Slow-Header `/health` Latency | Slow-Header Disconnected (<6.5s) | Stalled Upstream (`/proxy-slow`, 150ms deadline) |
| --- | ---: | :---: | --- |
| **Edvin** | `0.27 ms` | **Yes** (`time_to_complete_headers = 3s`) | **`504: 64`** (`150.8 ms`) |
| **Elysia** | `0.29 ms` | No | `504: 64` |
| **Atreugo** | `0.30 ms` | No | `504: 64` |
| **ntex** | `0.27 ms` | No | `504: 64` |

---

## 5. Fairness Notes, Unsupported Frameworks & Engineering Findings

1. **`tardy-org/zzz` (Zig)** & **C++ `Lithium`**:
   - `tardy-org/zzz` targets Zig 0.14/0.15 `std.Io` APIs and does not compile under `sholl`'s Zig `0.17.0` without an upstream port.
   - C++ `Lithium` requires Boost / `libmicrohttpd` headers not present in `sholl`'s default Nix profile and has no built-in SSE/SSR layer. Both are documented as unsupported in this profile rather than approximated with non-equivalent servers.
2. **Resolved Edvin Findings (`DVA-127`, `DVA-128`, `DVA-129`)**:
   - **`DVA-127` (Persistent per-worker SQLite)**: Added fork-safe `sqlite::SqlitePool` (`@db/sqlite`) and fixed `acquire_sqlite_stmt` to update `last_used` in-place and store cached statement keys in `global_arena`. `auth_sql` jumped `1,863 → 59,155 rps` (1w) and `135,511 rps` (4w, beating ntex's `103,529 rps`), and `ssr` jumped `1,451 → 66,994 rps` (46.2x).
   - **`DVA-128` (Zero global-arena leak on hot path)**: Eliminated per-request value-record return boxing of `conn::request_arena(c)` (`mem::Arena` `{ ptr, i64 }`) in `handle_recv`, `handle_send`, and `conn_reset_for_next` by reading `c.req_arena_val` directly. 1w RSS dropped from `27.9–89.2 MiB` (linear growth) to a flat `7.8–10.3 MiB`.
   - **`DVA-129` (Sub-second outbound HTTP timeouts)**: Added millisecond-resolution `worker_next_deadline_ms` / `server_next_deadline_ms` and post-wait outbound timeout checks in `process_workers::run_loop`. `/proxy-slow` now returns `504: 64` at `150.8 ms`.
   - **`DVA-130` (Per-worker outbound HTTP/1.1 keep-alive pool)**: Added a bounded 64-slot per-worker keep-alive pool keyed by `(ipv4, port)` with `MSG_PEEK` liveness checks, 30s idle TTL, automatic single retry on stale pooled sockets, and clean drain/close teardown. `outbound_http` jumped `24,487 → 60,223 rps` (`p50 1.294 → 0.400 ms`, #1 overall ahead of Elysia `54,640 rps` and ntex `37,486 rps`).

## 6. Regression Thresholds (Observed-Variance Baseline)

Flag CI/benchmark regressions on `sholl` (`1w`, `c=32`, `taskset 0-3` vs `6-11`) if:
- `plaintext` < **115,000 rps** (`p99` > `1.0 ms`)
- `json_valid` < **100,000 rps** (`p99` > `1.1 ms`)
- `streaming_sse` < **115,000 rps** (`p99` > `1.0 ms`)
- `auth_sql` < **45,000 rps** (`p99` > `1.5 ms`)
- `ssr` < **50,000 rps** (`p99` > `1.5 ms`)
- `outbound_http` < **20,000 rps** (`p99` > `2.5 ms`)
- `1w` peak RSS > **16 MiB**, or any workload error rate > **0.0%**, or slow-header `/health` > **5 ms**, or `/proxy-slow` != `504`.
