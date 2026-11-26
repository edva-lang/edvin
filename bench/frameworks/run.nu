#!/usr/bin/env nu
# DVA-92: Reproducible realistic web framework benchmark runner (pure Nushell).
# Compares Edvin against Elysia (Bun), Atreugo (Go), ntex (Rust), plus documents
# tardy-org/zzz (Zig) and Lithium (C++) compatibility/limitations.

def cmd_ver [cmd: string, args: list<string>] {
    let r = (do -i { ^$cmd ...$args } | complete)
    if $r.exit_code == 0 {
        ($r.stdout + "\n" + $r.stderr) | lines | where {|l| ($l | str trim | str length) > 0 } | first | str trim
    } else {
        "unavailable"
    }
}

def tree_rss_kb [root_pid: int] {
    let ps_out = (^ps -eo pid=,ppid=,rss= | complete)
    if $ps_out.exit_code != 0 { return 0 }
    let rows = ($ps_out.stdout | lines | each {|l|
        let p = ($l | str trim | split row --regex '\s+')
        if ($p | length) >= 3 {
            { pid: ($p.0 | into int), ppid: ($p.1 | into int), rss: ($p.2 | into int) }
        } else { null }
    } | compact)
    let matched = ($rows | where {|r| $r.pid == $root_pid or $r.ppid == $root_pid })
    if ($matched | is-empty) { 0 } else { $matched | get rss | math sum }
}

def wait_health [url: string, timeout_ms: int] {
    let t0 = (date now)
    loop {
        let r = (^curl -sS -o /dev/null -w "%{http_code}" --max-time 1 $url | complete)
        if $r.exit_code == 0 and ($r.stdout | str trim) == "200" {
            return (((date now) - $t0) / 1ms | math round -p 2)
        }
        if (((date now) - $t0) / 1ms) > $timeout_ms {
            error make { msg: $"Timed out waiting for ($url)" }
        }
        sleep 20ms
    }
}

def start_server [
    fw: string
    root: string
    host: string
    port: int
    workers: int
    db_path: string
    up_port: int
    bun_bin: string
] {
    rm -f $db_path $"($db_path)-wal" $"($db_path)-shm"
    let log_file = $"/tmp/dva92_($fw)_($port).log"
    let pid_file = $"/tmp/dva92_($fw)_($port).pid"
    rm -f $log_file $pid_file

    let cmd = match $fw {
        "edvin" => $"taskset -c 0-3 ($root)/servers/edvin/edvin_bench --host ($host) --port ($port) --workers ($workers) --db ($db_path) --upstream-port ($up_port)"
        "elysia" => (if $workers == 1 {
            $"taskset -c 0-3 ($bun_bin) ($root)/servers/elysia/server.ts --host ($host) --port ($port) --db ($db_path) --upstream-port ($up_port)"
        } else {
            $"taskset -c 0-3 sh -c 'for i in $(seq 1 ($workers)); do ($bun_bin) ($root)/servers/elysia/server.ts --host ($host) --port ($port) --db ($db_path) --upstream-port ($up_port) & done; wait'"
        })
        "atreugo" => $"taskset -c 0-3 ($root)/servers/atreugo/atreugo_bench -host ($host) -port ($port) -workers ($workers) -db ($db_path) -upstream-port ($up_port)"
        "ntex" => $"taskset -c 0-3 ($root)/servers/ntex/target/release/edvin-bench-ntex --host ($host) --port ($port) --workers ($workers) --db ($db_path) --upstream-port ($up_port)"
        _ => { error make { msg: $"Unknown framework: ($fw)" } }
    }

    let sh_cmd = $"($cmd) >($log_file) 2>&1 & echo $! > ($pid_file)"
    ^sh -c $sh_cmd
    sleep 30ms
    let pid = (open --raw $pid_file | str trim | into int)
    let cold_ms = (wait_health $"http://127.0.0.1:($port)/health" 10000)
    { pid: $pid, cold_ms: $cold_ms, log: $log_file, pid_file: $pid_file }
}

def stop_server [srv: record] {
    ^pkill -P $srv.pid | complete | ignore
    ^kill $srv.pid | complete | ignore
    sleep 80ms
    ^pkill -9 -P $srv.pid | complete | ignore
    ^kill -9 $srv.pid | complete | ignore
    rm -f $srv.pid_file
}

