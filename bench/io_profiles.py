#!/usr/bin/env python3
"""I/O profiles for Edvin vs nginx (or another Edvin build): slow readers and cold reads.

slow-readers: N throttled clients download a large file through small receive
    buffers while wrk drives medium-file traffic. Reports wrk throughput/latency
    and the number of completed, byte-verified slow downloads.
cold-reads:   a background thread evicts a disk-backed fixture set with
    posix_fadvise(POSIX_FADV_DONTNEED) while wrk cycles through it. Residency is
    sampled with fincore. This is a stress mix, not a pure cold-storage test.

Fixtures live under --root-dir, which must be on a disk filesystem: /tmp is often
tmpfs, where page cache cannot be evicted. No global caches are dropped.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import nginx_comparison as nc  # noqa: E402

LARGE = bytes(range(256)) * 4096          # 1 MiB, served to slow readers
MEDIUM = nc.BODIES["/medium.txt"]         # 64 KiB fast-client traffic
COLD_COUNT = 64
COLD_SIZE = 256 * 1024


def cold_path(index):
    return f"/cold/{index:03d}.bin"


def cold_body(index):
    # Distinct content per file so an exact-body check catches mixed-up reads.
    return hashlib.sha256(str(index).encode()).digest() * (COLD_SIZE // 32)


def slow_reader(port, path, expected, stop, stats, pace_bytes, pace_sleep):
    """Repeatedly download `path` slowly; count only fully received, exact bodies."""
    while not stop.is_set():
        sock = None
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            sock.settimeout(60)
            sock.connect(("127.0.0.1", port))
            sock.sendall(f"GET {path} HTTP/1.1\r\nHost: localhost\r\n\r\n".encode())
            buffer = b""
            while b"\r\n\r\n" not in buffer:
                chunk = sock.recv(4096)
                if not chunk:
                    raise ConnectionError("closed before headers")
                buffer += chunk
            head, body = buffer.split(b"\r\n\r\n", 1)
            status_ok = head.split(b"\r\n", 1)[0].endswith(b" 200 OK")
            length_ok = f"Content-Length: {len(expected)}".encode() in head
            if not (status_ok and length_ok):
                stats["invalid"] += 1
                return
            while len(body) < len(expected) and not stop.is_set():
                chunk = sock.recv(pace_bytes)
                if not chunk:
                    break
                body += chunk
                time.sleep(pace_sleep)
            if len(body) == len(expected):
                if body == expected:
                    stats["completed"] += 1
                    stats["bytes"] += len(body)
                else:
                    stats["invalid"] += 1
                    return
            # A cut-off download at shutdown is not counted either way.
        except OSError:
            stats["errors"] += 1
            time.sleep(0.05)
        finally:
            if sock is not None:
                sock.close()


def evictor(paths, stop, stats, period):
    """Evict every file in `paths` repeatedly; count evictions and failures."""
    while not stop.is_set():
        for path in paths:
            try:
                fd = os.open(path, os.O_RDONLY)
                try:
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                finally:
                    os.close(fd)
                stats["evictions"] += 1
            except OSError:
                stats["failures"] += 1
        stop.wait(period)


def resident_fraction(paths):
    """Fraction of bytes resident in page cache for `paths`, via fincore; None if unavailable."""
    if not shutil.which("fincore"):
        return None
    result = subprocess.run(["fincore", "--bytes", "--noheadings", "--output", "RES,SIZE", *map(str, paths)],
                            capture_output=True, text=True)
    resident = total = 0
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[0].isdigit() and fields[1].isdigit():
            resident += int(fields[0])
            total += int(fields[1])
    return resident / total if total else None


def make_fixtures(root):
    (root / "large.bin").write_bytes(LARGE)
    (root / "medium.txt").write_bytes(MEDIUM)
    (root / "cold").mkdir()
    for index in range(COLD_COUNT):
        (root / "cold" / f"{index:03d}.bin").write_bytes(cold_body(index))
    # Flush so eviction starts from clean pages; dirty pages cannot be dropped.
    os.sync()


def run_profile(profile, server, args, script, paths_to_validate, root):
    """Run one server under the profile. Returns (wrk warmup data, wrk measured data, background stats)."""
    stop = threading.Event()
    cold_paths = [root / cold_path(i)[1:] for i in range(COLD_COUNT)]
    threads, stats = [], {}
    if profile == "slow-readers":
        stats = {"completed": 0, "bytes": 0, "errors": 0, "invalid": 0}
        for _ in range(args.slow_readers):
            # Each reader gets its own counters so updates never race.
            local = {"completed": 0, "bytes": 0, "errors": 0, "invalid": 0}
            threads.append((threading.Thread(target=slow_reader, args=(
                server.port, "/large.bin", LARGE, stop, local, args.pace_bytes, args.pace_ms / 1000),
                daemon=True), local))
    else:
        stats = {"evictions": 0, "failures": 0}
        threads.append((threading.Thread(target=evictor, args=(
            cold_paths, stop, stats, args.evict_period),
            daemon=True), None))
    for thread, _ in threads:
        thread.start()
    time.sleep(1.0)  # let background load establish before timing
    try:
        warmup = nc.run_wrk(server, args, script, args.warmup, paths_to_validate["warmup"])
        if not warmup["valid"]:
            raise RuntimeError("Invalid warmup")
        resident = None
        samples = []
        sampler = None
        if profile == "cold-reads":
            # Residency varies during the run, so sample it rather than reading it once.
            def sample():
                while not stop.wait(0.5):
                    value = resident_fraction(cold_paths)
                    if value is not None:
                        samples.append(value)
            sampler = threading.Thread(target=sample, daemon=True)
            sampler.start()
        measured = None
        try:
            measured = nc.run_wrk(server, args, script, args.duration, paths_to_validate["measure"])
        finally:
            stop.set()
            if sampler:
                sampler.join(timeout=5)
        if samples:
            resident = statistics.mean(samples)
    finally:
        stop.set()
        for thread, _ in threads:
            thread.join(timeout=30)
    if profile == "slow-readers":
        for _, local in threads:
            for key in stats:
                stats[key] += local[key]
    return warmup, measured, stats, resident


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("profile", choices=["slow-readers", "cold-reads"])
    parser.add_argument("--edvin-bin", default="./edvin")
    parser.add_argument("--baseline-bin", help="compare two Edvin builds instead of nginx")
    parser.add_argument("--nginx-bin", default="nginx")
    parser.add_argument("--wrk-bin", default="wrk")
    parser.add_argument("--root-dir", default=str(Path.home() / ".cache" / "edvin-bench"),
                        help="disk-backed directory for fixtures and scratch files")
    parser.add_argument("--build-command", default="not recorded")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--threads", type=int, default=2)
    parser.add_argument("--duration", type=int, default=10)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--repeats", type=int, default=4)
    parser.add_argument("--slow-readers", type=int, default=8)
    parser.add_argument("--pace-bytes", type=int, default=4096, help="bytes per slow-reader recv")
    parser.add_argument("--pace-ms", type=float, default=20, help="sleep after each slow-reader recv")
    parser.add_argument("--evict-period", type=float, default=0.1, help="seconds between full cold-set eviction passes")
    parser.add_argument("--server-cpus")
    parser.add_argument("--client-cpus")
    parser.add_argument("--output", default="bench/runs/io-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    args = parser.parse_args()
    if min(args.workers, args.concurrency, args.threads, args.duration, args.warmup, args.repeats) < 1:
        parser.error("counts and durations must be positive")
    if args.threads > args.concurrency:
        parser.error("threads cannot exceed concurrency")
    if args.profile == "slow-readers" and args.slow_readers < 1:
        parser.error("--slow-readers must be positive")

    output = Path(args.output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    root_dir = Path(args.root_dir).resolve()
    root_dir.mkdir(parents=True, exist_ok=True)
    for name in ["edvin_bin", "wrk_bin", "baseline_bin" if args.baseline_bin else "nginx_bin"]:
        value = getattr(args, name)
        resolved = shutil.which(value) if value else None
        if not resolved:
            parser.error(f"executable not found: {value}")
        setattr(args, name, str(Path(resolved).resolve()))

    fs_type = subprocess.run(["df", "-T", str(root_dir)], capture_output=True, text=True).stdout.splitlines()[-1].split()[1]
    if fs_type == "tmpfs":
        parser.error(f"{root_dir} is tmpfs; choose a disk-backed --root-dir")

    targets = {"candidate": (args.edvin_bin, "edvin"),
               "baseline": (args.baseline_bin, "edvin") if args.baseline_bin else (args.nginx_bin, "nginx")}
    report = {"schema_version": 1, "profile": args.profile,
              "created_utc": datetime.now(timezone.utc).isoformat(),
              "environment": {"platform": os.uname().release, "root_fs": fs_type,
                              "allowed_cpus": sorted(os.sched_getaffinity(0)),
                              "repository": nc.repo_info(nc.ROOT),
                              "harness_sha256": nc.file_hash(__file__),
                              "candidate_ir": nc.ir_provenance(output),
                              "wrk_version": nc.command_output([args.wrk_bin, "--version"])},
              "settings": vars(args),
              "binaries": {label: {"path": binary, "kind": kind, "sha256": nc.file_hash(binary)}
                           for label, (binary, kind) in targets.items()},
              "runs": [], "summary": [], "valid": False}

    try:
        with tempfile.TemporaryDirectory(prefix="io-profile-", dir=root_dir) as temporary:
            root = Path(temporary)
            root.chmod(0o755)
            make_fixtures(root)
            if args.profile == "slow-readers":
                workload_paths = ["/medium.txt"]
                fast_script = output / "fast.lua"
                nc.make_script(fast_script, workload_paths)
                validation_paths = {"/medium.txt": MEDIUM, "/large.bin": LARGE}
            else:
                workload_paths = [cold_path(i) for i in range(COLD_COUNT)]
                fast_script = output / "cold.lua"
                nc.make_script(fast_script, workload_paths)
                validation_paths = {cold_path(i): cold_body(i) for i in range(COLD_COUNT)}

            for repetition in range(args.repeats):
                order = ["baseline", "candidate"] if repetition % 2 == 0 else ["candidate", "baseline"]
                for label in order:
                    stem = f"{args.profile}-{repetition + 1}-{label}"
                    scratch = root / stem
                    scratch.mkdir()
                    server = nc.Server(*targets[label], args.workers, root, scratch, args.server_cpus)
                    (output / f"{stem}.conf").write_text(server.config)
                    try:
                        server.start()
                        for path, body in validation_paths.items():
                            nc.validate_response(server.port, path, body)
                        warm_file = output / f"{stem}-warmup.txt"
                        measure_file = output / f"{stem}.txt"
                        warmup, measured, background, resident = run_profile(
                            args.profile, server, args, fast_script, {"warmup": warm_file, "measure": measure_file}, root)
                        for path, body in validation_paths.items():
                            nc.validate_response(server.port, path, body)
                        valid = measured["valid"] and (args.profile != "slow-readers" or background["invalid"] == 0)
                        run = dict(measured, label=label, repetition=repetition + 1, stem=stem,
                                   warmup=warmup, background=background, resident_fraction=resident,
                                   server_command=server.command, config=f"{stem}.conf", valid=valid)
                        report["runs"].append(run)
                        print(f"{stem}: {measured['rps']:,.0f} req/s, p99 {measured['p99']}, "
                              f"background={background}, resident={resident}, valid={valid}", flush=True)
                        if not valid:
                            raise RuntimeError(f"Invalid measurement: {stem}")
                    finally:
                        server.stop()
                        log = scratch / "server.log"
                        if log.exists():
                            shutil.copyfile(log, output / f"{stem}-server.log")

            for label in targets:
                values = [run["rps"] for run in report["runs"] if run["label"] == label]
                report.setdefault("medians", {})[label] = statistics.median(values)
                report.setdefault("ranges", {})[label] = [min(values), max(values)]
            report["summary"].append({
                "profile": args.profile,
                "candidate_delta_percent": 100 * (report["medians"]["candidate"] / report["medians"]["baseline"] - 1)})
            report["valid"] = True
    except Exception as error:
        report["error"] = str(error)
        print(f"Benchmark failed: {error}", flush=True)
    finally:
        (output / "results.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
        print(f"Saved {output / 'results.json'}", flush=True)
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
