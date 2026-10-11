#!/usr/bin/env python3
"""Render a comparison artifact without supplying unmeasured claims or machine details."""
import argparse
import json
from pathlib import Path


def render(report):
    if not isinstance(report, dict) or report.get("schema_version") != 1:
        raise ValueError("Expected schema_version 1; historical arrays lack reproducibility metadata")
    settings, environment = report["settings"], report["environment"]
    gate = report.get("regression_gate_passed")
    gate_label = "not configured" if gate is None else str(gate)
    lines = ["# Warm-cache benchmark comparison", "", f"Recorded: {report['created_utc']}", "",
             f"Measurement valid: **{report['valid']}**. Regression gate passed: **{gate_label}**.", "",
             f"- Host: {environment['cpu']}; {environment['platform']}",
             f"- Allowed CPUs: {environment['allowed_cpus']}",
             f"- Server CPUs: {settings['server_cpus'] or 'not pinned'}; client CPUs: {settings['client_cpus'] or 'not pinned'}",
             f"- Workers: {settings['workers']}; connections: {settings['concurrency']}; wrk threads: {settings['threads']}",
             f"- Warmup: {settings['warmup']}s; measurement: {settings['duration']}s; repetitions: {settings['repeats']}",
             f"- Build command supplied by operator: `{settings['build_command']}`", ""]
    for label, binary in report["binaries"].items():
        lines += [f"- {label}: `{binary['path']}`, SHA-256 `{binary['sha256']}`"]
    if report.get("error"):
        lines += ["", f"Failure: {report['error']}"]
    lines += ["", "| Workload | Candidate median req/s (range) | Baseline median req/s (range) | Change |",
              "| --- | ---: | ---: | ---: |"]
    for item in report["summary"]:
        def rate(label):
            lo, hi = item["range_rps"][label]
            return f"{item['median_rps'][label]:,.0f} ({lo:,.0f}–{hi:,.0f})"
        lines.append(f"| {item['workload']} | {rate('candidate')} | {rate('baseline')} | {item['candidate_delta_percent']:+.1f}% |")
    lines += ["", "| Workload | Repetition | Server | req/s | p50 | p99 | Socket / HTTP errors | Peak RSS KiB | Server / client CPU seconds |",
              "| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for run in report["runs"]:
        lines.append(f"| {run['workload']} | {run['repetition']} | {run['label']} | {run['rps']:,.0f} | {run['p50']} | {run['p99']} | {run['socket_errors']} / {run['http_errors']} | {run['peak_rss_kib']} | {run['server_cpu_seconds']:.2f} / {run['client_cpu_seconds']:.2f} |")
    lines += ["", "Both servers run separately, with order reversed on alternate repetitions. "
              "Fixtures are deterministic; exact bodies, status, and Content-Length are checked before warmup and after measurement. "
              "Timed wrk runs count HTTP/socket errors but do not validate every response body. "
              "Mixed traffic cycles equally through plaintext, 1 KiB, and 64 KiB requests per client thread.", "",
              "These are warm-cache, closed-loop loopback measurements. Raw wrk percentiles are not corrected for coordinated omission. "
              "RSS sums count shared pages per process. CPU samples cover the process tree and load generator; "
              "they do not establish that the client or memory bandwidth is unconstrained. "
              "Short or unpinned runs are exploratory, not production capacity estimates. "
              "See results.json and adjacent raw output/configuration files for provenance.", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="results.json from nginx_comparison.py")
    parser.add_argument("--output", type=Path, help="default: REPORT.md beside input")
    args = parser.parse_args()
    output = args.output or args.input.with_name("REPORT.md")
    output.write_text(render(json.loads(args.input.read_text())))
    print(output)


if __name__ == "__main__":
    main()
