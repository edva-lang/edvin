#!/usr/bin/env nu
# bench/bench_vs_nginx.nu - Benchmark Edvin vs Nginx vs H2O using wrk

def parse_wrk [output: string] {
  let lines = ($output | lines)
  
  let req_sec_line = ($lines | where ($it | str contains "Requests/sec:") | first | default "")
  let req_sec = if ($req_sec_line != "") {
    $req_sec_line | parse "Requests/sec:{rps}" | get 0.rps | str trim | into float
  } else { 0.0 }

  let transfer_line = ($lines | where ($it | str contains "Transfer/sec:") | first | default "")
  let transfer = if ($transfer_line != "") {
    $transfer_line | parse "Transfer/sec:{rate}" | get 0.rate | str trim
  } else { "" }

  let lat_50_line = ($lines | where ($it | str contains "50%") | first | default "")
  let p50 = if ($lat_50_line != "") { $lat_50_line | str trim | split row -r '\s+' | get 1 } else { "" }

  let lat_90_line = ($lines | where ($it | str contains "90%") | first | default "")
  let p90 = if ($lat_90_line != "") { $lat_90_line | str trim | split row -r '\s+' | get 1 } else { "" }

  let lat_99_line = ($lines | where ($it | str contains "99%") | first | default "")
  let p99 = if ($lat_99_line != "") { $lat_99_line | str trim | split row -r '\s+' | get 1 } else { "" }

  let avg_lat_line = ($lines | where ($it | str trim | str starts-with "Latency") | first | default "")
  let avg_lat = if ($avg_lat_line != "") {
    $avg_lat_line | str trim | split row -r '\s+' | get 1
  } else { "" }

  {
    rps: $req_sec,
    transfer: $transfer,
    avg: $avg_lat,
    p50: $p50,
    p90: $p90,
    p99: $p99
  }
}

const WRK_BIN = "/nix/store/j70f03h3cygl2m14y8w7vc9h14ig9c2n-wrk-4.2.0/bin/wrk"
const NGINX_BIN = "/nix/store/6k4rgdzx05z7yk2l98r28p6wrbnlv63z-nginx-1.30.5/bin/nginx"
const H2O_BIN = "/nix/store/z132zi9d7z1xjdfq3vygsy8vg6ggczd2-h2o-2.3.0-rolling-2026-09-10/bin/h2o"
const UWS_BIN = "/home/ike/Z/edvin/bench/uwebsockets_server"

def run_wrk [url: string, threads: int, conns: int, dur: string] {
  let res = (bash -c $"ulimit -n 65536 && ($WRK_BIN) -t($threads) -c($conns) -d($dur) --latency ($url)" | complete)
  if $res.exit_code != 0 {
    print $"wrk stderr: ($res.stderr)"
  }
  parse_wrk $res.stdout
}

def cleanup [scratch_dir: string] {
  if (($scratch_dir + "/edvin.pid") | path exists) {
    let pid = (open $"($scratch_dir)/edvin.pid" | str trim)
    bash -c $"kill -TERM ($pid) 2>/dev/null || true"
  }
  bash -c $"($NGINX_BIN) -e ($scratch_dir)/error.log -c ($scratch_dir)/nginx.conf -s stop 2>/dev/null || true"
  if (($scratch_dir + "/h2o.pid") | path exists) {
    let hpid = (open $"($scratch_dir)/h2o.pid" | str trim)
    bash -c $"kill -TERM ($hpid) 2>/dev/null || true"
  }
  if (($scratch_dir + "/uwebsockets.pid") | path exists) {
    let upid = (open $"($scratch_dir)/uwebsockets.pid" | str trim)
    bash -c $"kill -TERM ($upid) 2>/dev/null || true"
  }
  bash -c "pkill -9 -x edvin 2>/dev/null || true"
  bash -c "pkill -9 -x nginx 2>/dev/null || true"
  bash -c "pkill -9 -x h2o 2>/dev/null || true"
  bash -c "pkill -9 -x uwebsockets_server 2>/dev/null || true"
}

