#!/usr/bin/env python3
"""Validated HTTP/1.1 load/churn checks, not a maximum-throughput generator.

  python3 bench/load_test.py 8080 --warmup 3 --duration 30
  python3 bench/load_test.py 8080 --requests 20000 --per-connection 1
"""

import argparse
import asyncio
from collections import Counter
import json
import resource
import time


async def close_writer(writer, timeout):
    if writer is not None:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), timeout)
        except (OSError, asyncio.TimeoutError):
            pass


async def read_response(reader, expected_status, expected_body):
    head = await reader.readuntil(b"\r\n\r\n")
    lines = head[:-4].split(b"\r\n")
    status = int(lines[0].split(b" ")[1])
    headers = {}
    for line in lines[1:]:
        name, value = line.split(b":", 1)
        name = name.lower()
        if name in headers:
            raise ValueError("duplicate response header")
        headers[name] = value.strip()
    if status != expected_status:
        raise ValueError(f"unexpected HTTP status {status}")
    if b"transfer-encoding" in headers:
        raise ValueError("benchmark requires Content-Length framing")
    length = int(headers[b"content-length"])
    if length != len(expected_body):
        raise ValueError(f"unexpected Content-Length {length}")
    body = await reader.readexactly(length)
    if body != expected_body:
        raise ValueError("unexpected response body")
    return headers.get(b"connection", b"").lower() == b"close"


async def exercise(args, *, duration=0, requests=0):
    stats, errors, latencies = Counter(), Counter(), []
    request = (f"GET {args.path} HTTP/1.1\r\nHost: {args.host}\r\n"
               "Connection: keep-alive\r\n\r\n").encode("ascii")
    started, cpu_started = time.perf_counter(), time.process_time()
    deadline = started + duration if duration else float("inf")

    async def worker(budget):
        reader = writer = None
        on_connection = completed = 0
        try:
            while time.perf_counter() < deadline and (duration or completed < budget):
                if writer is None:
                    try:
                        reader, writer = await asyncio.wait_for(
                            asyncio.open_connection(args.host, args.port), args.timeout)
                        stats["connections"] += 1
                        on_connection = 0
                    except (OSError, asyncio.TimeoutError) as error:
                        stats["connection_failures"] += 1
                        errors[type(error).__name__ + ": " + str(error)] += 1
                        # Report unattempted work instead of spinning on refusal.
                        break
                t0 = time.perf_counter()
                stats["attempted"] += 1
                completed += 1
                try:
                    async def exchange():
                        writer.write(request)
                        await writer.drain()
                        return await read_response(reader, args.status, args.body)

                    close = await asyncio.wait_for(exchange(), args.timeout)
                    latencies.append((time.perf_counter() - t0) * 1000)
                    stats["success"] += 1
                    on_connection += 1
                    if close or on_connection >= args.per_connection:
                        await close_writer(writer, args.timeout)
                        writer = None
                except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError,
                        asyncio.LimitOverrunError, ValueError, KeyError, IndexError) as error:
                    stats["request_failures"] += 1
                    errors[type(error).__name__ + ": " + str(error)] += 1
                    await close_writer(writer, args.timeout)
                    writer = None
        finally:
            await close_writer(writer, args.timeout)

    # Preserve the remainder instead of silently dropping requests.
    budgets = [requests // args.concurrency + (i < requests % args.concurrency)
               for i in range(args.concurrency)]
    await asyncio.gather(*(worker(budget) for budget in budgets))
    elapsed = time.perf_counter() - started
    cpu = time.process_time() - cpu_started
    latencies.sort()

    def percentile(fraction):
        return latencies[min(int(len(latencies) * fraction), len(latencies) - 1)] if latencies else 0

    return {
        "attempted": stats["attempted"], "success": stats["success"],
        "request_failures": stats["request_failures"],
        "connection_failures": stats["connection_failures"],
        "unattempted": max(0, requests - stats["attempted"]) if not duration else 0,
        "connections": stats["connections"], "seconds": elapsed,
        "requests_per_second": stats["success"] / elapsed,
        "p50_ms": percentile(.50), "p95_ms": percentile(.95), "p99_ms": percentile(.99),
        "client_cpu_percent_of_one_core": 100 * cpu / elapsed,
        "errors": dict(errors),
    }


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", nargs="?", type=int, default=8080)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--path", default="/plaintext")
    parser.add_argument("--status", type=int, default=200)
    parser.add_argument("--body", default="Hello, World!\n", help="exact expected UTF-8 body")
    parser.add_argument("--concurrency", type=int, default=100)
    parser.add_argument("--requests", type=int, default=10000)
    parser.add_argument("--duration", type=float, default=0, help="seconds; overrides --requests")
    parser.add_argument("--warmup", type=float, default=0)
    parser.add_argument("--timeout", type=float, default=5)
    parser.add_argument("--per-connection", type=int, default=1000,
                        help="reconnect after this many responses; use 1 for churn")
    args = parser.parse_args()
    if min(args.concurrency, args.requests, args.per_connection) <= 0:
        parser.error("concurrency, requests, and per-connection must be positive")
    if args.duration < 0 or args.warmup < 0 or args.timeout <= 0:
        parser.error("duration/warmup must be nonnegative and timeout positive")
    if any(c in args.path + args.host for c in "\r\n "):
        parser.error("host/path must not contain spaces or newlines")
    args.body = args.body.encode("utf-8")
    return args


def failed(result):
    return bool(result["request_failures"] or result["connection_failures"]
                or result["unattempted"] or not result["success"])


async def main(args):
    if args.warmup:
        warmup = await exercise(args, duration=args.warmup)
        if failed(warmup):
            print(json.dumps({"warmup_failed": warmup}, indent=2))
            return 1
    result = await exercise(args, duration=args.duration, requests=args.requests)
    print(json.dumps(result, indent=2))
    return int(failed(result))


if __name__ == "__main__":
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < min(hard, 65536):
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(hard, 65536), hard))
    raise SystemExit(asyncio.run(main(parse_args())))
