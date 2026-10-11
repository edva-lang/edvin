# Memory stability after the allocation fixes

Tested server revision: `f9e1dc7`. Compiler and binary identities are recorded in `provenance.json`.

The complete `tests/run_all.sh` run passed: all 11 Dva suites, 31 ordinary Python tests, and all three opt-in memory tests (each exercises one and two workers). The ordinary Python invocation reported 34 tests with the three long tests skipped; the following invocation ran those tests successfully.

Each workload starts a fresh server, validates status, Content-Length, and every response body, warms up for 2,000 requests, then measures five equal batches. Plaintext and static workloads retain 16 client connections and issue one request on each before collecting responses. Churn performs serial connect/request/EOF/close cycles.

| Workload | Workers | Measured requests | RSS after warmup → end (KiB) | Private after warmup → end (KiB) | FDs before clients → after disconnect |
| --- | ---: | ---: | ---: | ---: | ---: |
| churn | 1 | 10,000 | 6924 → 6924 | 4812 → 4812 | 6 → 6 |
| churn | 2 | 10,000 | 18472 → 18472 | 620 → 620 | 18 → 18 |
| plaintext | 1 | 100,000 | 7052 → 7052 | 4992 → 4992 | 6 → 6 |
| plaintext | 2 | 100,000 | 18768 → 18768 | 1112 → 1112 | 18 → 18 |
| static-64k | 1 | 20,000 | 7140 → 7140 | 5004 → 5004 | 6 → 6 |
| static-64k | 2 | 20,000 | 19396 → 19396 | 1152 → 1152 | 18 → 18 |

RSS and private memory were unchanged at every recorded post-warmup sample in all six cases. All descriptor counts returned to their pre-client values. Across both worker configurations, this validates 260,000 measured requests plus 12,000 warmup requests.

## Allocation fixes included in the tested revision

- `0459bd4`: reuse immutable connection-state enum values instead of allocating during reset, close, and slot reuse.
- `3664ee6`: build parser limits once per worker instead of once per accepted connection.
- `616add1`: release the TCP_NODELAY option storage after setsockopt instead of retaining a Builder in the worker arena.

The archived pre-fix plaintext test failed the tightened budget: the single-worker run grew 2,048 KiB by 60,000 requests; two-worker private memory grew 936 KiB by 40,000 requests. The earlier state-only fix flattened persistent requests but left churn growth; the two subsequent accept-path fixes address that remaining allocation lifetime.

## Reproduce

From the repository root:

```sh
EDVIN_MEMORY_REPORT_DIR=bench/runs/memory-check tests/run_all.sh
```

To run only the memory checks against an already rebuilt server:

```sh
EDVIN_LONG_MEMORY=1 EDVIN_MEMORY_REPORT_DIR=bench/runs/memory-check \
  python3 -m unittest tests.test_transfer_integration -k long_memory
```

Use a fresh report directory so previous artifacts cannot be mistaken for the current run. `EDVIN_TEST_BINARY` can select a saved binary.

## Bounds and scope

The tests allow 256 KiB per worker of post-warmup RSS/private growth and 128 KiB per worker of variation over the last three batches, with an absolute RSS abort ceiling. These regression budgets are deliberately below the observed old growth. Samples also record PSS and individual process values. RSS sums count shared pages more than once; private pages reveal copy-on-write growth that aggregate RSS can hide.

These finite, fixed-workload checks support a reusable memory plateau for these paths. They do not expose live arena allocation counters or establish bounds for every possible workload. The full integration suite also exercises large dynamic responses, pipelining, truncation/disconnect descriptor cleanup, and quiet-server deadlines.
