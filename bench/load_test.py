#!/usr/bin/env python3
"""
bench/load_test.py - Concurrency and throughput benchmark for Edvin web server.
Tests concurrent keep-alive connections and measures requests/sec and latency.
"""

import asyncio
import time
import sys
import resource

# Ensure high open file limit
try:
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = min(hard, 65536)
    if soft < target:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
except Exception as e:
    print(f"Warning: could not raise NOFILE limit: {e}")

async def client_worker(worker_id, host, port, path, num_requests, results, latencies):
    try:
        reader, writer = await asyncio.open_connection(host, port)
        req = f"GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: keep-alive\r\n\r\n".encode()
        for _ in range(num_requests):
            t0 = time.perf_counter()
            writer.write(req)
            await writer.drain()
            resp = await reader.readuntil(b"\r\n\r\n")
            # Parse Content-Length to read body if present
            cl = 0
            for line in resp.decode(errors="ignore").split("\r\n"):
                if line.lower().startswith("content-length:"):
                    cl = int(line.split(":")[1].strip())
            if cl > 0:
                _ = await reader.readexactly(cl)
            t1 = time.perf_counter()
            latencies.append((t1 - t0) * 1000.0) # in ms
            results["success"] += 1
        writer.close()
        await writer.wait_closed()
    except Exception as e:
        results["failed"] += 1

async def run_benchmark(host="127.0.0.1", port=8080, path="/plaintext", concurrency=100, total_requests=10000):
    print(f"Running benchmark against http://{host}:{port}{path}")
    print(f"  Concurrency: {concurrency} workers")
    print(f"  Total requests: {total_requests}")

    requests_per_worker = total_requests // concurrency
    results = {"success": 0, "failed": 0}
    latencies = []

    start_time = time.perf_counter()
    tasks = [
        client_worker(i, host, port, path, requests_per_worker, results, latencies)
        for i in range(concurrency)
    ]
    await asyncio.gather(*tasks)
    total_time = time.perf_counter() - start_time

    rps = results["success"] / total_time if total_time > 0 else 0
    latencies.sort()
    p50 = latencies[int(len(latencies) * 0.50)] if latencies else 0
    p95 = latencies[int(len(latencies) * 0.95)] if latencies else 0
    p99 = latencies[int(len(latencies) * 0.99)] if latencies else 0

    print("\n--- Benchmark Results ---")
    print(f"  Completed requests: {results['success']}")
    print(f"  Failed requests:    {results['failed']}")
    print(f"  Total time:         {total_time:.3f} s")
    print(f"  Throughput:         {rps:.1f} requests/sec")
    print(f"  Latency (p50):      {p50:.2f} ms")
    print(f"  Latency (p95):      {p95:.2f} ms")
    print(f"  Latency (p99):      {p99:.2f} ms")

async def hold_connections(host="127.0.0.1", port=8080, target_conns=1000):
    print(f"\nTesting concurrent idle connections: target = {target_conns}...")
    connections = []
    failed = 0
    for i in range(target_conns):
        try:
            reader, writer = await asyncio.open_connection(host, port)
            connections.append((reader, writer))
            if (i + 1) % 500 == 0:
                print(f"  Established {i + 1} connections...")
        except Exception as e:
            failed += 1
            if failed > 10:
                print(f"  Aborting after {failed} failures: {e}")
                break

    print(f"Successfully held {len(connections)} concurrent idle connections (failed: {failed})")
    # Verify a request on one of them
    if connections:
        r, w = connections[0]
        w.write(b"GET /plaintext HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        await w.drain()
        resp = await r.readuntil(b"\r\n\r\n")
        assert b"200 OK" in resp, "Held connection responsive"
        print("  Verified connection is alive and responsive!")

    # Close all
    for r, w in connections:
        w.close()
    await asyncio.sleep(0.1)
    print("  All connections cleanly closed.")

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    asyncio.run(run_benchmark(port=port, concurrency=100, total_requests=10000))
    asyncio.run(hold_connections(port=port, target_conns=2000))
