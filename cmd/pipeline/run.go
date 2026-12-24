package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"log/slog"
	"os"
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
	databaseConnections = 2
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

// runFilter runs two consumers: one chooses from the whole feed, and one asks
// Wikivoyage. The topic between them keeps the slow one from holding up the
// fast one.
func runFilter(ctx context.Context, env environment, _ []string) error {
	database, err := openDatabase(ctx, env, "article_sources")
	if err != nil {
		return err
	}
	defer closeDatabase(database)

	edits, err := openKafka(ctx, env, pipeline.ConsumerOptions(events.GroupFilter, events.TopicWikiEdits)...)
	if err != nil {
		return err
	}
	defer edits.Close()

	changes, err := openKafka(ctx, env, pipeline.ConsumerOptions(events.GroupFetch, events.TopicPageChanges)...)
	if err != nil {
		return err
	}
	defer changes.Close()

	filter := pipeline.NewFilter(edits)
	fetcher := pipeline.NewFetcher(changes, pipeline.NewWikivoyage(pipeline.WikivoyageAPI), pipeline.NewArticleStore(database))

	return together(ctx, filter.Run, fetcher.Run)
}

func runRelay(ctx context.Context, env environment, _ []string) error {
	database, err := openDatabase(ctx, env, "outbox")
	if err != nil {
		return err
	}
	defer closeDatabase(database)

	kafka, err := openKafka(ctx, env)
	if err != nil {
		return err
	}
	defer kafka.Close()

	return together(ctx, pipeline.NewRelay(database, kafka).Run, pipeline.NewMonitor(database, kadm.NewClient(kafka)).Run)
}

func runLag(ctx context.Context, env environment, _ []string) error {
	database, err := openDatabase(ctx, env, "outbox")
	if err != nil {
		return err
	}
	defer closeDatabase(database)

	kafka, err := openKafka(ctx, env)
	if err != nil {
		return err
	}
	defer kafka.Close()

	backlog, err := pipeline.NewMonitor(database, kadm.NewClient(kafka)).Measure(ctx)
	if err != nil {
		return err //nolint:wrapcheck // Says what failed.
	}

	for _, lag := range backlog.Lags {
		_, _ = fmt.Fprintf(os.Stdout, "%8d  %s waits for %s\n", lag.Count, lag.Topic, lag.Group)
	}

	_, _ = fmt.Fprintf(os.Stdout, "%8d  outbox, oldest %s\n", backlog.Outbox, backlog.OutboxAge.Round(time.Second))

	return nil
}

func runDeadLetters(ctx context.Context, env environment, args []string) error {
	flags := flag.NewFlagSet("dead-letters", flag.ContinueOnError)
	replay := flags.Bool("replay", false, "send each message to its topic again")

	if err := flags.Parse(args); err != nil {
		return fmt.Errorf("read options: %w", err)
	}

	kafka, err := openKafka(ctx, env, pipeline.ConsumerOptions(events.GroupReplay, events.TopicDeadLetters)...)
	if err != nil {
		return err
	}
	defer kafka.Close()

	count, err := pipeline.ReplayDeadLetters(ctx, kafka, os.Stdout, *replay)
	if err != nil {
		return err //nolint:wrapcheck // Says what failed.
	}

	action := "listed. Add --replay to send them again"
	if *replay {
		action = "sent again"
	}

	_, _ = fmt.Fprintf(os.Stdout, "%d dead letters %s.\n", count, action)

	return nil
}

func runReembed(ctx context.Context, env environment, args []string) error {
	var options pipeline.ReembedOptions

	flags := flag.NewFlagSet("reembed", flag.ContinueOnError)
	flags.IntVar(&options.Pages, "pages", 0, "how many pages; 0 means all")
	flags.BoolVar(&options.Shortest, "shortest", false, "take the pages with the least text first")
	flags.BoolVar(&options.Recompute, "recompute", false, "compute every vector again, and not only missing ones")
	apply := flags.Bool("apply", false, "send the requests")

	if err := flags.Parse(args); err != nil {
		return fmt.Errorf("read options: %w", err)
	}

	database, err := openDatabase(ctx, env, "places")
	if err != nil {
		return err
	}
	defer closeDatabase(database)

	plan, err := pipeline.PlanReembed(ctx, database, options)
	if err != nil {
		return err //nolint:wrapcheck // Says what failed.
	}

	_, _ = fmt.Fprintf(os.Stdout, "%d pages with %d passages\n", len(plan.PageIDs), plan.Passages)

	if !*apply {
		_, _ = fmt.Fprintln(os.Stdout, "Nothing was sent. Add --apply to send one request for each page.")

		return nil
	}

	kafka, err := openKafka(ctx, env)
	if err != nil {
		return err
	}
	defer kafka.Close()

	if err := pipeline.Reembed(ctx, kafka, plan, options.Recompute); err != nil {
		return err //nolint:wrapcheck // Says what failed.
	}

	_, _ = fmt.Fprintf(os.Stdout, "%d requests sent\n", len(plan.PageIDs))

	return nil
}

