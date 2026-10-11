#!/usr/bin/env python3
"""Isolated, alternating warm-cache comparisons: Edvin vs nginx or another Edvin binary."""

import argparse
from datetime import datetime, timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import platform
import re
import resource
import shutil
import signal
import socket
import statistics
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BODIES = {
    "/plaintext": b"Hello, World!\n",
    "/small.txt": bytes(range(256)) * 4,
    "/medium.txt": bytes(range(256)) * 256,
}
WORKLOADS = {"plaintext": ["/plaintext"], "small": ["/small.txt"],
             "medium": ["/medium.txt"], "mixed": list(BODIES)}


def parse_wrk_output(output):
    def required(pattern):
        match = re.search(pattern, output)
        if not match:
            raise ValueError(f"Incomplete wrk output: missing {pattern}")
        return match.group(1)
    requests = int(required(r"(\d+) requests in"))
    rps = float(required(r"Requests/sec:\s+([\d.]+)"))
    errors = re.search(r"Socket errors: connect (\d+), read (\d+), write (\d+), timeout (\d+)", output)
    status = re.search(r"Non-2xx or 3xx responses:\s+(\d+)", output)
    return {"requests": requests, "rps": rps,
            "p50": required(r"50%\s+([\d.]+\w+)"),
            "p99": required(r"99%\s+([\d.]+\w+)"),
            "socket_errors": sum(map(int, errors.groups())) if errors else 0,
            "http_errors": int(status.group(1)) if status else 0}


def validate_response(port, path, expected):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        if (response.status != 200 or response.getheader("Content-Length") != str(len(expected))
                or response.read() != expected):
            raise ValueError(f"Invalid status, framing, or body for {path}")
    finally:
        connection.close()


def process_snapshot(parent):
    pending, seen = [parent], set()
    rss, ticks = 0, 0
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        try:
            status = Path(f"/proc/{pid}/status").read_text()
            stat = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
            children = Path(f"/proc/{pid}/task/{pid}/children").read_text()
        except FileNotFoundError:
            continue
        pending.extend(map(int, children.split()))
        match = re.search(r"VmRSS:\s+(\d+)", status)
        rss += int(match.group(1)) if match else 0
        ticks += int(stat[11]) + int(stat[12])
    return {"rss_kib": rss, "cpu_seconds": ticks / os.sysconf("SC_CLK_TCK")}


def command_output(command, cwd=None):
    try:
        result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, timeout=10)
        return (result.stdout + result.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as error:
        return str(error)


def file_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def ir_provenance(output):
    """Hash and retain the candidate's generated LLVM IR beside the results."""
    source = ROOT / "edvin.ll"
    if not source.is_file():
        return {"path": str(source), "present": False}
    shutil.copyfile(source, output / "candidate-edvin.ll")
    return {"path": str(source), "present": True, "bytes": source.stat().st_size,
            "sha256": file_hash(source), "retained": "candidate-edvin.ll"}


def repo_info(directory):
    return {"revision": command_output(["git", "rev-parse", "HEAD"], directory),
            "status": command_output(["git", "status", "--porcelain"], directory)}


class Server:
    def __init__(self, binary, kind, workers, root, scratch, cpus=None):
        self.binary, self.kind, self.workers = binary, kind, workers
        self.root, self.scratch, self.cpus = root, scratch, cpus
        self.proc = self.log = None
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            self.port = reservation.getsockname()[1]
        if kind == "edvin":
            self.config = f"""listen =
  address = 127.0.0.1
  port = {self.port}
limits =
  requests_per_connection = 100000
sites =
  * =
    root = {root}
    routes =
      plaintext =
        method = GET
        path = /plaintext
        handler = bench::plaintext
        mode = fast
"""
            path = scratch / "edvin.ccl"
            self.command = [binary, "-c", str(path), "-w", str(workers)]
        else:
            self.config = f"""daemon off;
master_process on;
pid {scratch}/nginx.pid;
error_log {scratch}/error.log;
worker_processes {workers};
events {{ worker_connections 10240; use epoll; }}
http {{
    access_log off;
    client_body_temp_path {scratch}/client_body;
    proxy_temp_path {scratch}/proxy;
    fastcgi_temp_path {scratch}/fastcgi;
    uwsgi_temp_path {scratch}/uwsgi;
    scgi_temp_path {scratch}/scgi;
    keepalive_requests 100000;
    keepalive_timeout 30;
    sendfile on;
    tcp_nopush on;
    tcp_nodelay on;
    server {{
        listen 127.0.0.1:{self.port} reuseport;
        location = /plaintext {{ default_type text/plain; return 200 'Hello, World!\\n'; }}
        location / {{ root {root}; }}
    }}
}}
"""
            path = scratch / "nginx.conf"
            self.command = [binary, "-p", str(scratch), "-c", str(path)]
        path.write_text(self.config)
        if cpus:
            self.command = ["taskset", "-c", cpus, *self.command]

    def start(self):
        self.log = (self.scratch / "server.log").open("w+")
        self.proc = subprocess.Popen(self.command, stdout=self.log, stderr=self.log,
                                     start_new_session=True)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=.2):
                    return
            except OSError:
                time.sleep(.02)
        self.log.flush()
        raise RuntimeError("Server failed to start: " + (self.scratch / "server.log").read_text())

    def stop(self):
        if self.proc:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(self.proc.pid, signal.SIGKILL)
                self.proc.wait()
            except ProcessLookupError:
                pass
        if self.log:
            self.log.close()


