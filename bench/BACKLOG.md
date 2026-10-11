# Performance backlog — 2026-10-11

This is the current work list. The locally ignored `PERFORMANCE_PLAN.md` is a
historical notebook; its unchecked boxes and old measurements are not an issue
tracker. Status below is based on source inspection and the latest test run,
not on GitHub issue status.

## Established implementation

- Independent supervised worker processes with per-worker io_uring and SO_REUSEPORT.
- Generation-tagged connection slots and retirement of pending operations before reuse.
- Deadline-aware server waiting; quiet header, stalled fixed/chunked body, body
  progress refresh, and competing header/body/keepalive deadline coverage. New
  body/deadline cases run with one worker and two supervised workers.
- Request arena reset and explicit final arena destruction; sustained plaintext,
  static-file, and connection-churn coverage with flat post-warmup RSS/private
  memory. See [recorded evidence](baselines/2026-10-11-memory/REPORT.md).
- Sandboxed openat2 resolution, validated metadata cache, HEAD without body reads,
  bounded sendfile transfers, range/date/conditional correctness tests.
- Blocking callbacks isolated in bounded child processes.
- Forced asynchronous static-file open/stat/read implementation reverted after a
  local warm-file throughput regression. No async static-I/O completion claim remains.
- Latest validation at `f9e1dc7`: all 11 Dva suites, 31 ordinary Python tests,
  and three long memory tests (one and two workers each) passed via
  `tests/run_all.sh`.

## Remaining work, in order

1. **Establish repeatable regression thresholds.** The comparison harness now
   saves raw evidence, alternates order, validates responses, records identities,
   and supports comparing saved binaries. Repeat unchanged-binary comparisons on
   the target host before choosing gate thresholds. Longer runs, 1/2/4-worker
   scaling, sufficient client CPU, and a separate load-generator host remain useful.
2. **Attribute static-file cost.** Collect syscall and CPU profiles separately
   from timed comparisons. Distinguish open/stat/close, formatting, sendfile,
   io_uring submissions, and readiness resumption. Change one measured factor at
   a time; retain exact bytes, deadlines, slow-reader fairness, and bounded memory.
3. **Cold-file latency without a warm-file regression.** Synchronous open/stat
   and sendfile can wait for storage. Evaluate cold and mixed traffic, then a
   selective bounded offload strategy. Do not restore forced executor handoffs
   for every warm-file operation without meeting throughput and latency gates.
4. **Long-run memory regression completed.** After 2,000 warmup requests,
   100,000 plaintext requests, 20,000 static requests, and 10,000 connection
   churn requests each showed flat RSS and private memory in one- and two-worker
   runs. Descriptors returned to baseline. Fixes reuse connection states and
   parser limits and release TCP_NODELAY storage. Future broader workload checks
   or live arena counters can extend this evidence; they are not measured here.
5. **Quiet-server deadline coverage completed.** Fixed-length and chunked bodies
   expire without unrelated traffic, including stalls in chunk framing/trailers.
   Partial body progress refreshes the timeout. Competing header, body, and
   keepalive deadlines expire in order without closing longer-lived peers early.
   Both standalone and supervised worker modes are covered.

Acceptance for performance changes: exact-response integration tests pass;
no socket/HTTP errors; stable memory; interleaved before/after measurements show
no unacceptable throughput or tail-latency regression. Hardware/toolchain/binary
identities and raw output must accompany claims. Historical numbers alone are
not acceptance evidence.
