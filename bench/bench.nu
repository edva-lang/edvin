#!/usr/bin/env nu
# bench/bench.nu - Nushell benchmark driver for Edvin

def main [
  --port (-p): int = 8080
  --workers (-w): int = 4
] {
  print $"Starting edvin on port ($port) with ($workers) workers..."
  let pid_str = (bash -c $"./edvin -c edvin.ccl -w ($workers) > /dev/null 2>&1 & echo $!" | str trim)
  sleep 500ms

  try {
    python3 bench/load_test.py $port
  } catch { |e|
    print $"Benchmark failed: ($e)"
  }

  print $"Stopping edvin process ($pid_str)..."
  bash -c $"kill -TERM ($pid_str)"
  sleep 200ms
  print "Done."
}
