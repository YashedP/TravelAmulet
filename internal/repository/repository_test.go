//nolint:wsl_v5 // Repository test helpers group setup and assertions tightly for readability.
package repository_test

import (
	"context"
	"fmt"
	"os"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jmoiron/sqlx"

	dbpkg "github.com/YashedP/TravelAmulet/internal/db"
	"github.com/YashedP/TravelAmulet/internal/identity/store"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

//nolint:gochecknoglobals // Test helper serializes goose package-level migration setup.
var repositoryMigrationMu sync.Mutex

// accountRepository composes identity storage with the product hooks the
// application passes it, so product tests exercise the same transactions.
type accountRepository struct {
	users store.UserRepository
}

type deletedAccount struct {
	Email       string
	DisplayName string
}

func newAccountRepository(database *sqlx.DB) *accountRepository {
	return &accountRepository{users: store.NewUserRepository(database)}
}

func (r *accountRepository) DeleteAccountIfAllowed(ctx context.Context, userID string) (*deletedAccount, error) {
	deletion := &repository.AccountDeletion{UserID: userID}

	email, err := r.users.DeleteAccountIfAllowed(ctx, userID, deletion)
	if err != nil {
		return nil, fmt.Errorf("delete account: %w", err)
	}

	return &deletedAccount{Email: email, DisplayName: deletion.DisplayName}, nil
}

func newRepositoryTestDB(t *testing.T) *sqlx.DB {
	t.Helper()

	name := strings.NewReplacer("/", "_", " ", "_").Replace(t.Name())
	dsn := "file:" + name + "?mode=memory&cache=shared&_pragma=foreign_keys(1)&_pragma=busy_timeout(5000)"

	database, err := sqlx.Open("sqlite", dsn)
	if err != nil {
		t.Fatalf("open sqlite: %v", err)
	}
	t.Cleanup(func() {
		_ = database.Close()
	})
	database.SetMaxOpenConns(1)

	repositoryMigrationMu.Lock()
	defer repositoryMigrationMu.Unlock()

	if err := dbpkg.RunMigrations(database.DB, "sqlite"); err != nil {
		t.Fatalf("run migrations: %v", err)
	}

	assertRepositoryForeignKeysEnabled(t, database)

	return database
}

func newPostgresRepositoryTestDB(t *testing.T) *sqlx.DB {
	t.Helper()

	dsn := os.Getenv("TRAVELAMULET_POSTGRES_TEST_DSN")
	if dsn == "" {
		t.Skip("TRAVELAMULET_POSTGRES_TEST_DSN is not set")
	}

	database, err := sqlx.Open("pgx", dsn)
	if err != nil {
		t.Fatalf("open postgres: %v", err)
	}
	database.SetMaxOpenConns(1)
	database.SetMaxIdleConns(1)

	// A random suffix: parallel tests can start within one clock tick.
	schema := "travelamulet_repository_test_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	quotedSchema := `"` + strings.ReplaceAll(schema, `"`, `""`) + `"`
	if _, err := database.ExecContext(context.Background(), "CREATE SCHEMA "+quotedSchema); err != nil {
		_ = database.Close()
		t.Fatalf("create postgres schema: %v", err)
	}
	if _, err := database.ExecContext(context.Background(), "SET search_path TO "+quotedSchema); err != nil {
		_ = database.Close()
		t.Fatalf("set postgres search path: %v", err)
	}

	t.Cleanup(func() {
		_, _ = database.ExecContext(context.Background(), "SET search_path TO public")
		_, _ = database.ExecContext(context.Background(), "DROP SCHEMA IF EXISTS "+quotedSchema+" CASCADE")
		_ = database.Close()
	})

	repositoryMigrationMu.Lock()
	defer repositoryMigrationMu.Unlock()

	if err := dbpkg.RunMigrations(database.DB, "pgx"); err != nil {
		t.Fatalf("run postgres migrations: %v", err)
	}

	return database
}

func repositoryTestNow() time.Time {
	return time.Date(2026, 7, 4, 12, 0, 0, 0, time.UTC)
}

func mustExec(t *testing.T, database *sqlx.DB, query string, args ...any) {
	t.Helper()

	if _, err := database.ExecContext(context.Background(), query, args...); err != nil {
		t.Fatalf("exec query %q: %v", query, err)
	}
}

func mustCount(t *testing.T, database *sqlx.DB, query string, args ...any) int {
	t.Helper()

	var count int
	if err := database.GetContext(context.Background(), &count, query, args...); err != nil {
		t.Fatalf("count query %q: %v", query, err)
	}

	return count
}

func assertRepositoryForeignKeysEnabled(t *testing.T, database *sqlx.DB) {
	t.Helper()

	var foreignKeys int
	if err := database.GetContext(context.Background(), &foreignKeys, "PRAGMA foreign_keys"); err != nil {
		t.Fatalf("read PRAGMA foreign_keys: %v", err)
	}
	if foreignKeys != 1 {
		t.Fatalf("PRAGMA foreign_keys = %d, want 1", foreignKeys)
	}
}

func seedUser(t *testing.T, database *sqlx.DB, id string) {
	t.Helper()

	seedUserWithEmail(t, database, id, id+"@example.com")
}

func seedUserWithEmail(t *testing.T, database *sqlx.DB, id, email string) {
	t.Helper()

	now := repositoryTestNow()
	passwordHash := "hash-" + id
	mustExec(
		t,
		database,
		`INSERT INTO users (id, email, password_hash, created_at) VALUES ($1, $2, $3, $4)`,
		id,
		email,
		&passwordHash,
		timestamp.From(now),
	)
}

func seedSession(t *testing.T, database *sqlx.DB, id, userID, tokenHash string) {
	t.Helper()

	now := repositoryTestNow()
	session := &model.Session{
		ID:                   id,
		UserID:               userID,
		TokenHash:            tokenHash,
		UserAgent:            "repository-test-agent",
		IPAddress:            "203.0.113.10",
		ExpiresAt:            timestamp.From(now.Add(24 * time.Hour)),
		CreatedAt:            timestamp.From(now),
		LastSeenAt:           timestamp.From(now),
		RecentAuthVerifiedAt: timestamp.From(now),
	}
	mustExec(
		t,
		database,
		`INSERT INTO sessions (
			id, user_id, token_hash, user_agent, ip_address, expires_at, created_at, last_seen_at, recent_auth_verified_at
		) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)`,
		session.ID,
		session.UserID,
		session.TokenHash,
		session.UserAgent,
		session.IPAddress,
		session.ExpiresAt,
		session.CreatedAt,
		session.LastSeenAt,
		session.RecentAuthVerifiedAt,
	)
}
