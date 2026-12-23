package main

import (
	"context"
	"fmt"
	"log/slog"
	"time"

	"github.com/jmoiron/sqlx"
	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kgo"

	"github.com/YashedP/TravelAmulet/internal/db"
	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/pipeline"
)

const (
	// The database allows 50 connections for everything.
	databaseConnections = 3
	startRetry          = 2 * time.Second
	// maxBufferedBytes is how much a producer holds while Kafka is away.
	maxBufferedBytes = 16 << 20
	producerLinger   = 50 * time.Millisecond
)

func runTopics(ctx context.Context, env environment, _ []string) error {
	client, err := kgo.NewClient(kgo.SeedBrokers(env.brokers...))
	if err != nil {
		return fmt.Errorf("connect to Kafka: %w", err)
	}
	defer client.Close()

	return events.EnsureTopics(ctx, kadm.NewClient(client)) //nolint:wrapcheck // Says what failed.
}

func runReader(ctx context.Context, env environment, _ []string) error {
	database, err := openDatabase(ctx, env, "stream_positions")
	if err != nil {
		return err
	}
	defer closeDatabase(database)

	kafka, err := openKafka(ctx, env)
	if err != nil {
		return err
	}
	defer kafka.Close()

	return pipeline.NewReader(pipeline.FeedURL, kafka, pipeline.NewPositionStore(database)).Run(ctx) //nolint:wrapcheck // Says what failed.
}

// openKafka waits for the broker and makes sure that the topics exist. Every
// process does this, so none has to start before another.
func openKafka(ctx context.Context, env environment, options ...kgo.Opt) (*kgo.Client, error) {
	client, err := kgo.NewClient(append([]kgo.Opt{
		kgo.SeedBrokers(env.brokers...),
		kgo.ClientID(env.serviceName),
		kgo.ProducerBatchCompression(kgo.ZstdCompression(), kgo.NoCompression()),
		kgo.ProducerLinger(producerLinger),
		kgo.MaxBufferedBytes(maxBufferedBytes),
	}, options...)...)
	if err != nil {
		return nil, fmt.Errorf("configure Kafka: %w", err)
	}

	if err := untilItWorks(ctx, "Kafka", func() error { return events.EnsureTopics(ctx, kadm.NewClient(client)) }); err != nil {
		client.Close()

		return nil, err
	}

	return client, nil
}

// openDatabase waits for the database and for the migration that makes table.
// The API runs the migrations, and after a deploy this can start before it.
func openDatabase(ctx context.Context, env environment, table string) (*sqlx.DB, error) {
	var database *sqlx.DB

	err := untilItWorks(ctx, "the database", func() error {
		if database == nil {
			opened, err := db.Init(ctx, "pgx", env.databaseURL)
			if err != nil {
				return err //nolint:wrapcheck // Only logged.
			}

			opened.SetMaxOpenConns(databaseConnections)
			opened.SetMaxIdleConns(databaseConnections)

			database = opened
		}

		_, err := database.ExecContext(ctx, "SELECT 1 FROM "+table+" LIMIT 1")

		return err //nolint:wrapcheck // Only logged.
	})
	if err != nil {
		if database != nil {
			closeDatabase(database)
		}

		return nil, err
	}

	return database, nil
}

func closeDatabase(database *sqlx.DB) {
	if err := database.Close(); err != nil {
		slog.Warn("database not closed", "error", err)
	}
}

func untilItWorks(ctx context.Context, name string, try func() error) error {
	for {
		err := try()
		if err == nil {
			return nil
		}

		slog.WarnContext(ctx, "waiting for "+name, "error", err)

		select {
		case <-ctx.Done():
			return fmt.Errorf("wait for %s: %w", name, ctx.Err())
		case <-time.After(startRetry):
		}
	}
}
