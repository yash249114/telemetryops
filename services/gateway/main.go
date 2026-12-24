// Command gateway receives telemetry: it checks, redacts, fingerprints and stores events.
package main

import (
	"context"
	"log"
	"net/http"
	"os"
	"strconv"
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
	pool, err := pgxpool.New(context.Background(), os.Getenv("DATABASE_URL"))
	if err != nil {
		log.Fatal(err)
	}
	gateway := NewGateway(pool, number("EVENTS_PER_SECOND", 100), number("EVENTS_BURST", 1000), number("MAX_IN_FLIGHT", 64))
	server := &http.Server{
		Addr: ":8080", Handler: gateway,
		ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 30 * time.Second,
	}
	log.Print("gateway listening on :8080")
	log.Fatal(server.ListenAndServe())
}
