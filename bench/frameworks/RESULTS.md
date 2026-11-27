# DVA-92 Realistic Framework Benchmarks (`edvin` vs Elysia, Atreugo, ntex)

Generated: `2026-11-26T22:34:02Z` on `sholl` (`Intel Core i5-10600KF`, 6 cores / 12 threads) with separate LAN load host `xigu.local` (`192.168.22.202` → `192.168.1.71`, `0.36 ms` LAN RTT).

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
| **`plaintext`** (`GET /plaintext`) | **138,471 rps** (`0.214 / 0.561 ms`) | 80,595 rps (`0.372 / 0.839 ms`) | 93,415 rps (`0.326 / 0.782 ms`) | 120,883 rps (`0.251 / 0.623 ms`) |
| **`json_valid`** (`POST /api/validate`, 200) | **120,373 rps** (`0.245 / 0.619 ms`) | 60,358 rps (`0.510 / 1.109 ms`) | 66,303 rps (`0.467 / 1.022 ms`) | 98,126 rps (`0.311 / 0.663 ms`) |
| **`json_422`** (`POST /api/validate`, 422) | **113,407 rps** (`0.260 / 0.621 ms`) | 58,886 rps (`0.524 / 1.145 ms`) | 65,385 rps (`0.471 / 1.046 ms`) | 98,276 rps (`0.310 / 0.653 ms`) |
| **`streaming_sse`** (`GET /events`) | **135,433 rps** (`0.217 / 0.579 ms`) | 73,206 rps (`0.416 / 0.914 ms`) | 89,829 rps (`0.339 / 0.807 ms`) | 115,682 rps (`0.265 / 0.627 ms`) |
| **`outbound_http`** (`GET /proxy`) | 24,804 rps (`1.279 / 1.439 ms`) | **54,318 rps** (`0.533 / 1.368 ms`) | 26,519 rps (`1.126 / 2.439 ms`) | 37,004 rps (`0.876 / 1.045 ms`) |
| **`auth_sql`** (`GET /api/notes`, Basic + SQLite) | 59,155 rps (`0.526 / 0.753 ms`) | 46,584 rps (`0.662 / 1.407 ms`) | 20,249 rps (`1.561 / 3.310 ms`) | **67,986 rps** (`0.465 / 0.780 ms`) |
| **`ssr`** (`GET /ssr`, SQLite + HTML) | 66,994 rps (`0.465 / 0.722 ms`) | 39,551 rps (`0.784 / 1.673 ms`) | 14,565 rps (`2.192 / 4.493 ms`) | **67,160 rps** (`0.470 / 0.773 ms`) |
| **Error rate** | `0.00%` | `0.00%` | `0.00%` | `0.00%` |

*(Latencies shown as `p50 / p99 ms`. Edvin numbers updated after `DVA-127`, `DVA-128`, and `DVA-129` fixes.)*

---

## 2. Worker Scaling (1 / 2 / 4 Workers) & Memory

| Framework | `plaintext` 1w → 2w → 4w (rps) | `auth_sql` 1w → 2w → 4w (rps) | Peak RSS 1w → 4w |
| --- | --- | --- | --- |
| **Edvin** | **138,471 → 196,947 → 198,351** | **59,155 → 96,235 → 135,511** | **7.8–10.3 MiB → 28.7 MiB** |
| **Elysia (Bun)** | 80,595 → 81,262 → 80,566 | 46,584 → 47,268 → 47,640 | 58.3–79.4 MiB → 66.4 MiB |
| **Atreugo (Go)** | 93,415 → 165,938 → 190,467 | 20,249 → 29,527 → 44,443 | 14.0–21.3 MiB → 29.3 MiB |
| **ntex (Rust)** | 120,883 → 192,007 → 196,808 | 67,986 → 100,918 → 103,529 | 9.3–10.9 MiB → **9.5 MiB** |

---

## 3. Separate Load Host (`xigu.local` → `192.168.1.71`, 1 Worker, `c=32`)

