# Benchmarking Edvin

Use Python 3 and `wrk`; install nginx only for cross-server comparisons. Run from
the repository root. The comparison harness starts one server at a time on an
ephemeral loopback port, uses temporary deterministic fixtures, and only stops
process groups that it started. It never kills other Edvin or nginx instances.

## Repeated nginx comparison

```sh
../edva/edva build
python3 bench/nginx_comparison.py --duration 10 --warmup 2 --repeats 4 \
  --build-command '../edva/edva build' --output bench/runs/current
python3 bench/generate_report.py bench/runs/current/results.json
```

The output directory must not exist. It contains `results.json`, exact server
configurations, request scripts, server logs, and raw warmup/measured `wrk`
output. The report generator writes `REPORT.md` beside the input and derives
all figures and machine details from that artifact. Older `bench/results.json`
is historical input from a different schema, not a current baseline.

The default workloads are plaintext, a 1 KiB file, a 64 KiB file, and an equal
request mix of all three. Use `--workloads medium` to isolate a workload.
Each repetition reverses baseline/candidate order. Both servers use the same
worker count and 100,000-request keepalive limit, with access logging disabled.
Server-specific I/O choices remain different; this is a workload comparison,
not an identical implementation comparison.

Exact status, Content-Length, and response bodies are checked before warmup and
after each run. Timed wrk requests do not validate every body; non-success HTTP
responses, socket errors, malformed wrk output, nonzero exits, and failed warmups
invalidate the run and cause a nonzero exit. Partial evidence is retained.
For body validation throughout a run, use the Python check below; its throughput
is limited by Python and should not be compared to wrk figures.

## Before/after regression gate

Save the baseline binary before making a change, then rebuild the candidate:

```sh
cp edvin /tmp/edvin-baseline
# Make the proposed change, then rebuild.
../edva/edva build
python3 bench/nginx_comparison.py --baseline-bin /tmp/edvin-baseline \
  --duration 10 --repeats 4 --max-regression-percent 10 \
  --build-command '../edva/edva build' --output bench/runs/before-after
python3 bench/generate_report.py bench/runs/before-after/results.json
```

The gate compares median throughput per workload. It is a local screening tool,
not a statistical significance test; inspect ranges, p99, errors, CPU consumption,
and memory as well. Choose a threshold based on repeated unchanged-binary runs
on the target host. Binary hashes identify both builds; record baseline source
revision separately when retaining a binary. A repository revision is not proof
that an arbitrary supplied binary was built from that revision.

Use `--server-cpus` and `--client-cpus` to pass CPU lists to taskset. Assign
different physical cores where possible (check `lscpu -p=CPU,CORE,SOCKET`).
Repeat with more client capacity before claiming server saturation. Saved CPU
seconds help identify load-generator pressure but cannot rule out memory or
network limits. Process-tree RSS counts shared pages more than once.

All default runs are warm-cache, closed-loop, local HTTP/1.1. They do not measure
cold storage, TLS, production networks, or open-loop tail latency. No caches are
dropped. Keep tracing separate from final throughput measurements.

## Validated request and connection churn checks

```sh
python3 bench/run.py -- --requests 20000 --per-connection 1
python3 bench/run.py -- --warmup 3 --duration 30
nu bench/bench.nu --duration 30
```

These use `load_test.py`, validate every plaintext response, track incomplete
work and failures, and return a nonzero exit on failure. They are correctness
and stability checks, not maximum-throughput measurements.

## Historical tools and results

`bench_vs_nginx.nu` is retained as a disabled historical entry point: its old
implementation used host-specific binaries and process-name-wide termination.
Use the Python harness instead. `RESULTS.md` contains historical numbers whose
provenance is incomplete; do not use them as acceptance gates. The legacy raw
`results.json` is preserved without reinterpreting its environment.

## Recorded checkpoint

The [2026-10-11 checkpoint](baselines/2026-10-11-sendfile/NOTES.md) contains
raw alternating comparisons, exact configurations, and a separate syscall profile
of the restored sendfile implementation. These short runs are exploratory.

## Memory stability checks

Run `EDVIN_MEMORY_REPORT_DIR=bench/runs/memory-check tests/run_all.sh` to run
all test layers and save the six long-soak reports. See the
[2026-10-11 memory report](baselines/2026-10-11-memory/REPORT.md) for the
workloads, allocation fixes, results, and limits of the evidence.
