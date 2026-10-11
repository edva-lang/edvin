#!/usr/bin/env nu
# Historical four-server runner retired: it used fixed paths and global pkill.
def main [
  --duration (-d): string = "10s",
  --concurrency (-c): int = 100,
  --threads (-t): int = 4,
  --workers (-w): int = 4
] {
  error make {msg: "This historical runner is retired. Use python3 bench/nginx_comparison.py; see bench/README.md."}
}
