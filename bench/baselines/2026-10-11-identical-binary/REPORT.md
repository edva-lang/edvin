# Warm-cache benchmark comparison

Recorded: 2026-10-11T10:04:13.542612+00:00

Measurement valid: **True**. Regression gate passed: **True**.

- Host: Intel(R) Core(TM) i5-5350U CPU @ 1.80GHz; Linux-7.2.8-arch1-2-x86_64-with-glibc2.44
- Allowed CPUs: [0, 1, 2, 3]
- Server CPUs: 0; client CPUs: 1
- Workers: 1; connections: 100; wrk threads: 1
- Warmup: 1s; measurement: 2s; repetitions: 2
- Build command supplied by operator: `not recorded`

- candidate: `/home/ike/Z/edvin/edvin`, SHA-256 `9207a78e31096fb5f3261b05fc43f3e1acb4a72270638c2f272049bd7b03e7d3`
- baseline: `/home/ike/Z/edvin/edvin`, SHA-256 `9207a78e31096fb5f3261b05fc43f3e1acb4a72270638c2f272049bd7b03e7d3`

| Workload | Candidate median req/s (range) | Baseline median req/s (range) | Change |
| --- | ---: | ---: | ---: |
| medium | 33,022 (32,927–33,118) | 33,088 (32,969–33,206) | -0.2% |

| Workload | Repetition | Server | req/s | p50 | p99 | Socket / HTTP errors | Peak RSS KiB | Server / client CPU seconds |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| medium | 1 | baseline | 32,969 | 1.67ms | 3.82ms | 0 / 0 | 16476 | 1.19 / 1.71 |
| medium | 1 | candidate | 33,118 | 1.67ms | 3.93ms | 0 / 0 | 16388 | 1.20 / 1.71 |
| medium | 2 | candidate | 32,927 | 1.66ms | 3.87ms | 0 / 0 | 16488 | 1.20 / 1.72 |
| medium | 2 | baseline | 33,206 | 1.68ms | 4.00ms | 0 / 0 | 16452 | 1.21 / 1.72 |

Both servers run separately, with order reversed on alternate repetitions. Fixtures are deterministic; exact bodies, status, and Content-Length are checked before warmup and after measurement. Timed wrk runs count HTTP/socket errors but do not validate every response body. Mixed traffic cycles equally through plaintext, 1 KiB, and 64 KiB requests per client thread.

These are warm-cache, closed-loop loopback measurements. Raw wrk percentiles are not corrected for coordinated omission. RSS sums count shared pages per process. CPU samples cover the process tree and load generator; they do not establish that the client or memory bandwidth is unconstrained. Short or unpinned runs are exploratory, not production capacity estimates. See results.json and adjacent raw output/configuration files for provenance.