def main [
  --duration (-d): string = "10s",
  --concurrency (-c): int = 100,
  --threads (-t): int = 4,
  --workers (-w): int = 4
] {
  print $"=== Edvin vs Nginx vs H2O vs uWebSockets Benchmark ==="
  print $"Settings: ($workers) workers, ($threads) wrk threads, ($concurrency) conns, ($duration) duration\n"

  let scratch_dir = "/tmp/edvin_bench_comparison"
  bash -c $"mkdir -p ($scratch_dir)"
  cleanup $scratch_dir
  sleep 500ms

  # 1. Prepare nginx config
  let nginx_conf = $"
pid ($scratch_dir)/nginx.pid;
error_log ($scratch_dir)/error.log warn;
worker_processes ($workers);
worker_rlimit_nofile 65536;

events {
    worker_connections 10240;
    use epoll;
}

http {
    access_log off;
    sendfile on;
    tcp_nopush on;
    tcp_nodelay on;
    keepalive_timeout 65;
    keepalive_requests 1000000;

    server {
        listen 127.0.0.1:8091;
        root /home/ike/Z/edvin/public;
        index index.html;

        location /plaintext {
            default_type text/plain;
            return 200 \"Hello, World!\n\";
        }

        location /json {
            default_type application/json;
            return 200 \"{\\\"message\\\":\\\"Hello, World!\\\"}\n\";
        }
    }
}
"
  $nginx_conf | save -f $"($scratch_dir)/nginx.conf"

  # 2. Prepare h2o config
  let h2o_conf = $"
num-threads: ($workers)
listen:
  host: 127.0.0.1
  port: 8092
hosts:
  \"127.0.0.1:8092\":
    paths:
      /:
        file.dir: /home/ike/Z/edvin/public
      /plaintext:
        mruby.handler: |
          Proc.new do |env|
            [200, {\"content-type\" => \"text/plain\"}, [\"Hello, World!\\n\"]]
          end
      /json:
        mruby.handler: |
          Proc.new do |env|
            [200, {\"content-type\" => \"application/json\"}, [\"{\\\"message\\\":\\\"Hello, World!\\\"}\\n\"]]
          end
"
  $h2o_conf | save -f $"($scratch_dir)/h2o.conf"

  # 3. Prepare edvin config with higher requests_per_connection and dedicated port 8090
  let edvin_ccl_orig = (open edvin.ccl)
  let edvin_ccl_bench = ($edvin_ccl_orig | str replace "port = 8080" "port = 8090" | str replace "max_body_size = 16777216" "max_body_size = 16777216\n  requests_per_connection = 1000000")
  $edvin_ccl_bench | save -f $"($scratch_dir)/edvin.ccl"

  # Start Nginx
  print "Starting Nginx on port 8091..."
  bash -c $"ulimit -n 65536 && ($NGINX_BIN) -e ($scratch_dir)/error.log -c ($scratch_dir)/nginx.conf"
  sleep 1sec

  # Start H2O
  print "Starting H2O on port 8092..."
  bash -c $"ulimit -n 65536 && ($H2O_BIN) -c ($scratch_dir)/h2o.conf > ($scratch_dir)/h2o.log 2>&1 & echo $! > ($scratch_dir)/h2o.pid"
  sleep 1sec

  # Start Edvin
  print "Starting Edvin on port 8090..."
  bash bench/start_edvin.sh $"($scratch_dir)/edvin.ccl" ($workers) $"($scratch_dir)/edvin.log" $"($scratch_dir)/edvin.pid"
  sleep 1sec

  # Start uWebSockets
  print "Starting uWebSockets on port 8093..."
  bash -c $"ulimit -n 65536 && ($UWS_BIN) --workers ($workers) --port 8093 --root /home/ike/Z/edvin/public > ($scratch_dir)/uwebsockets.log 2>&1 & echo $! > ($scratch_dir)/uwebsockets.pid"
  sleep 1sec

  let endpoints = [
    { name: "Plaintext (/plaintext)", path: "/plaintext" },
    { name: "Static HTML (/index.html)", path: "/index.html" },
    { name: "JSON (/json)", path: "/json" }
  ]

  let results = ($endpoints | each { |ep|
    print $"\n--- Benchmarking Endpoint: ($ep.name) ---"
    
    # 1. Edvin
    print "Warming up Edvin (2s)..."
    let _ = (run_wrk $"http://127.0.0.1:8090($ep.path)" $threads $concurrency "2s")
    print $"Benchmarking Edvin ($duration)..."
    let edvin_stats = (run_wrk $"http://127.0.0.1:8090($ep.path)" $threads $concurrency $duration)
    print $"Edvin:       ($edvin_stats.rps) req/s, avg lat: ($edvin_stats.avg), p99: ($edvin_stats.p99)"

    # 2. Nginx
    print "Warming up Nginx (2s)..."
    let _ = (run_wrk $"http://127.0.0.1:8091($ep.path)" $threads $concurrency "2s")
    print $"Benchmarking Nginx ($duration)..."
    let nginx_stats = (run_wrk $"http://127.0.0.1:8091($ep.path)" $threads $concurrency $duration)
    print $"Nginx:       ($nginx_stats.rps) req/s, avg lat: ($nginx_stats.avg), p99: ($nginx_stats.p99)"

    # 3. H2O
    print "Warming up H2O (2s)..."
    let _ = (run_wrk $"http://127.0.0.1:8092($ep.path)" $threads $concurrency "2s")
    print $"Benchmarking H2O ($duration)..."
    let h2o_stats = (run_wrk $"http://127.0.0.1:8092($ep.path)" $threads $concurrency $duration)
    print $"H2O:         ($h2o_stats.rps) req/s, avg lat: ($h2o_stats.avg), p99: ($h2o_stats.p99)"

    # 4. uWebSockets
    print "Warming up uWebSockets (2s)..."
    let _ = (run_wrk $"http://127.0.0.1:8093($ep.path)" $threads $concurrency "2s")
    print $"Benchmarking uWebSockets ($duration)..."
    let uws_stats = (run_wrk $"http://127.0.0.1:8093($ep.path)" $threads $concurrency $duration)
    print $"uWebSockets: ($uws_stats.rps) req/s, avg lat: ($uws_stats.avg), p99: ($uws_stats.p99)"

    [
      {
        endpoint: $ep.name,
        server: "Edvin",
        rps: $edvin_stats.rps,
        transfer: $edvin_stats.transfer,
        avg_lat: $edvin_stats.avg,
        p50: $edvin_stats.p50,
        p90: $edvin_stats.p90,
        p99: $edvin_stats.p99
      },
      {
        endpoint: $ep.name,
        server: "Nginx",
        rps: $nginx_stats.rps,
        transfer: $nginx_stats.transfer,
        avg_lat: $nginx_stats.avg,
        p50: $nginx_stats.p50,
        p90: $nginx_stats.p90,
        p99: $nginx_stats.p99
      },
      {
        endpoint: $ep.name,
        server: "H2O",
        rps: $h2o_stats.rps,
        transfer: $h2o_stats.transfer,
        avg_lat: $h2o_stats.avg,
        p50: $h2o_stats.p50,
        p90: $h2o_stats.p90,
        p99: $h2o_stats.p99
      },
      {
        endpoint: $ep.name,
        server: "uWebSockets",
        rps: $uws_stats.rps,
        transfer: $uws_stats.transfer,
        avg_lat: $uws_stats.avg,
        p50: $uws_stats.p50,
        p90: $uws_stats.p90,
        p99: $uws_stats.p99
      }
    ]
  } | flatten)

  # Shutdown
  print "\nShutting down servers..."
  cleanup $scratch_dir

  print "\n=== FINAL COMPARISON TABLE ==="
  $results | save -f $"($scratch_dir)/results_w($workers).json"
  print ($results | to md)
}
