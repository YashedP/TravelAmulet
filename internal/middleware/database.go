package middleware

import (
	"context"
	"database/sql"
	"errors"
	"log/slog"
	"net/http"
	"time"

	"github.com/YashedP/TravelAmulet/internal/api"
)

// databaseWait is how long a request waits for a database connection before it
// is told to come back.
const databaseWait = time.Second

type connectionPool interface {
	Conn(ctx context.Context) (*sql.Conn, error)
}

// RequireDatabaseConnection answers 503 when no connection of the pool becomes
// free in time. Without it a request would wait inside its handler for as long as
// the visitor does, and hold up everyone behind it. The connection goes back at
// once: this only asks whether the pool keeps up.
func RequireDatabaseConnection(pool connectionPool) func(api.HandlerFunc) api.HandlerFunc {
	return func(next api.HandlerFunc) api.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) error {
			ctx, cancel := context.WithTimeout(r.Context(), databaseWait)
			defer cancel()

			connection, err := pool.Conn(ctx)
			if err == nil {
				_ = connection.Close()

				return next(w, r)
			}

			if errors.Is(err, context.DeadlineExceeded) && r.Context().Err() == nil {
				slog.WarnContext(r.Context(), "no database connection was free")

				return api.Busy()
			}

			// Anything else is not about how many visitors there are. The handler
			// meets the same failure and knows what it means there.
			return next(w, r)
		}
	}
}
