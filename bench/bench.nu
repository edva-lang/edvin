#!/usr/bin/env nu
# bench/bench.nu - Nushell benchmark driver for Edvin

def main [
  --port (-p): int = 0
  --workers (-w): int = 4
  --duration (-d): int = 30
  --concurrency (-c): int = 100
] {
  python3 bench/run.py --port $port --workers $workers -- --warmup 3 --duration $duration --concurrency $concurrency
  let result = $env.LAST_EXIT_CODE
  if $result != 0 { exit $result }
}