def verify_endpoints [base: string, auth_hdr: string] {
    # 1. Plaintext
    let r1 = (^curl -sS -w "\n%{http_code}" $"($base)/plaintext" | complete)
    let l1 = ($r1.stdout | lines)
    if ($l1 | last) != "200" or (($l1 | first) != "Hello, World!") {
        error make { msg: $"plaintext check failed: ($r1.stdout)" }
    }
    # 2. JSON validate valid + invalid (422)
    let r2 = (^curl -sS -w "\n%{http_code}" -X POST -H "Content-Type: application/json" -d '{"title":"Trailhead","body":"Observation text"}' $"($base)/api/validate" | complete)
    let l2 = ($r2.stdout | lines)
    if ($l2 | last) != "200" or (not (($l2 | first) | str contains "Trailhead")) {
        error make { msg: $"validate 200 check failed: ($r2.stdout)" }
    }
    let r2b = (^curl -sS -w "\n%{http_code}" -X POST -H "Content-Type: application/json" -d '{"title":"x","body":""}' $"($base)/api/validate" | complete)
    if (($r2b.stdout | lines | last) != "422") {
        error make { msg: $"validate 422 check failed: ($r2b.stdout)" }
    }
    # 3. Auth rejection (401) + Auth SQL (200)
    let r3a = (^curl -sS -o /dev/null -w "%{http_code}" $"($base)/api/notes" | complete)
    if ($r3a.stdout | str trim) != "401" {
        error make { msg: $"auth 401 check failed: ($r3a.stdout)" }
    }
    let r3b = (^curl -sS -w "\n%{http_code}" -H $"Authorization: ($auth_hdr)" $"($base)/api/notes" | complete)
    let l3b = ($r3b.stdout | lines)
    if ($l3b | last) != "200" or (not (($l3b | first) | str contains "Note 10")) {
        error make { msg: $"auth SQL check failed: ($r3b.stdout)" }
    }
    # 4. Outbound HTTP proxy
    let r4 = (^curl -sS -w "\n%{http_code}" $"($base)/proxy" | complete)
    let l4 = ($r4.stdout | lines)
    if ($l4 | last) != "200" or (not (($l4 | first) | str contains "upstream")) {
        error make { msg: $"proxy check failed: ($r4.stdout)" }
    }
    # 5. SSE
    let r5 = (^curl -sS -w "\n%{http_code}" $"($base)/events" | complete)
    let l5 = ($r5.stdout | lines)
    if ($l5 | last) != "200" or (not ($r5.stdout | str contains "event: board")) {
        error make { msg: $"events check failed: ($r5.stdout)" }
    }
    # 6. SSR
    let r6 = (^curl -sS -w "\n%{http_code}" $"($base)/ssr" | complete)
    let l6 = ($r6.stdout | lines)
    if ($l6 | last) != "200" or (not ($r6.stdout | str contains "10 notes")) {
        error make { msg: $"ssr check failed: ($r6.stdout)" }
    }
}

def run_load [
    loadgen: string
    remote_host: string
    url: string
    method: string
    body: string
    headers: list<string>
    concurrency: int
    duration_s: float
    warmup_s: float
] {
    mut args = [
        "--url", $url,
        "--method", $method,
        "--concurrency", ($concurrency | into string),
        "--duration", ($duration_s | into string),
        "--warmup", ($warmup_s | into string)
    ]
    if ($body | str length) > 0 {
        $args = ($args | append ["--body", $body])
    }
    for h in $headers {
        $args = ($args | append ["--header", $h])
    }

    let r = if ($remote_host | str length) > 0 {
        let escaped = ($args | each {|a| $"'($a | str replace --all "'" "'\\''")'" } | str join " ")
        (^ssh -o BatchMode=yes $remote_host $"/tmp/edvin_loadgen ($escaped)" | complete)
    } else {
        (^taskset -c 6-11 $loadgen ...$args | complete)
    }
    if $r.exit_code != 0 {
        error make { msg: $"loadgen failed: ($r.stderr) ($r.stdout)" }
    }
    $r.stdout | from json
}

