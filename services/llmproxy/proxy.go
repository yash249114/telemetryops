package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"slices"
	"strings"
	"sync"
	"time"
)

const (
	maxBody      = 32 << 20 // the API's own request limit
	minMaxTokens = 1024     // below this a reply is not worth buying
)

var defaultRegistries = []string{
	"registry.npmjs.org", "pypi.org", "files.pythonhosted.org", "proxy.golang.org", "sum.golang.org",
}

type Proxy struct {
	store         Store
	prices        map[string]Price
	key, upstream string
	registries    []string
	client        *http.Client

	mu       sync.Mutex
	reserved map[int64]float64 // USD held by requests in flight, per task
}

func NewProxy(store Store, prices map[string]Price, key, upstream string) *Proxy {
	return &Proxy{
		store: store, prices: prices, key: key, upstream: strings.TrimRight(upstream, "/"),
		registries: defaultRegistries, client: &http.Client{}, reserved: map[int64]float64{},
	}
}

func (p *Proxy) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	switch {
	case r.Method == http.MethodConnect:
		p.tunnel(w, r)
	case r.URL.Host != "": // plain-HTTP forward proxying is not offered
		apiError(w, http.StatusForbidden, "permission_error", "Only package registries are reachable")
	case r.URL.Path == "/healthz":
		if err := p.store.Ping(r.Context()); err != nil {
			http.Error(w, "database unavailable", http.StatusServiceUnavailable)
		}
	case r.Method == http.MethodPost && r.URL.Path == "/v1/messages":
		p.messages(w, r)
	default:
		apiError(w, http.StatusNotFound, "not_found_error", "Not found")
	}
}

func apiError(w http.ResponseWriter, status int, kind, message string) {
	w.Header().Set("Content-Type", "application/json")
	if status != http.StatusTooManyRequests {
		w.Header().Set("X-Should-Retry", "false")
	}
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(map[string]any{
		"type": "error", "error": map[string]string{"type": kind, "message": message},
	})
}

func (p *Proxy) messages(w http.ResponseWriter, r *http.Request) {
	token, _ := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
	run, err := p.store.Run(r.Context(), token)
	if err != nil {
		log.Printf("run lookup: %v", err)
		apiError(w, http.StatusServiceUnavailable, "api_error", "Database unavailable")
		return
	}
	if run == nil {
		apiError(w, http.StatusUnauthorized, "authentication_error", "Unknown or finished run")
		return
	}
	if p.key == "" {
		apiError(w, http.StatusServiceUnavailable, "api_error", "ANTHROPIC_API_KEY is not configured")
		return
	}

	raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxBody))
	if err != nil {
		apiError(w, http.StatusRequestEntityTooLarge, "request_too_large", "Request too large")
		return
	}
	// RawMessage keeps every field we do not touch byte for byte.
	var body map[string]json.RawMessage
	if json.Unmarshal(raw, &body) != nil {
		apiError(w, http.StatusBadRequest, "invalid_request_error", "Body must be a JSON object")
		return
	}
	if msg := check(body, run.Model); msg != "" {
		apiError(w, http.StatusBadRequest, "invalid_request_error", msg)
		return
	}
	price, ok := p.prices[run.Model]
	if !ok {
		apiError(w, http.StatusBadRequest, "invalid_request_error", "No price for model "+run.Model+" in prices.json, so its budget cannot be enforced")
		return
	}

	var maxTokens int64
	json.Unmarshal(body["max_tokens"], &maxTokens)
	granted, hold, status := p.reserve(run, price, int64(len(raw)), maxTokens)
	if status != 0 {
		if status == http.StatusTooManyRequests {
			w.Header().Set("Retry-After", "5")
			apiError(w, status, "rate_limit_error", "Budget is held by parallel requests")
		} else {
			apiError(w, status, "permission_error", fmt.Sprintf("Task budget of $%.2f is used up", run.Budget))
		}
		return
	}
	defer p.release(run.TaskID, hold)
	body["max_tokens"], _ = json.Marshal(granted)
	out, _ := json.Marshal(body)

	req, _ := http.NewRequestWithContext(r.Context(), http.MethodPost, p.upstream+r.URL.RequestURI(), bytes.NewReader(out))
	for name, values := range r.Header {
		if n := strings.ToLower(name); strings.HasPrefix(n, "anthropic-") || strings.HasPrefix(n, "x-claude-code-") ||
			n == "content-type" || n == "user-agent" {
			req.Header[name] = values
		}
	}
	req.Header.Set("X-Api-Key", p.key)

	res, err := p.client.Do(req)
	if err != nil {
		// The upstream may have started work we can no longer see, so the hold is charged.
		p.charge(run, Usage{}, hold)
		if r.Context().Err() == nil {
			log.Printf("run %d: upstream: %v", run.ID, err)
			apiError(w, http.StatusBadGateway, "api_error", "Model API unreachable")
		}
		return
	}
	defer res.Body.Close()
	for name, values := range res.Header {
		if n := strings.ToLower(name); n != "content-length" && n != "connection" && n != "transfer-encoding" && n != "set-cookie" {
			w.Header()[name] = values
		}
	}
	w.WriteHeader(res.StatusCode)

	meter := &meter{stream: strings.HasPrefix(res.Header.Get("Content-Type"), "text/event-stream")}
	copyErr := relay(w, res.Body, meter)
	if res.StatusCode >= 300 {
		return // errors are not billed
	}
	usage, model, complete := meter.result()
	if !complete || copyErr != nil {
		p.charge(run, usage, max(hold, p.cost(model, price, usage)))
		return
	}
	p.charge(run, usage, p.cost(model, price, usage))
}

