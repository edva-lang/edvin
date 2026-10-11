# Historical Edvin vs Nginx vs H2O vs uWebSockets results

These figures are retained as historical observations. The original artifact does
not identify the Edvin/compiler revisions or binary hashes, and the old runner
did not enforce HTTP/socket-error or response-body validation. They cannot serve
as a verified baseline for the current revision. Use [the reproducible harness](README.md)
and retain its complete output directory for new comparisons.

## Environment & Methodology

- **Host System**: Intel Core i5-10600KF @ 4.10 GHz (6 Cores / 12 Threads)
- **OS**: NixOS Linux 6.12.59
- **Memory**: 16 GB RAM
- **Load Generator**: `wrk` (4 client threads, 100 persistent keep-alive connections, 10-second duration with 2-second warmup)
- **Worker Concurrency**: 4 worker processes/threads per server
- **Date**: October 2026

## Servers Tested

1. **Edvin**: Asynchronous HTTP/1.1 server in Dva (`edvin`), The tested binary was not identified. The current source uses per-worker io_uring socket operations, `SO_REUSEPORT`, a validated metadata cache (not a response-body cache), buffered bodies up to 4 KiB, and `sendfile(2)` for larger bodies.
2. **uWebSockets**: `uSockets` epoll event loop + C++ HTTP engine, running 4 worker threads with `SO_REUSEPORT`.
3. **Nginx**: Version 1.30.5, 4 worker processes, `epoll`, `sendfile on`, `tcp_nopush on`, `tcp_nodelay on`.
4. **H2O**: Version 2.3.0-DEV, 4 threads, epoll event loop with mruby handlers.

## Comparative Results (4 Workers, 100 Connections, 10s)

| Endpoint | Server | Requests/sec | Transfer/sec | Avg Latency | Latency p50 | Latency p90 | Latency p99 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Plaintext** (`/plaintext`) | **Edvin** | **630,436** | 74.55 MB/s | **118.41 µs** | 108.00 µs | **188.00 µs** | **223.00 µs** |
| | **uWebSockets** | 627,163 | 79.55 MB/s | 120.31 µs | 107.00 µs | 203.00 µs | 314.00 µs |
| | **Nginx** | 503,057 | 77.72 MB/s | 187.35 µs | 175.00 µs | 264.00 µs | 368.00 µs |
| | **H2O** | 293,811 | 45.67 MB/s | 338.44 µs | 302.00 µs | 338.44 µs | 535.00 µs |
| **Static HTML** (`/index.html`) | **uWebSockets** | **623,401** | 204.52 MB/s | **120.08 µs** | **105.00 µs** | **189.00 µs** | **334.00 µs** |
| | **Edvin** | 466,195 | 214.74 MB/s | 198.54 µs | 198.54 µs | 315.00 µs | 367.00 µs |
| | **H2O** | 342,715 | 151.33 MB/s | 243.69 µs | 86.24 µs | 385.00 µs | 493.00 µs |
| | **Nginx** | 201,328 | 88.70 MB/s | 495.37 µs | 475.00 µs | 631.00 µs | 699.00 µs |
| **JSON** (`/json`) | **Edvin** | **636,508** | 87.41 MB/s | **116.27 µs** | 106.00 µs | **190.00 µs** | **230.00 µs** |
| | **uWebSockets** | 626,659 | 91.44 MB/s | 116.12 µs | 104.00 µs | 194.00 µs | 318.00 µs |
| | **Nginx** | 501,351 | 87.02 MB/s | 188.03 µs | 126.12 µs | 276.00 µs | 307.00 µs |
| | **H2O** | 286,817 | 50.06 MB/s | 346.80 µs | 301.00 µs | 464.00 µs | 541.00 µs |

## Key Findings

1. **Dynamic Endpoint Performance**:
   - Edvin achieves top throughput on both `/plaintext` (630,436 req/s) and `/json` (636,508 req/s), outperforming uWebSockets (627k req/s), Nginx (503k req/s), and H2O (294k req/s).
   - Edvin maintains the lowest p99 tail latency: **223 µs** on plaintext and **230 µs** on JSON, compared to 314–318 µs for uWebSockets.

2. **Static File Serving**:
   - uWebSockets serves in-memory buffers at 623,401 req/s.
   - The historical table reports 466,195 req/s for Edvin and 201,328 req/s for nginx. The missing binary provenance does not support attribution to a particular cache implementation.
