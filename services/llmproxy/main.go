// Command llmproxy is the only way out of a sandbox. It adds the model key,
// enforces each task's budget, and tunnels to package registries.
package main

import (
	"context"
	_ "embed"
	"encoding/json"
	"log"
	"net/http"
	"os"
	"strings"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"
)

//go:embed prices.json
var pricesJSON []byte

func env(key, fallback string) string {
	if v := os.Getenv(key); v != "" {
		return v
	}
	return fallback
}

func main() {
	addr := env("LISTEN_ADDR", ":8080")
	if len(os.Args) > 1 && os.Args[1] == "health" {
		res, err := http.Get("http://127.0.0.1" + addr + "/healthz")
		if err != nil || res.StatusCode != http.StatusOK {
			os.Exit(1)
		}
		return
	}

	var prices map[string]Price
	if err := json.Unmarshal(pricesJSON, &prices); err != nil {
		log.Fatal(err)
	}
	pool, err := pgxpool.New(context.Background(), os.Getenv("DATABASE_URL"))
	if err != nil {
		log.Fatal(err)
	}
	if os.Getenv("ANTHROPIC_API_KEY") == "" {
		log.Print("ANTHROPIC_API_KEY is not set; model requests answer 503")
	}

	proxy := NewProxy(pgStore{pool}, prices, os.Getenv("ANTHROPIC_API_KEY"), env("ANTHROPIC_UPSTREAM", "https://api.anthropic.com"))
	proxy.registries = strings.Split(env("REGISTRY_HOSTS", strings.Join(defaultRegistries, ",")), ",")
	server := &http.Server{Addr: addr, Handler: proxy, ReadHeaderTimeout: 10 * time.Second}
	log.Printf("llmproxy listening on %s", addr)
	log.Fatal(server.ListenAndServe())
}