func runProbe(ctx context.Context, _ environment, _ []string) error {
	slog.InfoContext(ctx, "probe started")
	<-ctx.Done()

	return nil
}

// runCatchUp closes a gap in the live updates.
func runCatchUp(ctx context.Context, env environment, args []string) error {
	flags := flag.NewFlagSet("catch-up", flag.ContinueOnError)
	from := flags.String("from", "", "start of the period, such as 2026-12-01T00:00:00Z")
	to := flags.String("to", "", "end of the period; now when it is left out")
	list := flags.Bool("list", false, "print each page")
	apply := flags.Bool("apply", false, "fetch the pages")

	if err := flags.Parse(args); err != nil {
		return fmt.Errorf("read options: %w", err)
	}

	start, err := time.Parse(time.RFC3339, *from)
	if err != nil {
		return fmt.Errorf("read --from: %w", err)
	}

	end := time.Now()
	if *to != "" {
		if end, err = time.Parse(time.RFC3339, *to); err != nil {
			return fmt.Errorf("read --to: %w", err)
		}
	}

	database, err := openDatabase(ctx, env, "article_sources")
	if err != nil {
		return err
	}
	defer closeDatabase(database)

	plan, err := pipeline.PlanCatchUp(ctx, pipeline.NewWikivoyage(pipeline.WikivoyageAPI), database, start, end)
	if err != nil {
		return err //nolint:wrapcheck // Says what failed.
	}

	printCatchUp(&plan, *list)

	if !*apply {
		_, _ = fmt.Fprintln(os.Stdout, "Nothing was sent. Add --apply to fetch them, about one a second.")

		return nil
	}

	kafka, err := openKafka(ctx, env)
	if err != nil {
		return err
	}
	defer kafka.Close()

	monitor := pipeline.NewMonitor(database, kadm.NewClient(kafka))
	started := time.Now()
	progress := func(sent int) {
		_, _ = fmt.Fprintf(os.Stdout, "%d sent after %s\n", sent, time.Since(started).Round(time.Second))
	}

	return pipeline.CatchUp(ctx, kafka, &plan, monitor.FetchSettles, progress) //nolint:wrapcheck // Says what failed.
}

func printCatchUp(plan *pipeline.CatchUpPlan, list bool) {
	unknown := 0

	for _, page := range plan.Pages {
		if !page.Known {
			unknown++
		}

		if list {
			_, _ = fmt.Fprintf(os.Stdout, "page %d, revision %d, known %t: %s\n", page.ID, page.Revision, page.Known, page.Title)
		}
	}

	if list {
		for _, change := range plan.Events {
			_, _ = fmt.Fprintf(os.Stdout, "%s: %s %s\n", change.GetKind(), change.GetTitle(), change.GetNewTitle())
		}
	}

	_, _ = fmt.Fprintf(os.Stdout, "%d edits of %d pages. %d pages are here already, and %d are not, %d of these are new to us.\n",
		plan.Edits, plan.Current+len(plan.Pages), plan.Current, len(plan.Pages), unknown)
	_, _ = fmt.Fprintf(os.Stdout, "%d moves, deletions, and restores.\n", len(plan.Events))
}

// together runs both until one fails or ctx ends, and then stops the other.
func together(ctx context.Context, first, second func(context.Context) error) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()

	results := make(chan error, 2) //nolint:mnd // One for each.

	for _, run := range []func(context.Context) error{first, second} {
		go func() {
			defer cancel()

			results <- run(ctx)
		}()
	}

	return errors.Join(<-results, <-results)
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
