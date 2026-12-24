package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

type env struct {
	t      *testing.T
	pool   *pgxpool.Pool
	engine *Engine
	mu     sync.Mutex
	alerts []string
	answer string
}

func setup(t *testing.T) *env {
	t.Helper()
	url := os.Getenv("DATABASE_URL")
	if url == "" {
		t.Skip("DATABASE_URL is not set")
	}
	ctx := context.Background()
	admin, err := pgxpool.New(ctx, url)
	if err != nil {
		t.Fatal(err)
	}
	name := fmt.Sprintf("incidents_test_%d", time.Now().UnixNano())
	if _, err := admin.Exec(ctx, "CREATE DATABASE "+name); err != nil {
		t.Fatal(err)
	}
	config, _ := pgxpool.ParseConfig(url)
	config.ConnConfig.Database = name
	pool, _ := pgxpool.NewWithConfig(ctx, config)
	e := &env{t: t, pool: pool, answer: `{"ok":true}`}
	slack := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, _ := io.ReadAll(r.Body)
		e.mu.Lock()
		defer e.mu.Unlock()
		if r.URL.Path == "/chat.postMessage" && r.Header.Get("Authorization") == "Bearer xoxb" && strings.Contains(e.answer, "true") {
			e.alerts = append(e.alerts, string(body))
		}
		io.WriteString(w, e.answer)
	}))
	t.Cleanup(func() {
		slack.Close()
		pool.Close()
		admin.Exec(ctx, "DROP DATABASE "+name+" WITH (FORCE)")
		admin.Close()
	})
	files, _ := filepath.Glob("/db/migrations/*.sql")
	for _, file := range files {
		sql, _ := os.ReadFile(file)
		if _, err := pool.Exec(ctx, string(sql)); err != nil {
			t.Fatalf("%s: %v", file, err)
		}
	}
	e.exec("INSERT INTO projects (github_id, repo_full_name, installation_id, default_branch) VALUES (1, 'acme/shop', 1, 'main')")
	e.engine = &Engine{pool: pool, rules: Rules{Errors: 5, Window: 5 * time.Minute, Quiet: 30 * time.Minute}, slack: Slack{slack.URL, "xoxb", "C1"}}
	return e
}

func (e *env) exec(sql string, args ...any) {
	e.t.Helper()
	if _, err := e.pool.Exec(context.Background(), sql, args...); err != nil {
		e.t.Fatal(err)
	}
}

func (e *env) events(n int, severity, fingerprint, ago string) {
	e.t.Helper()
	e.exec(`INSERT INTO events (project_id, type, severity, fingerprint, payload, ts)
	        SELECT p.id, 'Error', $1, $2, '{"message": "Boom <!channel>"}', now() - $3::interval FROM projects p, generate_series(1, $4)`,
		severity, fingerprint, ago, n)
}

func (e *env) tick() {
	e.t.Helper()
	if err := e.engine.Tick(context.Background()); err != nil {
		e.t.Fatal(err)
	}
}

func (e *env) incidents() string {
	e.t.Helper()
	var out string
	if err := e.pool.QueryRow(context.Background(),
		"SELECT coalesce(string_agg(concat_ws(' ', fingerprint, status, severity, count), ', ' ORDER BY id), '') FROM incidents").Scan(&out); err != nil {
		e.t.Fatal(err)
	}
	return out
}

func (e *env) expect(want string, alerts int) {
	e.t.Helper()
	if got := e.incidents(); got != want {
		e.t.Errorf("incidents: got %q, want %q", got, want)
	}
	if len(e.alerts) != alerts {
		e.t.Errorf("got %d alerts, want %d", len(e.alerts), alerts)
	}
}

func TestFiveErrorsMakeOneIncidentAndOneAlert(t *testing.T) {
	e := setup(t)
	e.events(4, "error", "a", "1 minute")
	e.tick()
	e.expect("", 0)
	e.events(1, "error", "a", "0")
	e.tick()
	e.tick()
	e.expect("a open error 5", 1)
	var alert struct {
		Channel, Text string
		Blocks        []struct {
			Elements []struct {
				ActionID string `json:"action_id"`
				Value    string
			}
		}
	}
	json.Unmarshal([]byte(e.alerts[0]), &alert)
	if alert.Channel != "C1" || !strings.Contains(alert.Text, "acme/shop") || strings.Contains(alert.Text, "<!channel>") {
		t.Errorf("alert: %+v", alert)
	}
	if b := alert.Blocks[1].Elements[0]; b.ActionID != "investigate" || b.Value != "1" {
		t.Errorf("button: %+v", b)
	}
}

func TestOneFatalIsEnough(t *testing.T) {
	e := setup(t)
	e.events(1, "fatal", "a", "0")
	e.tick()
	e.expect("a open fatal 1", 1)
}

func TestWhatDoesNotCount(t *testing.T) {
	e := setup(t)
	e.events(9, "warning", "warnings", "0")
	e.events(4, "error", "spread", "6 minutes")
	e.events(4, "error", "spread", "0")
	e.events(3, "error", "x", "0")
	e.events(3, "error", "y", "0")
	e.tick()
	e.expect("", 0)
}

func TestRepeatsUpdateTheCountWithoutANewAlert(t *testing.T) {
	e := setup(t)
	e.events(5, "error", "a", "0")
	e.tick()
	e.exec("UPDATE incidents SET status = 'ack'")
	e.events(2, "error", "a", "0")
	e.events(1, "fatal", "a", "0")
	e.tick()
	e.expect("a ack fatal 8", 1)
}

func TestResolvesAfterThirtyQuietMinutesAndCanReopen(t *testing.T) {
	e := setup(t)
	e.events(5, "error", "a", "0")
	e.tick()
	age := func(minutes int) {
		e.exec("UPDATE events SET ts = ts - make_interval(mins => $1)", minutes)
		e.exec("UPDATE incidents SET first_seen = first_seen - make_interval(mins => $1), last_seen = last_seen - make_interval(mins => $1)", minutes)
	}
	age(29)
	e.tick()
	e.expect("a open error 5", 1)
	age(2)
	e.tick()
	e.expect("a resolved error 5", 1)
	e.events(5, "error", "a", "0")
	e.tick()
	e.expect("a resolved error 5, a open error 5", 2)
}

func TestFailedAlertIsRetried(t *testing.T) {
	e := setup(t)
	e.answer = `{"ok":false,"error":"ratelimited"}`
	e.events(5, "error", "a", "0")
	if err := e.engine.Tick(context.Background()); err == nil || !strings.Contains(err.Error(), "ratelimited") {
		t.Fatalf("got %v", err)
	}
	e.expect("a open error 5", 0)
	e.answer = `{"ok":true}`
	e.tick()
	e.expect("a open error 5", 1)
}

func TestParallelEnginesSendOneAlert(t *testing.T) {
	e := setup(t)
	e.events(5, "error", "a", "0")
	e.events(5, "error", "b", "0")
	var wg sync.WaitGroup
	for range 6 {
		wg.Go(func() {
			if err := e.engine.Tick(context.Background()); err != nil {
				t.Error(err)
			}
		})
	}
	wg.Wait()
	e.tick()
	if len(e.alerts) != 2 {
		t.Errorf("got %d alerts, want 2", len(e.alerts))
	}
}
