package api

import (
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"

	"github.com/jackc/pgx/v5/pgconn"
)

const (
	busyCode = "server_busy"
	// busyRetrySeconds is for Retry-After. A burst that fills the pool is over by then.
	busyRetrySeconds = "2"
	// pgTooManyConnections is PostgreSQL's code when all of its connections are taken.
	pgTooManyConnections = "53300"
)

type HandlerFunc func(http.ResponseWriter, *http.Request) error

func Handle(next HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		if err := next(w, r); err != nil {
			WriteError(w, r, err)
		}
	}
}

func WriteError(w http.ResponseWriter, r *http.Request, err error) {
	if pgErr, ok := errors.AsType[*pgconn.PgError](err); ok && pgErr.Code == pgTooManyConnections {
		slog.WarnContext(r.Context(), "the database has no connection left", "error", err)

		err = Busy()
	}

	if apiErr, ok := errors.AsType[*ProblemError](err); ok {
		if apiErr.problem.Code == busyCode {
			w.Header().Set("Retry-After", busyRetrySeconds)
		}

		writeProblem(r.Context(), w, apiErr.Problem())

		return
	}

	slog.ErrorContext(r.Context(), "unhandled api error", "error", err)
	writeProblem(r.Context(), w, NewProblem(
		http.StatusInternalServerError,
		"internal_error",
		"Internal server error",
		"An unexpected error occurred.",
	))
}

func writeProblem(ctx context.Context, w http.ResponseWriter, problem Problem) {
	w.Header().Set("Content-Type", ProblemContentType)
	w.WriteHeader(problem.Status)

	if err := json.NewEncoder(w).Encode(problem); err != nil {
		slog.DebugContext(ctx, "failed to encode problem response", "error", err)
	}
}
