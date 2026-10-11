#!/usr/bin/env python3
"""Run load_test.py against an isolated Edvin process on an ephemeral port.

  python3 bench/run.py --binary ./edvin -- --warmup 3 --duration 30
  python3 bench/run.py --binary /tmp/edvin-baseline-603e47b -- --requests 20000 --per-connection 1
"""

import argparse
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", default="./edvin")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--keep-alive-requests", type=int, default=1000)
    parser.add_argument("load_args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    load_args = args.load_args[1:] if args.load_args[:1] == ["--"] else args.load_args
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", args.port))
        port = reservation.getsockname()[1]
    with tempfile.TemporaryDirectory(prefix="edvin-bench-") as directory:
        config = Path(directory) / "edvin.ccl"
        config.write_text(f"""listen =
  address = 127.0.0.1
  port = {port}
limits =
  requests_per_connection = {args.keep_alive_requests}
sites =
  * =
    root = {directory}
    routes =
      plaintext =
        method = GET
        path = /plaintext
        handler = bench::plaintext
        mode = fast
""")
        with (Path(directory) / "server.log").open("w+") as log:
            server = subprocess.Popen([str(Path(args.binary).resolve()), "-c",
                                       str(config), "-w", str(args.workers)],
                                      stdout=log, stderr=log)
            try:
                deadline = time.monotonic() + 5
                while True:
                    if server.poll() is not None:
                        log.seek(0)
                        raise RuntimeError("server exited: " + log.read())
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=.2):
                            break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("server did not start")
                        time.sleep(.02)
                command = [sys.executable,
                           str(Path(__file__).with_name("load_test.py")),
                           str(port), *load_args]
                result = subprocess.run(command, check=False)
                # Include workers and callback children, not just the supervisor.
                pending = [server.pid]
                seen = set()
                rss_kb = 0
                threads = 0
                while pending:
                    pid = pending.pop()
                    if pid in seen:
                        continue
                    try:
                        status = Path(f"/proc/{pid}/status").read_text()
                        children = Path(f"/proc/{pid}/task/{pid}/children").read_text()
                    except FileNotFoundError:
                        continue
                    seen.add(pid)
                    pending.extend(map(int, children.split()))
                    for line in status.splitlines():
                        if line.startswith("VmRSS:"):
                            rss_kb += int(line.split()[1])
                        elif line.startswith("Threads:"):
                            threads += int(line.split()[1])
                print(f"Server tree snapshot: processes={len(seen)}, threads={threads}, "
                      f"RSS sum={rss_kb} KiB (shared pages counted per process)", flush=True)
                return result.returncode
            finally:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait()
                    raise RuntimeError("server did not shut down within five seconds")


if __name__ == "__main__":
    raise SystemExit(main())