def main [
    --only: string = "edvin,elysia,atreugo,ntex"
    --duration: float = 3.0
    --warmup: float = 0.8
    --concurrency: int = 32
    --remote-host: string = "xigu.local"
    --lan-ip: string = "192.168.1.71"
] {
    let root = ($env.FILE_PWD? | default (pwd))
    let loadgen = ($root | path join "loadgen" "loadgen")
    let bun_bin = ((^nix shell nixpkgs#bun -c which bun | complete).stdout | str trim)
    let frameworks = ($only | split row "," | each {|s| $s | str trim } | where {|s| ($s | str length) > 0 })
    let auth_hdr = "Basic YmVuY2g6YmVuY2gtc2VjcmV0LXBhc3M="
    let up_port = 18099

    # Start stub upstream server
    let up_pid_file = "/tmp/dva92_upstream.pid"
    ^sh -c $"taskset -c 4-5 ($loadgen) --upstream ($up_port) >/tmp/dva92_upstream.log 2>&1 & echo $! > ($up_pid_file)"
    sleep 150ms
    let up_pid = (open --raw $up_pid_file | str trim | into int)

    let workloads = [
        { id: "plaintext", path: "/plaintext", method: "GET", body: "", headers: [] },
        { id: "json_valid", path: "/api/validate", method: "POST", body: '{"title":"Trailhead","body":"Observation text"}', headers: ["Content-Type: application/json"] },
        { id: "json_422", path: "/api/validate", method: "POST", body: '{"title":"x","body":""}', headers: ["Content-Type: application/json"] },
        { id: "auth_sql", path: "/api/notes", method: "GET", body: "", headers: [$"Authorization: ($auth_hdr)"] },
        { id: "outbound_http", path: "/proxy", method: "GET", body: "", headers: [] },
        { id: "streaming_sse", path: "/events", method: "GET", body: "", headers: [] },
        { id: "ssr", path: "/ssr", method: "GET", body: "", headers: [] }
    ]

    mut results = {}
    mut scaling = {}
    mut remote_lan = {}
    mut resilience = {}
    mut cold_starts = {}

    for fw in $frameworks {
        let port = match $fw {
            "edvin" => 18080
            "elysia" => 18081
            "atreugo" => 18082
            "ntex" => 18083
            _ => 18089
        }
        let db_path = $"/tmp/dva92_($fw).sqlite3"
        print $"==> Benchmarking ($fw) [workers=1, pinned cores 0-3 vs loadgen 6-11]"
        let srv = (start_server $fw $root "0.0.0.0" $port 1 $db_path $up_port $bun_bin)
        $cold_starts = ($cold_starts | upsert $fw $srv.cold_ms)

        verify_endpoints $"http://127.0.0.1:($port)" $auth_hdr

        mut fw_w = {}
        for w in $workloads {
            let res = (run_load $loadgen "" $"http://127.0.0.1:($port)($w.path)" $w.method $w.body $w.headers $concurrency $duration $warmup)
            let rss = (tree_rss_kb $srv.pid)
            let entry = ($res | merge { rss_kb: $rss })
            $fw_w = ($fw_w | upsert $w.id $entry)
            print $"    ($w.id | fill -a l -w 14) rps=($res.rps | fill -a r -w 9) p50=($res.p50_ms | fill -a r -w 6)ms p99=($res.p99_ms | fill -a r -w 6)ms err=($res.errors) rss=($rss)KiB"
        }
        $results = ($results | upsert $fw $fw_w)

        # Resilience: slow-header client + stalled upstream timeout
        let slow_c = (^$loadgen --slow-client $"127.0.0.1:($port)" --health-url $"http://127.0.0.1:($port)/health" | complete)
        let slow_c_json = if $slow_c.exit_code == 0 { $slow_c.stdout | from json } else { { error: $slow_c.stderr } }
        let stalled_u = (run_load $loadgen "" $"http://127.0.0.1:($port)/proxy-slow" "GET" "" [] 8 1.2 0.0)
        $resilience = ($resilience | upsert $fw { slow_client: $slow_c_json, stalled_upstream: { status_counts: $stalled_u.status_counts, p50_ms: $stalled_u.p50_ms, rss_kb: (tree_rss_kb $srv.pid) } })
        print $"    resilience     slow_client_health=($slow_c_json.health_ms?)ms disconnected=($slow_c_json.disconnected?) stalled_504=($stalled_u.status_counts)"

        # Remote LAN load host pass (xigu.local -> 192.168.1.71)
        if ($remote_host | str length) > 0 {
            let r_pt = (run_load $loadgen $remote_host $"http://($lan_ip):($port)/plaintext" "GET" "" [] $concurrency $duration $warmup)
            let r_sql = (run_load $loadgen $remote_host $"http://($lan_ip):($port)/api/notes" "GET" "" [$"Authorization: ($auth_hdr)"] $concurrency $duration $warmup)
            $remote_lan = ($remote_lan | upsert $fw { plaintext: $r_pt, auth_sql: $r_sql })
            print $"    remote[($remote_host)] plaintext=($r_pt.rps) rps p50=($r_pt.p50_ms)ms, auth_sql=($r_sql.rps) rps p50=($r_sql.p50_ms)ms"
        }

        stop_server $srv

        # 1/2/4-worker scaling on plaintext & auth_sql
        mut sc = { "1": { plaintext_rps: ($fw_w.plaintext.rps), auth_sql_rps: ($fw_w.auth_sql.rps), rss_kb: ($fw_w.auth_sql.rss_kb) } }
        for nw in [2, 4] {
            let s2 = (start_server $fw $root "0.0.0.0" $port $nw $db_path $up_port $bun_bin)
            let p_res = (run_load $loadgen "" $"http://127.0.0.1:($port)/plaintext" "GET" "" [] $concurrency $duration $warmup)
            let q_res = (run_load $loadgen "" $"http://127.0.0.1:($port)/api/notes" "GET" "" [$"Authorization: ($auth_hdr)"] $concurrency $duration $warmup)
            let rss2 = (tree_rss_kb $s2.pid)
            $sc = ($sc | upsert ($nw | into string) { plaintext_rps: $p_res.rps, auth_sql_rps: $q_res.rps, rss_kb: $rss2 })
            print $"    scaling w=($nw)    plaintext=($p_res.rps) rps, auth_sql=($q_res.rps) rps, rss=($rss2)KiB"
            stop_server $s2
        }
        $scaling = ($scaling | upsert $fw $sc)
    }

    ^kill $up_pid | complete | ignore
    rm -f $up_pid_file

    let toolchains = {
        edva: (cmd_ver "/home/ike/Z/edva/edva" ["--version"]),
        bun: (cmd_ver $bun_bin ["--version"]),
        go: ((^nix shell nixpkgs#go -c go version | complete).stdout | str trim),
        rustc: (cmd_ver "rustc" ["--version"]),
        zig: (cmd_ver "zig" ["version"]),
        clangpp: (cmd_ver "clang++" ["--version"])
    }

    let report = {
        generated_at: (date now | format date "%Y-%m-%dT%H:%M:%SZ"),
        host: ((^hostname | complete).stdout | str trim),
        remote_load_host: $remote_host,
        config: {
            duration_s: $duration,
            warmup_s: $warmup,
            concurrency: $concurrency,
            server_cpus: "0-3",
            loadgen_cpus: "6-11",
            upstream_cpus: "4-5",
            run_order: $frameworks
        },
        toolchains: $toolchains,
        cold_start_ms: $cold_starts,
        workloads_w1: $results,
        scaling_1_2_4: $scaling,
        remote_lan_w1: $remote_lan,
        resilience_w1: $resilience,
        unsupported_or_deferred: {
            zzz: "tardy-org/zzz targets Zig 0.14/0.15 std.Io APIs and does not compile under sholl's Zig 0.17.0 without upstream port; deferred until zzz supports Zig 0.17 or a pinned Zig 0.14 toolchain is added.",
            lithium: "C++ Lithium requires Boost/libmicrohttpd/epoll headers not packaged in sholl's default Nix profile and lacks built-in SSE/SSR; documented as unsupported in this profile."
        }
    }

    mkdir ($root | path join "results")
    $report | to json -i 2 | save -f ($root | path join "results" "latest.json")
    print $"\nWrote ($root | path join 'results' 'latest.json')"
}
