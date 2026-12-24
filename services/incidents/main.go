// Command incidents turns repeated errors into incidents and alerts Slack once for each.
package main

import (
	"context"
	"log"
	"net/http"
	"os"
	"strconv"
	"sync/atomic"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

func number(key string, fallback int) int {
	if n, err := strconv.Atoi(os.Getenv(key)); err == nil && n > 0 {
		return n
	}
	return fallback
}

func main() {
	if len(os.Args) > 1 && os.Args[1] == "health" {
		res, err := http.Get("http://127.0.0.1:8080/healthz")
		if err != nil || res.StatusCode != http.StatusOK {
			os.Exit(1)
		}
		return
	}
	ctx := context.Background()
	pool, err := pgxpool.New(ctx, os.Getenv("DATABASE_URL"))
	if err != nil {
		log.Fatal(err)
	}
	engine := &Engine{
		pool: pool,
		rules: Rules{
			Errors: number("INCIDENT_ERRORS", 5),
			Window: time.Duration(number("INCIDENT_WINDOW_MINUTES", 5)) * time.Minute,
			Quiet:  time.Duration(number("INCIDENT_QUIET_MINUTES", 30)) * time.Minute,
		},
		slack: Slack{url: os.Getenv("SLACK_API_URL"), token: os.Getenv("SLACK_BOT_TOKEN"), channel: os.Getenv("SLACK_CHANNEL")},
	}
	if !engine.slack.ready() {
		log.Print("SLACK_BOT_TOKEN and SLACK_CHANNEL are not both set; incidents open without alerts")
	}

	var last atomic.Int64
	last.Store(time.Now().Unix())
	http.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		if time.Now().Unix()-last.Load() > 60 {
			http.Error(w, "engine is stuck", http.StatusServiceUnavailable)
		}
	})
	go func() { log.Fatal(http.ListenAndServe(":8080", nil)) }()

	log.Print("incident engine started")
	for {
		if err := engine.Tick(ctx); err != nil {
			log.Printf("tick: %v", err)
		} else {
			last.Store(time.Now().Unix())
		}
		time.Sleep(3 * time.Second)
	}
}
