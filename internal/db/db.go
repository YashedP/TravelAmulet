package db

import (
	"context"
	"database/sql"
	"fmt"
	"log/slog"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/stdlib"
	"github.com/jmoiron/sqlx"
	_ "modernc.org/sqlite"

	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

const (
	dataDirMode = 0o755
	// Part of the budget in docs/platform.md, "Connections": two versions of the
	// API run during a release, and PostgreSQL has 50 for everybody.
	maxOpenConns    = 7
	maxIdleConns    = 4
	connMaxLifetime = 5 * time.Minute
	// connectTimeout ends an attempt that began while PostgreSQL restarted. Its first
	// packet went to an address that is gone, and the system repeats it there for over
	// two minutes. A new attempt finds the new server at once.
	connectTimeout          = 5 * time.Second
	sqliteBusyTimeoutPragma = "_pragma=busy_timeout(5000)"
	sqliteForeignKeysPragma = "_pragma=foreign_keys(1)"
)

func Init(ctx context.Context, driver, connection string) (*sqlx.DB, error) {
	// SQLite: create data directory if needed
	if driver == "sqlite" {
		dir := filepath.Dir(connection)

		err := os.MkdirAll(dir, dataDirMode)
		if err != nil {
			return nil, fmt.Errorf("failed to create data directory: %w", err)
		}
	}

	connection = normalizeConnection(driver, connection)

	// The pool is opened through telemetry so queries inside a request are traced.
	pool, err := open(driver, connection)
	if err != nil {
		return nil, fmt.Errorf("failed to connect: %w", err)
	}

	db := sqlx.NewDb(pool, driver)

	// Connection pool configuration (good defaults for all drivers)
	db.SetMaxOpenConns(maxOpenConns)
	db.SetMaxIdleConns(maxIdleConns)
	db.SetConnMaxLifetime(connMaxLifetime)

	slog.Info("database connected", "driver", driver)

	err = db.PingContext(ctx)
	if err != nil {
		_ = db.Close()

		return nil, fmt.Errorf("failed to ping database: %w", err)
	}

	return db, nil
}

func open(driver, connection string) (*sql.DB, error) {
	if driver != "pgx" {
		return telemetry.OpenDB(driver, connection) //nolint:wrapcheck // Says what failed.
	}

	config, err := postgresConfig(connection)
	if err != nil {
		return nil, err
	}

	return telemetry.OpenDBConnector(stdlib.GetConnector(*config), driver), nil
}

// postgresConfig adds connectTimeout unless the connection string has its own.
func postgresConfig(connection string) (*pgx.ConnConfig, error) {
	config, err := pgx.ParseConfig(connection)
	if err != nil {
		return nil, fmt.Errorf("read connection string: %w", err)
	}

	if config.ConnectTimeout == 0 {
		config.ConnectTimeout = connectTimeout
	}

	return config, nil
}

func normalizeConnection(driver, connection string) string {
	if driver != "sqlite" {
		return connection
	}

	connection = appendSQLitePragmaIfMissing(connection, "busy_timeout", sqliteBusyTimeoutPragma)
	if !sqliteDSNHasEnabledForeignKeys(connection) {
		connection = appendSQLitePragma(connection, sqliteForeignKeysPragma)
	}

	return connection
}

func appendSQLitePragmaIfMissing(connection, queryKey, pragma string) string {
	if sqliteDSNHasPragma(connection, queryKey) {
		return connection
	}

	return appendSQLitePragma(connection, pragma)
}

func appendSQLitePragma(connection, pragma string) string {
	separator := "?"
	if strings.Contains(connection, "?") {
		separator = "&"
	}

	if strings.HasSuffix(connection, "?") || strings.HasSuffix(connection, "&") {
		separator = ""
	}

	return connection + separator + pragma
}

func sqliteDSNHasPragma(connection, pragmaName string) bool {
	return len(sqliteDSNPragmaValues(connection, pragmaName)) > 0
}

func sqliteDSNHasEnabledForeignKeys(connection string) bool {
	values := sqliteDSNPragmaValues(connection, "foreign_keys")
	if len(values) == 0 {
		return false
	}

	value := strings.ToLower(strings.Join(strings.Fields(values[len(values)-1]), ""))

	return value == "foreign_keys(1)" || value == "foreign_keys(on)" ||
		value == "foreign_keys=true" || value == "foreign_keys=yes"
}

func sqliteDSNPragmaValues(connection, pragmaName string) []string {
	_, query, ok := strings.Cut(connection, "?")
	if !ok {
		return nil
	}

	var values []string

	for parameter := range strings.SplitSeq(query, "&") {
		rawKey, rawValue, hasValue := strings.Cut(parameter, "=")
		if !hasValue {
			continue
		}

		key, err := url.QueryUnescape(rawKey)
		if err != nil || key != "_pragma" {
			continue
		}

		value, err := url.QueryUnescape(rawValue)
		if err != nil {
			continue
		}

		name := value
		if index := strings.IndexAny(name, "=("); index >= 0 {
			name = name[:index]
		}

		if strings.EqualFold(strings.TrimSpace(name), pragmaName) {
			values = append(values, value)
		}
	}

	return values
}
