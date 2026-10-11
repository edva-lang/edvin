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
- Request arena reset and explicit final arena destruction; short memory/churn coverage.
- Sandboxed openat2 resolution, validated metadata cache, HEAD without body reads,
  bounded sendfile transfers, range/date/conditional correctness tests.
- Blocking callbacks isolated in bounded child processes.
- Forced asynchronous static-file open/stat/read implementation reverted after a
  local warm-file throughput regression. No async static-I/O completion claim remains.
- Latest validation: rebuilt server and all 21 transfer integration tests passed.
  The last Dva suite run passed all 11 suites; this coverage change modifies no
  server code.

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
4. **Long-run allocation evidence.** Existing integration coverage is short.
   Measure at least 100,000 plaintext and 20,000 static requests in equal batches,
   plus connection churn, tracking live arena bytes when available and RSS slope.
   Reusable slots retaining memory are distinct from unbounded per-request growth.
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
