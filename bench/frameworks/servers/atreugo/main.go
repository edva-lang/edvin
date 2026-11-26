package main

import (
	"bytes"
	"crypto/subtle"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"flag"
	"fmt"
	"html/template"
	"io"
	"net/http"
	"os"
	"runtime"
	"strings"
	"time"

	"github.com/savsgio/atreugo/v11"
	_ "modernc.org/sqlite"
)

type Draft struct {
	Title string `json:"title"`
	Body  string `json:"body"`
}

type ValidOk struct {
	OK    bool   `json:"ok"`
	Title string `json:"title"`
	Len   int    `json:"len"`
}

type Note struct {
	ID    int    `json:"id"`
	Title string `json:"title"`
	Body  string `json:"body"`
}

type Board struct {
	Notes []Note `json:"notes"`
	Count int    `json:"count"`
}

var ssrTpl = template.Must(template.New("board").Parse(`<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Atreugo Bench SSR</title></head><body><main><h1>Edvin Fieldnotes Bench</h1><p id="count">{{.Count}} notes</p><ul id="notes">{{range .Notes}}<li class="note"><h3>{{.Title}}</h3><p>{{.Body}}</p></li>{{end}}</ul></main></body></html>`))

func main() {
	host := flag.String("host", "0.0.0.0", "Bind host")
	port := flag.Int("port", 18082, "Listen port")
	workers := flag.Int("workers", 1, "GOMAXPROCS")
	dbPath := flag.String("db", "/tmp/atreugo_bench.sqlite3", "SQLite DB path")
	upPort := flag.Int("upstream-port", 18099, "Upstream port")
	flag.Parse()

	runtime.GOMAXPROCS(*workers)

	db, err := sql.Open("sqlite", fmt.Sprintf("file:%s?_pragma=journal_mode(WAL)&_pragma=busy_timeout(500)", *dbPath))
	if err != nil {
		fmt.Fprintf(os.Stderr, "sqlite open: %v\n", err)
		os.Exit(1)
	}
	db.SetMaxOpenConns(4)
	defer db.Close()

	_, _ = db.Exec(`CREATE TABLE IF NOT EXISTS notes (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, body TEXT NOT NULL)`)
	var cnt int
	_ = db.QueryRow("SELECT COUNT(*) FROM notes").Scan(&cnt)
	if cnt == 0 {
		for i := 1; i <= 10; i++ {
			_, _ = db.Exec("INSERT INTO notes (title, body) VALUES (?, ?)", fmt.Sprintf("Note %d", i), fmt.Sprintf("Benchmark field observation number %d.", i))
		}
	}

	expectedAuth := []byte("Basic " + base64.StdEncoding.EncodeToString([]byte("bench:bench-secret-pass")))
	fastClient := &http.Client{Timeout: 2 * time.Second, Transport: &http.Transport{MaxIdleConns: 128, MaxIdleConnsPerHost: 128}}
	slowClient := &http.Client{Timeout: 150 * time.Millisecond}
	fastURL := fmt.Sprintf("http://127.0.0.1:%d/fast", *upPort)
	slowURL := fmt.Sprintf("http://127.0.0.1:%d/slow?ms=600", *upPort)

	readBoard := func() (Board, error) {
		rows, err := db.Query("SELECT id, title, body FROM notes ORDER BY id ASC LIMIT 10")
		if err != nil {
			return Board{}, err
		}
		defer rows.Close()
		notes := make([]Note, 0, 10)
		for rows.Next() {
			var n Note
			if err := rows.Scan(&n.ID, &n.Title, &n.Body); err == nil {
				notes = append(notes, n)
			}
		}
		return Board{Notes: notes, Count: len(notes)}, nil
	}

	srv := atreugo.New(atreugo.Config{
		Addr:        fmt.Sprintf("%s:%d", *host, *port),
		ReadTimeout: 3 * time.Second,
		Reuseport:   true,
	})

	srv.GET("/health", func(ctx *atreugo.RequestCtx) error {
		return ctx.TextResponse("ok", 200)
	})
	srv.GET("/plaintext", func(ctx *atreugo.RequestCtx) error {
		return ctx.TextResponse("Hello, World!", 200)
	})
	srv.POST("/api/validate", func(ctx *atreugo.RequestCtx) error {
		var d Draft
		if err := json.Unmarshal(ctx.PostBody(), &d); err != nil {
			return ctx.JSONResponse(map[string]string{"error": "bad_request"}, 400)
		}
		t := strings.TrimSpace(d.Title)
		b := strings.TrimSpace(d.Body)
		if len(t) < 3 || len(t) > 80 || len(b) == 0 || len(b) > 1000 {
			return ctx.JSONResponse(map[string]string{"error": "validation_failed"}, 422)
		}
		return ctx.JSONResponse(ValidOk{OK: true, Title: t, Len: len(b)}, 200)
	})
	srv.GET("/api/notes", func(ctx *atreugo.RequestCtx) error {
		got := ctx.Request.Header.Peek("Authorization")
		if subtle.ConstantTimeCompare(got, expectedAuth) != 1 {
			ctx.Response.Header.Set("WWW-Authenticate", `Basic realm="bench"`)
			return ctx.JSONResponse(map[string]string{"error": "unauthorized"}, 401)
		}
		board, err := readBoard()
		if err != nil {
			return ctx.TextResponse("db error", 503)
		}
		return ctx.JSONResponse(board, 200)
	})
	srv.GET("/ssr", func(ctx *atreugo.RequestCtx) error {
		board, err := readBoard()
		if err != nil {
			return ctx.TextResponse("db error", 503)
		}
		var buf bytes.Buffer
		_ = ssrTpl.Execute(&buf, board)
		ctx.Response.Header.SetContentType("text/html; charset=utf-8")
		return ctx.HTTPResponseBytes(buf.Bytes(), 200)
	})
	srv.GET("/proxy", func(ctx *atreugo.RequestCtx) error {
		resp, err := fastClient.Get(fastURL)
		if err != nil {
			return ctx.TextResponse("upstream error", 502)
		}
		defer resp.Body.Close()
		body, _ := io.ReadAll(resp.Body)
		ctx.Response.Header.SetContentType("application/json")
		return ctx.HTTPResponseBytes(body, resp.StatusCode)
	})
	srv.GET("/proxy-slow", func(ctx *atreugo.RequestCtx) error {
		resp, err := slowClient.Get(slowURL)
		if err != nil {
			return ctx.TextResponse("upstream timeout", 504)
		}
		defer resp.Body.Close()
		body, _ := io.ReadAll(resp.Body)
		ctx.Response.Header.SetContentType("application/json")
		return ctx.HTTPResponseBytes(body, resp.StatusCode)
	})
	srv.GET("/events", func(ctx *atreugo.RequestCtx) error {
		ctx.Response.Header.SetContentType("text/event-stream")
		ctx.Response.Header.Set("Cache-Control", "no-cache")
		return ctx.HTTPResponse("retry: 1250\nid: 1\nevent: board\ndata: 1\n\n", 200)
	})

	if err := srv.ListenAndServe(); err != nil {
		fmt.Fprintf(os.Stderr, "atreugo error: %v\n", err)
		os.Exit(1)
	}
}
