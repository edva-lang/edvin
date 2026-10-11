# Restored sendfile baseline, 2026-10-11

This is an exploratory checkpoint for server commit `0527248`, not a production
capacity claim. The candidate binary SHA-256 is recorded in `results.json`.
No server code was changed while adding the benchmark tools. Compiler revision,
compiler working-tree status, compiler binary hash, platform, and server/client
commands are recorded in the same artifact. The compiler source defaults to
`-O2` when no optimization flag is passed.

Reproduce from the repository root on a host where CPUs 0 and 1 are different
physical cores (as they were for this run):

```sh
python3 bench/nginx_comparison.py --duration 3 --warmup 1 --repeats 2 \
  --threads 1 --server-cpus 0 --client-cpus 1 \
  --build-command '../edva/edva build (default -O2)' \
  --output bench/runs/reproduction
python3 bench/generate_report.py bench/runs/reproduction/results.json
```

Both repetitions passed response validation and reported zero socket/HTTP errors.
Edvin's median 64 KiB throughput was 32,870 req/s versus nginx's 33,957 (-3.2%).
Observed p99 was 3.88–3.92 ms versus 19.85–21.90 ms. Other median comparisons
are in `REPORT.md`. Two three-second runs are insufficient to establish a small
performance difference. Client CPU consumption was substantial; these runs do
not establish maximum server capacity or justify a server optimization alone.

## Separate syscall profile

```sh
python3 bench/baselines/2026-10-11-sendfile/profile_driver.py \
  bench/runs/profile-reproduction
```

The driver runs `strace -f -c` on the server only, with 1,000 serial, body-validated
requests per workload. Startup, the readiness connection, and shutdown are
included. No strace timings were used for the untraced comparison above.

| Counter | Plaintext | 1 KiB static | 64 KiB static |
| --- | ---: | ---: | ---: |
| io_uring_enter | 2,003 | 2,003 | 2,003 |
| openat2 | 0 | 1,000 | 1,000 |
| fstat (including startup) | 20 | 1,022 | 1,022 |
| read (including startup) | 7 | 1,009 | 9 |
| lseek (including startup) | 0 | 1,002 | 2 |
| sendfile | 0 | 0 | 1,000 |

These counts confirm the restored transfer path. The metadata cache avoids
formatting work but does not remove per-request file opens or metadata checks.
For this 64 KiB fixture, sendfile does not fragment into multiple system calls.
The roughly two io_uring submissions per request are observations at serial load,
not measurements of high-concurrency batching. strace's poll/restart entries
include interrupted waits; they are not HTTP failure counts.

The next useful investigation is CPU sampling and submission/readiness counts
under concurrent mixed load, with a larger file and slow readers. The current
profile does not establish that metadata checks or writable polling dominate
CPU, so no fast-path change was made. `perf` was unavailable on this host.

## Harness validation

Five benchmark-tool tests cover malformed output, socket/HTTP error accounting,
and incorrect bodies with correct lengths. A load generator replaced by
`/usr/bin/false` returned a failing exit status and saved an invalid result.
A 101-request churn check completed with exactly 101 validated responses and
101 connections, including the remainder when divided across four clients.

The [identical-binary comparison](../2026-10-11-identical-binary/REPORT.md)
measured a -0.2% median difference on the 64 KiB workload and passed its 10%
regression gate. This checks the before/after path; one short comparison does
not calibrate a production threshold.