| Framework | LAN `plaintext` (rps / p50) | LAN `auth_sql` (rps / p50) |
| --- | ---: | ---: |
| **Edvin** | 23,798 rps (`0.883 ms`) | **21,482 rps** (`0.955 ms`) |
| **Elysia** | **24,169 rps** (`0.858 ms`) | 21,406 rps (`0.959 ms`) |
| **Atreugo** | 20,364 rps (`0.933 ms`) | 20,957 rps (`1.153 ms`) |
| **ntex** | 18,119 rps (`0.991 ms`) | 15,989 rps (`1.127 ms`) |

*(LAN plaintext ceiling is bounded by `xigu.local`'s 4-core client + 1 GbE link at ~24k rps.)*

---

## 4. Resilience & Fault Injection

| Framework | Slow-Header `/health` Latency | Slow-Header Disconnected (<6.5s) | Stalled Upstream (`/proxy-slow`, 150ms deadline) |
| --- | ---: | :---: | --- |
| **Edvin** | `0.28 ms` | **Yes** (`time_to_complete_headers = 3s`) | **`504: 64`** (`150.8 ms`) |
| **Elysia** | `0.32 ms` | No | `504: 64` |
| **Atreugo** | `0.27 ms` | No | `504: 64` |
| **ntex** | `0.26 ms` | No | `504: 64` |

---

## 5. Fairness Notes, Unsupported Frameworks & Engineering Findings

1. **`tardy-org/zzz` (Zig)** & **C++ `Lithium`**:
   - `tardy-org/zzz` targets Zig 0.14/0.15 `std.Io` APIs and does not compile under `sholl`'s Zig `0.17.0` without an upstream port.
   - C++ `Lithium` requires Boost / `libmicrohttpd` headers not present in `sholl`'s default Nix profile and has no built-in SSE/SSR layer. Both are documented as unsupported in this profile rather than approximated with non-equivalent servers.
2. **Resolved Edvin Findings (`DVA-127`, `DVA-128`, `DVA-129`)**:
   - **`DVA-127` (Persistent per-worker SQLite)**: Added fork-safe `sqlite::SqlitePool` (`@db/sqlite`) and fixed `acquire_sqlite_stmt` to update `last_used` in-place and store cached statement keys in `global_arena`. `auth_sql` jumped `1,863 → 59,155 rps` (1w) and `135,511 rps` (4w, beating ntex's `103,529 rps`), and `ssr` jumped `1,451 → 66,994 rps` (46.2x).
   - **`DVA-128` (Zero global-arena leak on hot path)**: Eliminated per-request value-record return boxing of `conn::request_arena(c)` (`mem::Arena` `{ ptr, i64 }`) in `handle_recv`, `handle_send`, and `conn_reset_for_next` by reading `c.req_arena_val` directly. 1w RSS dropped from `27.9–89.2 MiB` (linear growth) to a flat `7.8–10.3 MiB`.
   - **`DVA-129` (Sub-second outbound HTTP timeouts)**: Added millisecond-resolution `worker_next_deadline_ms` / `server_next_deadline_ms` and post-wait outbound timeout checks in `process_workers::run_loop`. `/proxy-slow` now returns `504: 64` at `150.8 ms`.

## 6. Regression Thresholds (Observed-Variance Baseline)

Flag CI/benchmark regressions on `sholl` (`1w`, `c=32`, `taskset 0-3` vs `6-11`) if:
- `plaintext` < **115,000 rps** (`p99` > `1.0 ms`)
- `json_valid` < **100,000 rps** (`p99` > `1.1 ms`)
- `streaming_sse` < **115,000 rps** (`p99` > `1.0 ms`)
- `auth_sql` < **45,000 rps** (`p99` > `1.5 ms`)
- `ssr` < **50,000 rps** (`p99` > `1.5 ms`)
- `outbound_http` < **20,000 rps** (`p99` > `2.5 ms`)
- `1w` peak RSS > **16 MiB**, or any workload error rate > **0.0%**, or slow-header `/health` > **5 ms**, or `/proxy-slow` != `504`.
