# Warm-cache benchmark comparison

Recorded: 2026-10-11T10:01:56.720841+00:00

Measurement valid: **True**. Regression gate passed: **not configured**.

- Host: Intel(R) Core(TM) i5-5350U CPU @ 1.80GHz; Linux-7.2.8-arch1-2-x86_64-with-glibc2.44
- Allowed CPUs: [0, 1, 2, 3]
- Server CPUs: 0; client CPUs: 1
- Workers: 1; connections: 100; wrk threads: 1
- Warmup: 1s; measurement: 3s; repetitions: 2
- Build command supplied by operator: `../edva/edva build (default -O2)`

- candidate: `/home/ike/Z/edvin/edvin`, SHA-256 `9207a78e31096fb5f3261b05fc43f3e1acb4a72270638c2f272049bd7b03e7d3`
- baseline: `/usr/bin/nginx`, SHA-256 `5cafda33449bb441edc63c75191e5e1b0554e80d7871fa5e54db8746be9f5a58`

| Workload | Candidate median req/s (range) | Baseline median req/s (range) | Change |
| --- | ---: | ---: | ---: |
| plaintext | 120,998 (119,561–122,434) | 106,222 (103,962–108,483) | +13.9% |
| small | 78,860 (78,307–79,412) | 46,096 (44,219–47,974) | +71.1% |
| medium | 32,870 (32,795–32,946) | 33,957 (33,692–34,222) | -3.2% |
| mixed | 63,192 (62,685–63,699) | 44,341 (41,481–47,202) | +42.5% |

| Workload | Repetition | Server | req/s | p50 | p99 | Socket / HTTP errors | Peak RSS KiB | Server / client CPU seconds |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| plaintext | 1 | baseline | 103,962 | 835.00us | 4.15ms | 0 / 0 | 20048 | 2.20 / 2.27 |
| plaintext | 1 | candidate | 119,561 | 385.00us | 1.60ms | 0 / 0 | 22392 | 2.04 / 2.30 |
| plaintext | 2 | candidate | 122,434 | 381.00us | 1.25ms | 0 / 0 | 22396 | 2.10 / 2.35 |
| plaintext | 2 | baseline | 108,483 | 848.00us | 1.97ms | 0 / 0 | 20016 | 2.31 / 2.39 |
| small | 1 | baseline | 44,219 | 2.12ms | 3.75ms | 0 / 0 | 20152 | 2.54 / 1.75 |
| small | 1 | candidate | 78,307 | 1.08ms | 2.54ms | 0 / 0 | 20592 | 2.55 / 1.75 |
| small | 2 | candidate | 79,412 | 1.07ms | 2.64ms | 0 / 0 | 20552 | 2.54 / 1.79 |
| small | 2 | baseline | 47,974 | 1.93ms | 3.61ms | 0 / 0 | 20196 | 2.54 / 1.81 |
| medium | 1 | baseline | 34,222 | 1.32ms | 21.90ms | 0 / 0 | 20204 | 2.38 / 2.64 |
| medium | 1 | candidate | 32,946 | 1.68ms | 3.92ms | 0 / 0 | 16500 | 1.81 / 2.57 |
| medium | 2 | candidate | 32,795 | 1.67ms | 3.88ms | 0 / 0 | 16468 | 1.82 / 2.57 |
| medium | 2 | baseline | 33,692 | 1.35ms | 19.85ms | 0 / 0 | 19972 | 2.31 / 2.63 |
| mixed | 1 | baseline | 41,481 | 2.08ms | 25.22ms | 0 / 0 | 20152 | 2.44 / 2.15 |
| mixed | 1 | candidate | 63,699 | 0.96ms | 2.57ms | 0 / 0 | 18516 | 2.32 / 2.49 |
| mixed | 2 | candidate | 62,685 | 1.01ms | 2.69ms | 0 / 0 | 18440 | 2.32 / 2.49 |
| mixed | 2 | baseline | 47,202 | 1.91ms | 26.43ms | 0 / 0 | 20048 | 2.45 / 2.31 |

Both servers run separately, with order reversed on alternate repetitions. Fixtures are deterministic; exact bodies, status, and Content-Length are checked before warmup and after measurement. Timed wrk runs count HTTP/socket errors but do not validate every response body. Mixed traffic cycles equally through plaintext, 1 KiB, and 64 KiB requests per client thread.

These are warm-cache, closed-loop loopback measurements. Raw wrk percentiles are not corrected for coordinated omission. RSS sums count shared pages per process. CPU samples cover the process tree and load generator; they do not establish that the client or memory bandwidth is unconstrained. Short or unpinned runs are exploratory, not production capacity estimates. See results.json and adjacent raw output/configuration files for provenance.