def run_wrk(server, args, script, duration, output):
    command = [args.wrk_bin, "-t", str(args.threads), "-c", str(args.concurrency),
               "-d", f"{duration}s", "--latency", "-s", str(script),
               f"http://127.0.0.1:{server.port}"]
    if args.client_cpus:
        command = ["taskset", "-c", args.client_cpus, *command]
    before = process_snapshot(server.proc.pid)
    client_before = resource.getrusage(resource.RUSAGE_CHILDREN)
    started = time.monotonic()
    peak_rss = before["rss_kib"]
    with output.open("w+") as log:
        client = subprocess.Popen(command, stdout=log, stderr=log)
        try:
            while client.poll() is None:
                if server.proc.poll() is not None:
                    raise RuntimeError("Server exited during load")
                if time.monotonic() - started > duration + 15:
                    raise TimeoutError("wrk exceeded its deadline")
                peak_rss = max(peak_rss, process_snapshot(server.proc.pid)["rss_kib"])
                time.sleep(.05)
        finally:
            if client.poll() is None:
                client.kill()
            client.wait()
    after = process_snapshot(server.proc.pid)
    client_after = resource.getrusage(resource.RUSAGE_CHILDREN)
    elapsed = time.monotonic() - started
    if client.returncode:
        raise RuntimeError(f"wrk exited {client.returncode}; see {output}")
    data = parse_wrk_output(output.read_text())
    data.update(command=command, raw_output=output.name,
                peak_rss_kib=max(peak_rss, after["rss_kib"]),
                server_cpu_seconds=after["cpu_seconds"] - before["cpu_seconds"],
                client_cpu_seconds=(client_after.ru_utime + client_after.ru_stime
                                    - client_before.ru_utime - client_before.ru_stime),
                wall_seconds=elapsed)
    data["valid"] = data["requests"] > 0 and data["rps"] > 0 and not (data["socket_errors"] or data["http_errors"])
    return data


