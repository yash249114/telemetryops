package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"slices"
	"strings"
	"sync"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

const (
	maxBody  = 1 << 20
	maxBatch = 500
)

var severities = []string{"debug", "info", "warning", "error", "fatal"}

type Event struct {
	Type        string         `json:"type"`
	Severity    string         `json:"severity"`
	Message     string         `json:"message"`
	Stack       string         `json:"stack,omitempty"`
	Fingerprint string         `json:"fingerprint,omitempty"`
	Timestamp   string         `json:"timestamp,omitempty"`
	Context     map[string]any `json:"context,omitempty"`
}

type Gateway struct {
	pool     *pgxpool.Pool
	limits   *limiter
	inFlight chan struct{}
}

func NewGateway(pool *pgxpool.Pool, perSecond, burst, inFlight int) *Gateway {
	return &Gateway{pool: pool, limits: newLimiter(float64(perSecond), float64(burst)), inFlight: make(chan struct{}, inFlight)}
}

func reply(w http.ResponseWriter, status int, body any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	json.NewEncoder(w).Encode(body)
}

func refuse(w http.ResponseWriter, status int, reason string) {
	if status == http.StatusTooManyRequests {
		w.Header().Set("Retry-After", "5")
	}
	reply(w, status, map[string]string{"error": reason})
}

func (g *Gateway) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	switch {
	case r.URL.Path == "/healthz":
		if g.pool.Ping(r.Context()) != nil {
			refuse(w, http.StatusServiceUnavailable, "database unavailable")
		}
	case r.URL.Path != "/v1/events":
		refuse(w, http.StatusNotFound, "not found")
	case r.Method != http.MethodPost:
		refuse(w, http.StatusMethodNotAllowed, "use POST")
	default:
		g.events(w, r)
	}
}

func (g *Gateway) events(w http.ResponseWriter, r *http.Request) {
	select { // refuse early instead of queueing without limit
	case g.inFlight <- struct{}{}:
		defer func() { <-g.inFlight }()
	default:
		refuse(w, http.StatusTooManyRequests, "overloaded")
		return
	}

	key, _ := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
	sum := sha256.Sum256([]byte(key))
	hash := hex.EncodeToString(sum[:])
	var project int64
	err := g.pool.QueryRow(r.Context(), `
		SELECT p.id FROM api_keys k JOIN projects p ON p.id = k.project_id AND p.enabled
		WHERE k.hash = $1 AND k.scope = 'ingest' AND k.revoked_at IS NULL`, hash).Scan(&project)
	if errors.Is(err, pgx.ErrNoRows) {
		refuse(w, http.StatusUnauthorized, "invalid API key")
		return
	}
	if err != nil {
		log.Printf("key lookup: %v", err)
		refuse(w, http.StatusServiceUnavailable, "database unavailable")
		return
	}

	raw, err := io.ReadAll(http.MaxBytesReader(w, r.Body, maxBody))
	if err != nil {
		refuse(w, http.StatusRequestEntityTooLarge, "batch is larger than 1 MB")
		return
	}
	var batch struct {
		Events []Event `json:"events"`
	}
	if err := json.Unmarshal(raw, &batch); err != nil {
		refuse(w, http.StatusBadRequest, "body must be {\"events\": [...]}")
		return
	}
	if len(batch.Events) == 0 || len(batch.Events) > maxBatch {
		refuse(w, http.StatusBadRequest, fmt.Sprintf("send 1 to %d events", maxBatch))
		return
	}
	for i := range batch.Events {
		if reason := batch.Events[i].check(); reason != "" {
			refuse(w, http.StatusBadRequest, fmt.Sprintf("event %d: %s", i, reason))
			return
		}
	}
	if !g.limits.allow(hash, float64(len(batch.Events)), time.Now()) {
		refuse(w, http.StatusTooManyRequests, "rate limit reached")
		return
	}
	if err := g.store(r.Context(), project, batch.Events); err != nil {
		log.Printf("insert: %v", err)
		refuse(w, http.StatusServiceUnavailable, "could not store events")
		return
	}
	reply(w, http.StatusAccepted, map[string]int{"accepted": len(batch.Events)})
}

func (e *Event) check() string {
	switch {
	case e.Type == "" || len(e.Type) > 100:
		return "type is required, up to 100 characters"
	case !slices.Contains(severities, e.Severity):
		return "severity must be one of " + strings.Join(severities, ", ")
	case e.Message == "":
		return "message is required"
	case len(e.Fingerprint) > 200:
		return "fingerprint is longer than 200 characters"
	}
	return ""
}

func (g *Gateway) store(ctx context.Context, project int64, events []Event) error {
	// ts is the arrival time, so a wrong clock on the sender cannot hide or fake an incident.
	_, err := g.pool.CopyFrom(ctx, pgx.Identifier{"events"}, []string{"project_id", "type", "severity", "fingerprint", "payload"},
		pgx.CopyFromSlice(len(events), func(i int) ([]any, error) {
			e := events[i]
			e.redact()
			payload, err := json.Marshal(e)
			return []any{project, e.Type, e.Severity, e.fingerprint(), payload}, err
		}))
	return err
}

// limiter is a token bucket per API key.
type limiter struct {
	mu          sync.Mutex
	rate, burst float64
	buckets     map[string]*bucket
}

type bucket struct {
	tokens float64
	last   time.Time
}

func newLimiter(rate, burst float64) *limiter {
	return &limiter{rate: rate, burst: burst, buckets: map[string]*bucket{}}
}

func (l *limiter) allow(key string, n float64, now time.Time) bool {
	l.mu.Lock()
	defer l.mu.Unlock()
	b, ok := l.buckets[key]
	if !ok { // only valid keys get here, so the map stays small
		b = &bucket{tokens: l.burst, last: now}
		l.buckets[key] = b
	}
	b.tokens = min(l.burst, b.tokens+now.Sub(b.last).Seconds()*l.rate)
	b.last = now
	if b.tokens < n {
		return false
	}
	b.tokens -= n
	return true
}
