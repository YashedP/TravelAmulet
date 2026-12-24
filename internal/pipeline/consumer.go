package pipeline

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/metric"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/protobuf/proto"
	"google.golang.org/protobuf/types/known/timestamppb"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

const (
	maxAttempts  = 3
	firstRetry   = 2 * time.Second
	longestRetry = time.Minute
	maxErrorText = 1000
	pollRecords  = 500
	// maxBufferedBytes is how much a producer holds while Kafka is away.
	maxBufferedBytes = 16 << 20
	producerLinger   = 50 * time.Millisecond
)

// errMessage marks a failure that the message itself causes, so trying for ever
// would stop everything behind it.
var errMessage = errors.New("message cannot be handled")

// kafkaClient is what a consumer needs of franz-go's client.
type kafkaClient interface {
	PollRecords(ctx context.Context, limit int) kgo.Fetches
	ProduceSync(ctx context.Context, records ...*kgo.Record) kgo.ProduceResults
	CommitRecords(ctx context.Context, records ...*kgo.Record) error
}

var _ kafkaClient = (*kgo.Client)(nil)

// ProducerOptions are the client's settings for sending. The first is franz-go's
// default too. It is written down because everything here promises that an
// acknowledged message is not lost, and with fewer acknowledgements the loss of
// one broker would break that.
//
// Two more defaults matter. The producer is idempotent, so its own retries make
// neither copies nor disorder. And it retries for ever, so a message fails only
// when Kafka refuses it for good or its context ends.
func ProducerOptions() []kgo.Opt {
	return []kgo.Opt{
		kgo.RequiredAcks(kgo.AllISRAcks()),
		kgo.ProducerBatchCompression(kgo.ZstdCompression(), kgo.NoCompression()),
		kgo.ProducerLinger(producerLinger),
		kgo.MaxBufferedBytes(maxBufferedBytes),
	}
}

// ConsumerOptions are the client's settings for a consumer of one topic. A new
// group starts at the oldest message, and only a handled one is committed.
func ConsumerOptions(group, topic string) []kgo.Opt {
	return []kgo.Opt{
		kgo.ConsumerGroup(group),
		kgo.ConsumeTopics(topic),
		kgo.ConsumeResetOffset(kgo.NewOffset().AtStart()),
		kgo.DisableAutoCommit(),
		// A copy that dies without a word keeps its partitions this long.
		kgo.SessionTimeout(20 * time.Second), //nolint:mnd // The default is 45 seconds.
		// Little memory, and little to repeat after a crash.
		kgo.FetchMaxBytes(4 << 20),          //nolint:mnd // 4 MiB.
		kgo.FetchMaxPartitionBytes(1 << 20), //nolint:mnd // 1 MiB.
		kgo.MaxConcurrentFetches(1),
	}
}

// consume hands each message to handle, in order, and commits it afterwards. A
// crash in between hands it over again, so handle must be safe to repeat.
//
// An error that is errMessage is tried three times and then set aside. Any
// other error is somebody else's outage: it is tried until it works, because
// setting every message aside would only move the work.
func consume(ctx context.Context, kafka kafkaClient, stage string, handle func(context.Context, *kgo.Record) error) error {
	failures := telemetry.Counter("travelamulet.pipeline.failures", "Failed attempts to handle a message")
	setAside := telemetry.Counter("travelamulet.pipeline.dead_letters", "Messages set aside after three attempts")

	for {
		fetches := kafka.PollRecords(ctx, pollRecords)
		if stopped(ctx) {
			return nil
		}

		fetches.EachError(func(topic string, partition int32, err error) {
			slog.WarnContext(ctx, "read from Kafka failed", "topic", topic, "partition", partition, "error", err)
		})

		records := fetches.Records()
		for _, record := range records {
			err := attempt(ctx, func(try int) error {
				err := handle(ctx, record)
				if err != nil && ctx.Err() == nil {
					failures.Add(ctx, 1, metric.WithAttributes(attribute.String("stage", stage), attribute.String("reason", failureReason(err))))
					slog.WarnContext(ctx, "message not handled", "stage", stage, "offset", record.Offset, "attempt", try, "error", err)
				}

				return err
			})
			if stopped(ctx) {
				return nil
			}

			if err != nil {
				if err := deadLetter(ctx, kafka, record, stage, err); err != nil {
					return err
				}

				setAside.Add(ctx, 1, metric.WithAttributes(attribute.String("stage", stage)))
			}
		}

		if len(records) == 0 {
			continue
		}

		if err := kafka.CommitRecords(ctx, records...); err != nil && ctx.Err() == nil {
			// The next commit covers these too. Until then a restart repeats them.
			slog.WarnContext(ctx, "place in Kafka not saved", "stage", stage, "error", err)
		}
	}
}

// stopped is true during a shutdown. What was not committed comes again.
func stopped(ctx context.Context) bool {
	return ctx.Err() != nil
}

// attempt calls try until it succeeds, ctx ends, or errMessage came back
// maxAttempts times. The last error is returned.
func attempt(ctx context.Context, try func(attempt int) error) error {
	wait := firstRetry

	for own := 0; ; {
		err := try(own + 1)
		if err == nil || ctx.Err() != nil {
			return err
		}

		if errors.Is(err, errMessage) {
			if own++; own == maxAttempts {
				return err
			}
		}

		pause := wait
		if later, ok := errors.AsType[*tryLaterError](err); ok {
			pause = max(wait, later.after)
		}

		if !sleep(ctx, pause) {
			return err
		}

		wait = min(wait*2, longestRetry) //nolint:mnd // Doubling.
	}
}

func deadLetter(ctx context.Context, kafka kafkaClient, record *kgo.Record, stage string, cause error) error {
	text := []rune(cause.Error())
	message := &eventsv1.DeadLetter{
		Topic: record.Topic, Partition: record.Partition, Offset: record.Offset,
		Key: record.Key, Value: record.Value, Headers: events.HeaderMap(record),
		Error: string(text[:min(len(text), maxErrorText)]), Attempts: maxAttempts,
		FailedIn: stage, FailedAt: timestamppb.Now(),
	}

	letter, err := events.NewRecord(events.TraceContext(ctx, record), events.TopicDeadLetters, string(record.Key), message)
	if err != nil {
		return fmt.Errorf("set message aside: %w", err)
	}

	if err := kafka.ProduceSync(ctx, letter).FirstErr(); err != nil {
		return fmt.Errorf("set message aside: %w", err)
	}

	slog.ErrorContext(ctx, "message set aside", "stage", stage, "topic", record.Topic, "offset", record.Offset, "error", cause)

	return nil
}

// decode reads a message. Bytes we cannot read stay unreadable.
func decode(record *kgo.Record, message proto.Message) error {
	if err := proto.Unmarshal(record.Value, message); err != nil {
		return fmt.Errorf("%w: %w", errMessage, err)
	}

	return nil
}

func failureReason(err error) string {
	switch {
	case errors.Is(err, errTryLater):
		return "wikivoyage"
	case errors.Is(err, errMessage):
		return "message"
	default:
		return "other"
	}
}

func markSpan(span trace.Span, err error) {
	if err != nil {
		span.SetStatus(codes.Error, err.Error())
	}
}
