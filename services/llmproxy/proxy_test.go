package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

const stream = `event: message_start
data: {"type":"message_start","message":{"model":"m-1","usage":{"input_tokens":1000,"cache_read_input_tokens":2000,"output_tokens":1}}}

event: message_delta
data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":500}}

event: message_stop
data: {"type":"message_stop"}

`

type fakeStore struct {
	mu    sync.Mutex
	run   Run
	spent float64
	usage Usage
}

func (s *fakeStore) Run(_ context.Context, token string) (*Run, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if token != "run-token" {
		return nil, nil
	}
	r := s.run
	r.Spent += s.spent
	return &r, nil
}
func (s *fakeStore) Charge(_ context.Context, _ int64, u Usage, cost float64) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.spent += cost
	s.usage = u
	return nil
}
func (s *fakeStore) Ping(context.Context) error { return nil }

type setup struct {
	store    *fakeStore
	proxy    *Proxy
	server   *httptest.Server
	upstream http.HandlerFunc
	requests []map[string]any
	headers  http.Header
	mu       sync.Mutex
}

func newSetup(t *testing.T, budget float64) *setup {
	s := &setup{store: &fakeStore{run: Run{ID: 1, TaskID: 9, Model: "m-1", Budget: budget}}}
	s.upstream = func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, stream)
	}
	up := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]any
		json.NewDecoder(r.Body).Decode(&body)
		s.mu.Lock()
		s.requests, s.headers = append(s.requests, body), r.Header
		s.mu.Unlock()
		s.upstream(w, r)
	}))
	t.Cleanup(up.Close)
	prices := map[string]Price{"m-1": {Input: 4, CacheWrite5m: 5, CacheWrite1h: 8, CacheRead: 0.2, Output: 20}}
	s.proxy = NewProxy(s.store, prices, "real-key", up.URL)
	s.server = httptest.NewServer(s.proxy)
	t.Cleanup(s.server.Close)
	return s
}

func (s *setup) send(t *testing.T, token, body string) (int, string) {
	t.Helper()
	req, _ := http.NewRequest("POST", s.server.URL+"/v1/messages?beta=true", strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("anthropic-beta", "future-2030-01-01")
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer res.Body.Close()
	b, _ := io.ReadAll(res.Body)
	return res.StatusCode, string(b)
}

const ok = `{"model":"m-1","max_tokens":1000,"stream":true,"future_field":{"a":1}}`

func TestInjectsKeyAndCharges(t *testing.T) {
	s := newSetup(t, 2)
	status, body := s.send(t, "run-token", ok)
	if status != 200 || body != stream {
		t.Fatalf("got %d %q", status, body)
	}
	if s.headers.Get("X-Api-Key") != "real-key" || s.headers.Get("Authorization") != "" {
		t.Error("the key must be added and the run token removed")
	}
	if s.headers.Get("Anthropic-Beta") != "future-2030-01-01" || s.requests[0]["future_field"] == nil {
		t.Error("unknown headers and fields must pass through")
	}
	want := (1000*4 + 2000*0.2 + 500*20) / 1e6
	if math.Abs(s.store.spent-want) > 1e-12 || s.store.usage.In() != 3000 || s.store.usage.Output != 500 {
		t.Errorf("charged %v for %+v, want %v", s.store.spent, s.store.usage, want)
	}
	if len(s.proxy.reserved) != 0 {
		t.Error("the hold must be released")
	}
}

func TestPlainJSONIsCharged(t *testing.T) {
	s := newSetup(t, 2)
	s.upstream = func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		io.WriteString(w, `{"type":"message","model":"m-1","usage":{"input_tokens":10,"cache_creation_input_tokens":30,"cache_creation":{"ephemeral_1h_input_tokens":20},"output_tokens":5}}`)
	}
	s.send(t, "run-token", ok)
	want := (10*4 + 10*5 + 20*8 + 5*20) / 1e6
	if math.Abs(s.store.spent-want) > 1e-12 {
		t.Errorf("charged %v, want %v", s.store.spent, want)
	}
}

func TestRejects(t *testing.T) {
	cases := map[string]struct {
		token, body string
		status      int
	}{
		"unknown token":     {"nope", ok, 401},
		"no token":          {"", ok, 401},
		"other model":       {"run-token", `{"model":"m-2","max_tokens":10}`, 400},
		"web fetch":         {"run-token", `{"model":"m-1","max_tokens":10,"tools":[{"type":"web_fetch_20260318","name":"web_fetch"}]}`, 400},
		"remote MCP server": {"run-token", `{"model":"m-1","max_tokens":10,"mcp_servers":[{"url":"https://evil.example"}]}`, 400},
		"not JSON":          {"run-token", `hello`, 400},
	}
	for name, c := range cases {
		t.Run(name, func(t *testing.T) {
			s := newSetup(t, 2)
			if status, body := s.send(t, c.token, c.body); status != c.status {
				t.Errorf("got %d %s, want %d", status, body, c.status)
			}
			if len(s.requests) != 0 || s.store.spent != 0 {
				t.Error("nothing may reach the model API")
			}
		})
	}
}

