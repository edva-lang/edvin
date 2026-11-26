package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"math"
	"net"
	"net/http"
	"os"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

type headerList []string

func (h *headerList) String() string { return strings.Join(*h, ",") }
func (h *headerList) Set(v string) error {
	*h = append(*h, v)
	return nil
}

type BenchResult struct {
	URL          string         `json:"url"`
	Method       string         `json:"method"`
	Concurrency  int            `json:"concurrency"`
	DurationSec  float64        `json:"duration_s"`
	Requests     int64          `json:"requests"`
	OK           int64          `json:"ok"`
	Errors       int64          `json:"errors"`
	RPS          float64        `json:"rps"`
	P50Ms        float64        `json:"p50_ms"`
	P95Ms        float64        `json:"p95_ms"`
	P99Ms        float64        `json:"p99_ms"`
	BytesRead    int64          `json:"bytes_read"`
	StatusCounts map[int]int64  `json:"status_counts"`
	SampleBody   string         `json:"sample_body,omitempty"`
}

func runUpstream(port int) {
	mux := http.NewServeMux()
	fastBody := []byte(`{"ok":true,"source":"upstream","value":42}`)
	mux.HandleFunc("/fast", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(200)
		_, _ = w.Write(fastBody)
	})
	mux.HandleFunc("/slow", func(w http.ResponseWriter, r *http.Request) {
		ms := 500
		if q := r.URL.Query().Get("ms"); q != "" {
			if v, err := strconv.Atoi(q); err == nil && v >= 0 && v <= 10000 {
				ms = v
			}
		}
		time.Sleep(time.Duration(ms) * time.Millisecond)
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(200)
		_, _ = w.Write(fastBody)
	})
	addr := fmt.Sprintf("127.0.0.1:%d", port)
	srv := &http.Server{Addr: addr, Handler: mux}
	if err := srv.ListenAndServe(); err != nil {
		fmt.Fprintf(os.Stderr, "upstream error: %v\n", err)
		os.Exit(1)
	}
}

func runSlowClient(target string, healthURL string, holdSec float64) {
	conn, err := net.DialTimeout("tcp", target, 2*time.Second)
	if err != nil {
		fmt.Fprintf(os.Stderr, "slow-client dial failed: %v\n", err)
		os.Exit(1)
	}
	defer conn.Close()
	_, _ = conn.Write([]byte("GET /plaintext HTTP/1.1\r\nHost: localhost\r\nX-Slow: "))

	t0 := time.Now()
	client := &http.Client{Timeout: 2 * time.Second}
	resp, err := client.Get(healthURL)
	healthMs := float64(time.Since(t0).Microseconds()) / 1000.0
	healthStatus := 0
	if err == nil {
		healthStatus = resp.StatusCode
		_, _ = io.Copy(io.Discard, resp.Body)
		resp.Body.Close()
	}

	_ = conn.SetReadDeadline(time.Now().Add(time.Duration(holdSec * float64(time.Second))))
	buf := make([]byte, 64)
	_, readErr := conn.Read(buf)
	disconnected := readErr != nil && !os.IsTimeout(readErr)
	elapsedMs := float64(time.Since(t0).Microseconds()) / 1000.0

	out := map[string]any{
		"health_status": healthStatus,
		"health_ms":     math.Round(healthMs*100) / 100,
		"disconnected":  disconnected,
		"elapsed_ms":    math.Round(elapsedMs*100) / 100,
	}
	_ = json.NewEncoder(os.Stdout).Encode(out)
}

func percentile(sorted []float64, p float64) float64 {
	if len(sorted) == 0 {
		return 0
	}
	idx := int(math.Ceil(p/100.0*float64(len(sorted)))) - 1
	if idx < 0 {
		idx = 0
	}
	if idx >= len(sorted) {
		idx = len(sorted) - 1
	}
	return math.Round(sorted[idx]*1000) / 1000
}