// check rejects anything that would let a sandbox leave the run's model or
// reach the internet through the model API.
func check(body map[string]json.RawMessage, model string) string {
	var got string
	if json.Unmarshal(body["model"], &got); got != model {
		return "This run may only use model " + model
	}
	for _, field := range []string{"mcp_servers", "container", "fallbacks", "speed", "thread"} {
		if _, ok := body[field]; ok {
			return field + ": Extra inputs are not permitted"
		}
	}
	var tools []struct {
		Type string `json:"type"`
	}
	if raw, ok := body["tools"]; ok && json.Unmarshal(raw, &tools) != nil {
		return "tools: must be a list of objects"
	}
	for _, t := range tools {
		if t.Type != "" && t.Type != "custom" {
			return "Input tag '" + t.Type + "' found using 'type' does not match any of the expected tags: 'custom'"
		}
	}
	return ""
}

// reserve holds the worst case for one request so that parallel agents cannot
// overspend together. It lowers max_tokens when the budget is nearly used up.
func (p *Proxy) reserve(run *Run, price Price, bodyBytes, maxTokens int64) (granted int64, hold float64, status int) {
	p.mu.Lock()
	defer p.mu.Unlock()
	input := float64(bodyBytes) / 3 * price.CacheWrite1h / 1e6 // about 3 bytes per token, at the dearest input rate
	left := run.Budget - run.Spent - p.reserved[run.TaskID] - input
	granted = min(maxTokens, int64(left/price.Output*1e6))
	if granted < min(maxTokens, minMaxTokens) || granted < 1 {
		if p.reserved[run.TaskID] > 0 {
			return 0, 0, http.StatusTooManyRequests
		}
		return 0, 0, http.StatusForbidden
	}
	hold = input + float64(granted)*price.Output/1e6
	p.reserved[run.TaskID] += hold
	return granted, hold, 0
}

func (p *Proxy) release(task int64, hold float64) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.reserved[task] -= hold; p.reserved[task] < 1e-9 {
		delete(p.reserved, task)
	}
}

// cost uses the model that answered, or the run's own price if it is unlisted.
func (p *Proxy) cost(model string, fallback Price, u Usage) float64 {
	if price, ok := p.prices[model]; ok {
		return price.Cost(u)
	}
	return fallback.Cost(u)
}

func (p *Proxy) charge(run *Run, u Usage, cost float64) {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := p.store.Charge(ctx, run.ID, u, cost); err != nil {
		log.Printf("run %d: could not record $%.6f: %v", run.ID, cost, err)
	}
}

func relay(w http.ResponseWriter, body io.Reader, m *meter) error {
	flush := http.NewResponseController(w)
	buf := make([]byte, 32<<10)
	for {
		n, err := body.Read(buf)
		if n > 0 {
			m.Write(buf[:n])
			if _, werr := w.Write(buf[:n]); werr != nil {
				return werr
			}
			flush.Flush()
		}
		if err == io.EOF {
			return nil
		}
		if err != nil {
			return err
		}
	}
}

func (p *Proxy) tunnel(w http.ResponseWriter, r *http.Request) {
	host, port, err := net.SplitHostPort(r.Host)
	if err != nil || port != "443" || !slices.Contains(p.registries, strings.ToLower(host)) {
		log.Printf("blocked CONNECT %q", r.Host)
		http.Error(w, "Only package registries are reachable", http.StatusForbidden)
		return
	}
	upstream, err := net.DialTimeout("tcp", net.JoinHostPort(host, port), 10*time.Second)
	if err != nil {
		http.Error(w, "Registry unreachable", http.StatusBadGateway)
		return
	}
	defer upstream.Close()
	client, buffered, err := http.NewResponseController(w).Hijack()
	if err != nil {
		http.Error(w, "Tunnel failed", http.StatusInternalServerError)
		return
	}
	defer client.Close()
	io.WriteString(client, "HTTP/1.1 200 Connection Established\r\n\r\n")
	done := make(chan struct{}, 2)
	go func() { io.Copy(upstream, buffered); done <- struct{}{} }()
	go func() { io.Copy(client, upstream); done <- struct{}{} }()
	<-done
}