def make_script(path, paths):
    # Formatting requests in advance avoids Lua allocation on each request.
    path.write_text("local requests = {}\nfunction init(args)\nrequests = {" + ",".join(
        'wrk.format("GET", ' + json.dumps(item) + ')' for item in paths)
        + "}\nend\nlocal next_request = 0\nfunction request()\n"
        + "  next_request = next_request % #requests + 1\n"
        + "  return requests[next_request]\nend\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--edvin-bin", default="./edvin")
    parser.add_argument("--baseline-bin", help="compare two Edvin builds instead of nginx")
    parser.add_argument("--nginx-bin", default="nginx")
    parser.add_argument("--wrk-bin", default="wrk")
    parser.add_argument("--compiler", default="../edva/edva")
    parser.add_argument("--build-command", default="not recorded", help="exact command used to build candidate")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--duration", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--workloads", nargs="+", choices=WORKLOADS, default=list(WORKLOADS))
    parser.add_argument("--server-cpus", help="taskset CPU list, identical for both servers")
    parser.add_argument("--client-cpus", help="taskset CPU list; use separate physical cores")
    parser.add_argument("--max-regression-percent", type=float, help="fail if candidate median throughput regresses beyond this threshold")
    parser.add_argument("--output", default="bench/runs/" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    args = parser.parse_args()
    if min(args.workers, args.concurrency, args.threads, args.duration, args.warmup, args.repeats) < 1:
        parser.error("counts and durations must be positive")
    if args.threads > args.concurrency:
        parser.error("threads cannot exceed concurrency")
    if args.max_regression_percent is not None and (not args.baseline_bin or not 0 <= args.max_regression_percent < 100):
        parser.error("regression gate requires --baseline-bin and a percentage in [0, 100)")
    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    for name in ["edvin_bin", "wrk_bin", "baseline_bin" if args.baseline_bin else "nginx_bin"]:
        value = getattr(args, name)
        resolved = shutil.which(value)
        if not resolved:
            parser.error(f"executable not found: {value}")
        setattr(args, name, str(Path(resolved).resolve()))
    compiler = Path(args.compiler).resolve()
    cpu = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                if line.startswith("model name")), "unknown")
    report = {"schema_version": 1, "created_utc": datetime.now(timezone.utc).isoformat(),
              "environment": {"platform": platform.platform(), "cpu": cpu,
                  "allowed_cpus": sorted(os.sched_getaffinity(0)), "nofile": resource.getrlimit(resource.RLIMIT_NOFILE),
                  "repository": repo_info(ROOT), "compiler_repository": repo_info(compiler.parent),
                  "compiler_sha256": file_hash(compiler) if compiler.is_file() else None,
                  "harness_sha256": file_hash(__file__),
                  "project_config": (ROOT / "edva.ccl").read_text(),
                  "lockfile": (ROOT / "edva.lock.ccl").read_text(),
                  "wrk_version": command_output([args.wrk_bin, "--version"]),
                  "candidate_ir": ir_provenance(output)},
              "settings": vars(args), "binaries": {}, "fixtures": {
                  path: {"bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
                  for path, body in BODIES.items()}, "runs": [], "summary": [], "valid": False}
    targets = {"candidate": (args.edvin_bin, "edvin"),
               "baseline": (args.baseline_bin, "edvin") if args.baseline_bin else (args.nginx_bin, "nginx")}
    for label, (binary, kind) in targets.items():
        report["binaries"][label] = {"path": binary, "kind": kind, "sha256": file_hash(binary),
                                     "version": command_output([binary, "--version" if kind == "edvin" else "-v"])}
    try:
        with tempfile.TemporaryDirectory(prefix="edvin-comparison-") as temporary:
            root = Path(temporary)
            # nginx may drop privileges when launched as root.
            root.chmod(0o755)
            for path, body in BODIES.items():
                if path != "/plaintext":
                    (root / path[1:]).write_bytes(body)
            for workload in args.workloads:
                script = output / f"{workload}.lua"
                make_script(script, WORKLOADS[workload])
                for repetition in range(args.repeats):
                    order = ["baseline", "candidate"] if repetition % 2 == 0 else ["candidate", "baseline"]
                    for label in order:
                        stem = f"{workload}-{repetition + 1}-{label}"
                        scratch = root / stem
                        scratch.mkdir()
                        server = Server(*targets[label], args.workers, root, scratch, args.server_cpus)
                        (output / f"{stem}.conf").write_text(server.config)
                        try:
                            server.start()
                            for path in WORKLOADS[workload]:
                                validate_response(server.port, path, BODIES[path])
                            warmup = run_wrk(server, args, script, args.warmup, output / f"{stem}-warmup.txt")
                            if not warmup["valid"]:
                                raise RuntimeError(f"Invalid warmup: {stem}")
                            data = run_wrk(server, args, script, args.duration, output / f"{stem}.txt")
                            for path in WORKLOADS[workload]:
                                validate_response(server.port, path, BODIES[path])
                            data.update(label=label, workload=workload, repetition=repetition + 1,
                                        server_command=server.command, config=f"{stem}.conf", warmup=warmup)
                            report["runs"].append(data)
                            print(f"{stem}: {data['rps']:,.0f} req/s, p99 {data['p99']}, valid={data['valid']}", flush=True)
                            if not data["valid"]:
                                raise RuntimeError(f"Invalid measurement: {stem}")
                        finally:
                            server.stop()
                            log = scratch / "server.log"
                            if log.exists():
                                shutil.copyfile(log, output / f"{stem}-server.log")
            for workload in args.workloads:
                rates = {label: [run["rps"] for run in report["runs"]
                                  if run["label"] == label and run["workload"] == workload]
                         for label in targets}
                medians = {label: statistics.median(values) for label, values in rates.items()}
                delta = 100 * (medians["candidate"] / medians["baseline"] - 1)
                report["summary"].append({"workload": workload, "median_rps": medians,
                                          "range_rps": {label: [min(values), max(values)] for label, values in rates.items()},
                                          "candidate_delta_percent": delta})
            report["valid"] = True
            report["regression_gate_passed"] = (None if args.max_regression_percent is None else all(
                item["candidate_delta_percent"] >= -args.max_regression_percent for item in report["summary"]))
    except Exception as error:
        report["error"] = str(error)
        print(f"Benchmark failed: {error}", flush=True)
    finally:
        (output / "results.json").write_text(json.dumps(report, indent=2) + "\n")
        print(f"Saved {output / 'results.json'}", flush=True)
    return 0 if report["valid"] and report.get("regression_gate_passed") is not False else 1


if __name__ == "__main__":
    raise SystemExit(main())
