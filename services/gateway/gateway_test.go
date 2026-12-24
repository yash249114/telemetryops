package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func TestFingerprintGroupsTheSameProblem(t *testing.T) {
	stack := "Error: x\n    at Object.<anonymous> (/app/node_modules/pg/index.js:1:2)\n    at charge (/app/src/pay.js:%d:7)\n"
	event := func(message string, line int) string {
		return (&Event{Type: "Error", Message: message, Stack: fmt.Sprintf(stack, line)}).fingerprint()
	}
	base := event("order 17 for user 'ann' failed", 10)
	if event("order 9000 for user 'bob' failed", 44) != base {
		t.Error("ids, quoted values and line numbers must not split a group")
	}
	if event("card 17 for user 'ann' failed", 10) == base {
		t.Error("another message is another problem")
	}
	other := Event{Type: "Error", Message: "order 17 for user 'ann' failed", Stack: "    at refund (/app/src/pay.js:10:7)"}
	if other.fingerprint() == base {
		t.Error("another function is another problem")
	}
	a, b := Event{Fingerprint: "mine", Message: "a"}, Event{Fingerprint: "mine", Message: "b"}
	if a.fingerprint() != b.fingerprint() {
		t.Error("a fingerprint from the sender wins")
	}
}

func TestRedaction(t *testing.T) {
	secrets := []string{
		"ghp_" + strings.Repeat("a1", 18), "sk-ant-" + strings.Repeat("b2", 12), "AKIA" + strings.Repeat("A1", 8),
		"eyJhbGciOiJI.eyJzdWIiOiIx.c2lnbmF0dXJl", "hunter2hunter2", "xoxb-" + strings.Repeat("9", 12),
	}
	e := Event{
		Type: "Error", Stack: "at x token=" + secrets[0],
		Message: fmt.Sprintf("Authorization: Bearer %s; key %s; postgres://app:%s@db/x\x00 -----BEGIN RSA PRIVATE KEY-----\nMII", secrets[3], secrets[1], secrets[4]),
		Context: map[string]any{
			"password": secrets[4], "headers": map[string]any{"Cookie": secrets[4], "accept": "json"},
			"list": []any{secrets[2], secrets[5]}, "body": `{"api_key": "` + secrets[4] + `"}`, "orderId": 17.0,
		},
	}
	e.redact()
	out, _ := json.Marshal(e)
	for _, s := range append(secrets, "MII", `\u0000`) {
		if strings.Contains(string(out), s) {
			t.Errorf("%q survived in %s", s, out)
		}
	}
	if !strings.Contains(string(out), `"accept":"json"`) || !strings.Contains(string(out), `"orderId":17`) || !strings.Contains(string(out), "postgres://app:") {
		t.Errorf("harmless data must stay: %s", out)
	}
}

func TestLimiter(t *testing.T) {
	l, now := newLimiter(10, 20), time.Now()
	if !l.allow("k", 20, now) || l.allow("k", 1, now) {
		t.Error("the burst is 20")
	}
	if !l.allow("other", 1, now) {
		t.Error("keys do not share a limit")
	}
	if !l.allow("k", 10, now.Add(time.Second)) || l.allow("k", 1, now.Add(time.Second)) {
		t.Error("10 tokens come back per second")
	}
}

// Integration, against a real Postgres.

type env struct {
	pool    *pgxpool.Pool
	gateway *Gateway
	server  *httptest.Server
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
	name := fmt.Sprintf("gateway_test_%d", time.Now().UnixNano())
	if _, err := admin.Exec(ctx, "CREATE DATABASE "+name); err != nil {
		t.Fatal(err)
	}
	config, _ := pgxpool.ParseConfig(url)
	config.ConnConfig.Database = name
	pool, _ := pgxpool.NewWithConfig(ctx, config)
	t.Cleanup(func() {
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
	sum := sha256.Sum256([]byte("good"))
	revoked := sha256.Sum256([]byte("revoked"))
	if _, err := pool.Exec(ctx, fmt.Sprintf(`
		INSERT INTO projects (github_id, repo_full_name, installation_id, default_branch) VALUES (1, 'acme/shop', 1, 'main');
		INSERT INTO api_keys (project_id, hash, scope, revoked_at) SELECT id, '%s', 'ingest', NULL FROM projects;
		INSERT INTO api_keys (project_id, hash, scope, revoked_at) SELECT id, '%s', 'ingest', now() FROM projects;`,
		hex.EncodeToString(sum[:]), hex.EncodeToString(revoked[:]))); err != nil {
		t.Fatal(err)
	}
	g := NewGateway(pool, 100, 1000, 8)
	server := httptest.NewServer(g)
	t.Cleanup(server.Close)
	return &env{pool, g, server}
}

func (e *env) post(t *testing.T, key, body string) int {
	t.Helper()
	req, _ := http.NewRequest("POST", e.server.URL+"/v1/events", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+key)
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	res.Body.Close()
	return res.StatusCode
}

func (e *env) count(t *testing.T) (n int) {
	t.Helper()
	if err := e.pool.QueryRow(context.Background(), "SELECT count(*) FROM events").Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}

const event = `{"type":"Error","severity":"error","message":"boom token=abcdef123","context":{"n":1}}`

func TestStoresABatch(t *testing.T) {
	e := setup(t)
	if got := e.post(t, "good", `{"events":[`+event+`,`+event+`]}`); got != 202 {
		t.Fatalf("got %d", got)
	}
	var message, fingerprint, severity string
	e.pool.QueryRow(context.Background(), "SELECT payload->>'message', fingerprint, severity FROM events LIMIT 1").Scan(&message, &fingerprint, &severity)
	if e.count(t) != 2 || message != "boom token=[redacted]" || len(fingerprint) != 32 || severity != "error" {
		t.Errorf("stored %d: %q %q %q", e.count(t), message, fingerprint, severity)
	}
}

func TestRefusals(t *testing.T) {
	e := setup(t)
	good := `{"events":[` + event + `]}`
	cases := []struct {
		name, key, body string
		status          int
	}{
		{"wrong key", "nope", good, 401},
		{"no key", "", good, 401},
		{"revoked key", "revoked", good, 401},
		{"not JSON", "good", "hi", 400},
		{"empty batch", "good", `{"events":[]}`, 400},
		{"unknown severity", "good", `{"events":[{"type":"x","severity":"bad","message":"m"}]}`, 400},
		{"one bad event refuses the batch", "good", `{"events":[` + event + `,{"type":"x"}]}`, 400},
		{"over 1 MB", "good", `{"events":[{"type":"x","severity":"error","message":"` + strings.Repeat("a", 1<<20) + `"}]}`, 413},
	}
	for _, c := range cases {
		if got := e.post(t, c.key, c.body); got != c.status {
			t.Errorf("%s: got %d, want %d", c.name, got, c.status)
		}
	}
	if e.count(t) != 0 {
		t.Error("a refused batch must store nothing")
	}
}

func TestRateLimitAndOverload(t *testing.T) {
	e := setup(t)
	e.gateway.limits = newLimiter(0.001, 2)
	body := `{"events":[` + event + `,` + event + `]}`
	if a, b := e.post(t, "good", body), e.post(t, "good", body); a != 202 || b != 429 {
		t.Errorf("got %d then %d, want 202 then 429", a, b)
	}
	for range cap(e.gateway.inFlight) {
		e.gateway.inFlight <- struct{}{}
	}
	if got := e.post(t, "good", body); got != 429 {
		t.Errorf("got %d while overloaded, want 429", got)
	}
}