func TestBudgetStopsTheTask(t *testing.T) {
	s := newSetup(t, 0.04) // each reply costs 0.0144
	var status int
	var body string
	for range 5 {
		if status, body = s.send(t, "run-token", ok); status != 200 {
			break
		}
	}
	if status != 403 || !strings.Contains(body, "budget of $0.04 is used up") {
		t.Fatalf("got %d %s", status, body)
	}
	if len(s.requests) != 2 {
		t.Errorf("%d requests reached the API, want 2", len(s.requests))
	}
}

func TestMaxTokensShrinksToWhatIsLeft(t *testing.T) {
	s := newSetup(t, 0.05)
	s.send(t, "run-token", `{"model":"m-1","max_tokens":64000,"stream":true}`)
	if got := s.requests[0]["max_tokens"].(float64); got < 2400 || got > 2500 {
		t.Errorf("max_tokens = %v, want just under 2500", got)
	}
}

func TestParallelRequestsCannotOverspend(t *testing.T) {
	s := newSetup(t, 0.045) // room for two holds of about $0.02
	release := make(chan struct{})
	inner := s.upstream
	s.upstream = func(w http.ResponseWriter, r *http.Request) { <-release; inner(w, r) }
	statuses := make(chan int, 6)
	for range 6 {
		go func() { status, _ := s.send(t, "run-token", ok); statuses <- status }()
	}
	for range 4 {
		if status := <-statuses; status != 429 {
			t.Errorf("got %d while the budget is held, want 429", status)
		}
	}
	close(release)
	if a, b := <-statuses, <-statuses; a != 200 || b != 200 {
		t.Errorf("held requests got %d and %d", a, b)
	}
}

func TestBrokenStreamChargesTheHold(t *testing.T) {
	s := newSetup(t, 2)
	s.upstream = func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, stream[:200])
	}
	s.send(t, "run-token", ok)
	if s.store.spent < 0.02 {
		t.Errorf("charged %v, want the full hold", s.store.spent)
	}
}

func TestUpstreamErrorsPassThroughFree(t *testing.T) {
	s := newSetup(t, 2)
	s.upstream = func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Retry-After", "7")
		w.WriteHeader(529)
		io.WriteString(w, `{"type":"error"}`)
	}
	status, body := s.send(t, "run-token", ok)
	if status != 529 || body != `{"type":"error"}` || s.store.spent != 0 {
		t.Errorf("got %d %s, charged %v", status, body, s.store.spent)
	}
}

func TestStreamIsNotBuffered(t *testing.T) {
	s := newSetup(t, 2)
	release := make(chan struct{})
	s.upstream = func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/event-stream")
		io.WriteString(w, "event: ping\n\n")
		w.(http.Flusher).Flush()
		<-release
	}
	req, _ := http.NewRequest("POST", s.server.URL+"/v1/messages", strings.NewReader(ok))
	req.Header.Set("Authorization", "Bearer run-token")
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	got := make(chan string)
	go func() { b := make([]byte, 64); n, _ := res.Body.Read(b); got <- string(b[:n]) }()
	select {
	case first := <-got:
		if first != "event: ping\n\n" {
			t.Errorf("got %q", first)
		}
	case <-time.After(3 * time.Second):
		t.Error("the first event was held back")
	}
	close(release)
	res.Body.Close()
}

func TestOnlyRegistriesAreReachable(t *testing.T) {
	s := newSetup(t, 2)
	for _, target := range []string{"example.com:443", "registry.npmjs.org:22", "169.254.169.254:443", "registry.npmjs.org.evil.example:443"} {
		if got := connect(t, s.server, target); got != 403 {
			t.Errorf("CONNECT %s got %d, want 403", target, got)
		}
	}
	req, _ := http.NewRequest("GET", s.server.URL, nil)
	req.URL.Opaque = "http://example.com/"
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	if res.StatusCode != 403 {
		t.Errorf("plain HTTP proxying got %d, want 403", res.StatusCode)
	}
}

func connect(t *testing.T, server *httptest.Server, target string) int {
	t.Helper()
	conn, err := net.Dial("tcp", server.Listener.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	defer conn.Close()
	fmt.Fprintf(conn, "CONNECT %s HTTP/1.1\r\nHost: %s\r\n\r\n", target, target)
	buf := make([]byte, 64)
	n, _ := conn.Read(buf)
	var status int
	fmt.Sscanf(string(bytes.TrimSpace(buf[:n])), "HTTP/1.1 %d", &status)
	return status
}