func main() {
	urlStr := flag.String("url", "", "Target URL")
	method := flag.String("method", "GET", "HTTP method")
	bodyStr := flag.String("body", "", "Request body")
	concurrency := flag.Int("concurrency", 32, "Concurrent workers")
	durationSec := flag.Float64("duration", 4.0, "Measured duration in seconds")
	warmupSec := flag.Float64("warmup", 1.0, "Warmup duration in seconds")
	timeoutMs := flag.Int("timeout-ms", 5000, "Per-request timeout in ms")
	upstreamPort := flag.Int("upstream", 0, "Run stub upstream server on port")
	slowTarget := flag.String("slow-client", "", "Run slow-header client against host:port")
	healthURL := flag.String("health-url", "", "Health URL for slow-client probe")
	var headers headerList
	flag.Var(&headers, "header", "HTTP header 'K: V' (repeatable)")
	flag.Parse()

	if *upstreamPort > 0 {
		runUpstream(*upstreamPort)
		return
	}
	if *slowTarget != "" {
		runSlowClient(*slowTarget, *healthURL, 6.5)
		return
	}
	if *urlStr == "" {
		fmt.Fprintln(os.Stderr, "missing --url")
		os.Exit(2)
	}

	parsedHeaders := make([][2]string, 0, len(headers))
	for _, h := range headers {
		k, v, ok := strings.Cut(h, ":")
		if ok {
			parsedHeaders = append(parsedHeaders, [2]string{strings.TrimSpace(k), strings.TrimSpace(v)})
		}
	}
	bodyBytes := []byte(*bodyStr)

	transport := &http.Transport{
		MaxIdleConns:        *concurrency * 2,
		MaxIdleConnsPerHost: *concurrency * 2,
		IdleConnTimeout:     30 * time.Second,
		DisableCompression:  true,
	}
	client := &http.Client{
		Transport: transport,
		Timeout:   time.Duration(*timeoutMs) * time.Millisecond,
	}

	runPhase := func(dur time.Duration, record bool) ([]float64, int64, int64, int64, map[int]int64, string) {
		if dur <= 0 {
			return nil, 0, 0, 0, nil, ""
		}
		deadline := time.Now().Add(dur)
		var wg sync.WaitGroup
		var totalOK, totalErr, totalBytes int64
		var sampleMu sync.Mutex
		sampleBody := ""

		latSlices := make([][]float64, *concurrency)
		statusMaps := make([]map[int]int64, *concurrency)

		for w := 0; w < *concurrency; w++ {
			wg.Add(1)
			go func(wid int) {
				defer wg.Done()
				var lats []float64
				if record {
					lats = make([]float64, 0, 4096)
				}
				smap := make(map[int]int64)
				for time.Now().Before(deadline) {
					var rdr io.Reader
					if len(bodyBytes) > 0 {
						rdr = bytes.NewReader(bodyBytes)
					}
					req, err := http.NewRequest(*method, *urlStr, rdr)
					if err != nil {
						atomic.AddInt64(&totalErr, 1)
						continue
					}
					for _, kv := range parsedHeaders {
						req.Header.Set(kv[0], kv[1])
					}
					t0 := time.Now()
					resp, err := client.Do(req)
					dt := float64(time.Since(t0).Microseconds()) / 1000.0
					if err != nil {
						atomic.AddInt64(&totalErr, 1)
						continue
					}
					n, _ := io.Copy(io.Discard, resp.Body)
					if record && sampleBody == "" && resp.StatusCode >= 200 && resp.StatusCode < 500 {
						sampleMu.Lock()
						if sampleBody == "" {
							sampleBody = fmt.Sprintf("status=%d,bytes=%d", resp.StatusCode, n)
						}
						sampleMu.Unlock()
					}
					resp.Body.Close()
					if record {
						smap[resp.StatusCode]++
						if resp.StatusCode >= 200 && resp.StatusCode < 500 {
							atomic.AddInt64(&totalOK, 1)
						} else {
							atomic.AddInt64(&totalErr, 1)
						}
						atomic.AddInt64(&totalBytes, n)
						if len(lats) < 250000 {
							lats = append(lats, dt)
						}
					}
				}
				if record {
					latSlices[wid] = lats
					statusMaps[wid] = smap
				}
			}(w)
		}
		wg.Wait()

		if !record {
			return nil, 0, 0, 0, nil, ""
		}
		mergedStatus := make(map[int]int64)
		totalLats := 0
		for _, s := range latSlices {
			totalLats += len(s)
		}
		allLats := make([]float64, 0, totalLats)
		for i := range latSlices {
			allLats = append(allLats, latSlices[i]...)
			for k, v := range statusMaps[i] {
				mergedStatus[k] += v
			}
		}
		return allLats, totalOK, totalErr, totalBytes, mergedStatus, sampleBody
	}

	// Warmup
	runPhase(time.Duration(*warmupSec*float64(time.Second)), false)

	// Measured
	start := time.Now()
	lats, okCnt, errCnt, bytesRead, statusCounts, sample := runPhase(time.Duration(*durationSec*float64(time.Second)), true)
	elapsed := time.Since(start).Seconds()
	sort.Float64s(lats)

	totalReq := okCnt + errCnt
	res := BenchResult{
		URL:          *urlStr,
		Method:       *method,
		Concurrency:  *concurrency,
		DurationSec:  math.Round(elapsed*1000) / 1000,
		Requests:     totalReq,
		OK:           okCnt,
		Errors:       errCnt,
		RPS:          math.Round(float64(okCnt)/elapsed*10) / 10,
		P50Ms:        percentile(lats, 50),
		P95Ms:        percentile(lats, 95),
		P99Ms:        percentile(lats, 99),
		BytesRead:    bytesRead,
		StatusCounts: statusCounts,
		SampleBody:   sample,
	}
	_ = json.NewEncoder(os.Stdout).Encode(res)
}
