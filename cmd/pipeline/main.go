// Command pipeline is the Go half of the live updates: one binary, and one
// subcommand for each process. docs/live-updates.md describes them.
package main

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"os/signal"
	"slices"
	"strings"
	"syscall"

	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kgo"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/logger"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

var errUsage = errors.New("usage: pipeline COMMAND")

// command is one subcommand. args is what follows its name.
type command struct {
	name string
	help string
	run  func(ctx context.Context, env environment, args []string) error
}

func commands() []command {
	return []command{
		{"topics", "create the Kafka topics and correct their settings", runTopics},
	}
}

// environment is what every subcommand reads from environment variables.
type environment struct {
	production   bool
	brokers      []string
	databaseURL  string
	serviceName  string
	otlpEndpoint string
}

func readEnvironment(name string) environment {
	service := os.Getenv("OTEL_SERVICE_NAME")
	if service == "" {
		service = "travelamulet-pipeline-" + name
	}

	return environment{
		production:   os.Getenv("APP_ENV") == "production",
		brokers:      strings.Split(os.Getenv("KAFKA_BROKERS"), ","),
		databaseURL:  os.Getenv("DB_CONNECTION"),
		serviceName:  service,
		otlpEndpoint: os.Getenv("OTEL_EXPORTER_OTLP_ENDPOINT"),
	}
}

func main() {
	if err := runMain(); err != nil {
		slog.Error("pipeline stopped", "error", err)
		os.Exit(1)
	}
}

func runMain() error {
	all := commands()

	index := -1
	if len(os.Args) > 1 {
		index = slices.IndexFunc(all, func(c command) bool { return c.name == os.Args[1] })
	}

	if index < 0 {
		for _, c := range all {
			_, _ = fmt.Fprintf(os.Stderr, "  %-14s %s\n", c.name, c.help)
		}

		return errUsage
	}

	chosen := all[index]
	env := readEnvironment(chosen.name)

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	logger.Init(!env.production, "", env.serviceName, os.Getenv("APP_ENV"))

	defer telemetry.Setup(ctx, telemetry.Config{
		ServiceName: env.serviceName,
		Environment: os.Getenv("APP_ENV"),
		Endpoint:    env.otlpEndpoint,
	})()

	if err := chosen.run(ctx, env, os.Args[2:]); err != nil {
		return fmt.Errorf("%s: %w", chosen.name, err)
	}

	return nil
}

func runTopics(ctx context.Context, env environment, _ []string) error {
	client, err := kgo.NewClient(kgo.SeedBrokers(env.brokers...))
	if err != nil {
		return fmt.Errorf("connect to Kafka: %w", err)
	}
	defer client.Close()

	return events.EnsureTopics(ctx, kadm.NewClient(client)) //nolint:wrapcheck // Says what failed.
}
