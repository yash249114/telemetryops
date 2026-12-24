package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

// Run is a live agent run, found by the token its sandbox holds.
type Run struct {
	ID, TaskID    int64
	Model         string
	Budget, Spent float64 // USD, for the whole task
}

type Store interface {
	Run(ctx context.Context, token string) (*Run, error) // nil when the token is not live
	Charge(ctx context.Context, runID int64, u Usage, cost float64) error
	Ping(ctx context.Context) error
}

type pgStore struct{ pool *pgxpool.Pool }

func (s pgStore) Run(ctx context.Context, token string) (*Run, error) {
	sum := sha256.Sum256([]byte(token))
	var r Run
	err := s.pool.QueryRow(ctx, `
		SELECT r.id, r.task_id, r.model, t.budget_usd::float8,
		       (SELECT coalesce(sum(cost_usd), 0)::float8 FROM agent_runs WHERE task_id = t.id)
		FROM agent_runs r JOIN tasks t ON t.id = r.task_id
		WHERE r.token_hash = $1 AND r.finished_at IS NULL
		  AND t.status IN ('planning', 'running', 'verifying', 'reviewing')`,
		hex.EncodeToString(sum[:])).Scan(&r.ID, &r.TaskID, &r.Model, &r.Budget, &r.Spent)
	if errors.Is(err, pgx.ErrNoRows) {
		return nil, nil
	}
	return &r, err
}

func (s pgStore) Charge(ctx context.Context, runID int64, u Usage, cost float64) error {
	_, err := s.pool.Exec(ctx, `
		UPDATE agent_runs SET tokens_in = tokens_in + $2, tokens_out = tokens_out + $3, cost_usd = cost_usd + $4
		WHERE id = $1`, runID, u.In(), u.Output, cost)
	return err
}

func (s pgStore) Ping(ctx context.Context) error { return s.pool.Ping(ctx) }
