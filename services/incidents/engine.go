package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Rules decide when an incident opens and when it is over.
type Rules struct {
	Errors int
	Window time.Duration
	Quiet  time.Duration
}

type Engine struct {
	pool  *pgxpool.Pool
	rules Rules
	slack Slack
}

// Tick can run in several copies at once: the unique index allows one active
// incident per error, and row locks allow one alert per incident.
func (e *Engine) Tick(ctx context.Context) error {
	// Active incidents first, so a repeat counts towards the one that is open.
	// shortcut: recounts an incident's events on each repeat, move to a counter table past about a million events per incident.
	if _, err := e.pool.Exec(ctx, `
		UPDATE incidents i SET count = s.n, last_seen = s.last,
		       severity = CASE WHEN s.fatal THEN 'fatal' ELSE i.severity END
		FROM incidents a CROSS JOIN LATERAL (
		  SELECT count(*) AS n, max(ts) AS last, bool_or(severity = 'fatal') AS fatal FROM events
		  WHERE project_id = a.project_id AND fingerprint = a.fingerprint AND ts >= a.first_seen
		    AND severity IN ('error', 'fatal')) s
		WHERE i.id = a.id AND a.status <> 'resolved' AND s.n > a.count
		  AND EXISTS (SELECT 1 FROM events WHERE project_id = a.project_id AND fingerprint = a.fingerprint
		              AND ts >= a.last_seen - interval '1 minute')`); err != nil {
		return fmt.Errorf("update: %w", err)
	}

	if _, err := e.pool.Exec(ctx, `
		UPDATE incidents SET status = 'resolved'
		WHERE status <> 'resolved' AND last_seen < now() - make_interval(secs => $1)`, e.rules.Quiet.Seconds()); err != nil {
		return fmt.Errorf("resolve: %w", err)
	}

	if _, err := e.pool.Exec(ctx, `
		INSERT INTO incidents (project_id, fingerprint, severity, count, first_seen, last_seen, title)
		SELECT project_id, fingerprint, CASE WHEN bool_or(severity = 'fatal') THEN 'fatal' ELSE 'error' END,
		       count(*), min(ts), max(ts), left((array_agg(payload->>'message' ORDER BY ts DESC))[1], 200)
		FROM events e
		WHERE severity IN ('error', 'fatal') AND ts > now() - make_interval(secs => $1)
		  AND NOT EXISTS (SELECT 1 FROM incidents i WHERE i.project_id = e.project_id AND i.fingerprint = e.fingerprint
		                  AND (i.status <> 'resolved' OR i.last_seen >= e.ts))
		GROUP BY project_id, fingerprint
		HAVING count(*) >= $2 OR bool_or(severity = 'fatal')
		ON CONFLICT DO NOTHING`, e.rules.Window.Seconds(), e.rules.Errors); err != nil {
		return fmt.Errorf("open: %w", err)
	}
	return e.alert(ctx)
}

type incident struct {
	id                    int64
	repo, title, severity string
	count                 int
}

func (e *Engine) alert(ctx context.Context) error {
	if !e.slack.ready() {
		return nil
	}
	for {
		sent, err := e.alertOne(ctx)
		if err != nil || !sent {
			return err
		}
	}
}

// alertOne holds the row lock while it posts, so two engines cannot send the same alert.
func (e *Engine) alertOne(ctx context.Context) (bool, error) {
	tx, err := e.pool.Begin(ctx)
	if err != nil {
		return false, err
	}
	defer tx.Rollback(ctx)
	var i incident
	err = tx.QueryRow(ctx, `
		SELECT i.id, p.repo_full_name, i.title, i.severity, i.count FROM incidents i JOIN projects p ON p.id = i.project_id
		WHERE i.alerted_at IS NULL AND i.status = 'open' ORDER BY i.id LIMIT 1 FOR UPDATE OF i SKIP LOCKED`).
		Scan(&i.id, &i.repo, &i.title, &i.severity, &i.count)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	if err := e.slack.post(ctx, i); err != nil {
		return false, fmt.Errorf("alert for incident %d: %w", i.id, err)
	}
	if _, err := tx.Exec(ctx, "UPDATE incidents SET alerted_at = now() WHERE id = $1", i.id); err != nil {
		return false, err
	}
	log.Printf("incident %d: alert sent", i.id)
	return true, tx.Commit(ctx)
}

type Slack struct{ url, token, channel string }

func (s Slack) ready() bool { return s.token != "" && s.channel != "" }

// Telemetry is untrusted, so it must not be able to mention people or make links.
var escape = strings.NewReplacer("&", "&amp;", "<", "&lt;", ">", "&gt;", "`", "'")

func (s Slack) post(ctx context.Context, i incident) error {
	text := fmt.Sprintf("%s incident %d in %s: %s", strings.ToUpper(i.severity[:1])+i.severity[1:], i.id, escape.Replace(i.repo), escape.Replace(i.title))
	body, _ := json.Marshal(map[string]any{
		"channel": s.channel, "text": text,
		"blocks": []any{
			map[string]any{"type": "section", "text": map[string]string{"type": "mrkdwn",
				"text": fmt.Sprintf("*%s*\n%d events so far", text, i.count)}},
			map[string]any{"type": "actions", "elements": []any{map[string]any{
				"type": "button", "action_id": "investigate", "value": strconv.FormatInt(i.id, 10), "style": "primary",
				"text": map[string]string{"type": "plain_text", "text": "Investigate"}}}},
		},
	})
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	base := s.url
	if base == "" {
		base = "https://slack.com/api"
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, base+"/chat.postMessage", bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+s.token)
	req.Header.Set("Content-Type", "application/json; charset=utf-8")
	res, err := http.DefaultClient.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	var answer struct {
		OK    bool   `json:"ok"`
		Error string `json:"error"`
	}
	if err := json.NewDecoder(res.Body).Decode(&answer); err != nil {
		return fmt.Errorf("Slack answered HTTP %d", res.StatusCode)
	}
	if !answer.OK {
		return fmt.Errorf("Slack refused: %s", answer.Error)
	}
	return nil
}
