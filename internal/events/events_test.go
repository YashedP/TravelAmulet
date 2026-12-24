package events_test

import (
	"context"
	"os"
	"strconv"
	"testing"

	"github.com/google/uuid"
	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	"go.opentelemetry.io/otel/trace"
	"google.golang.org/protobuf/proto"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

func testKafka(t *testing.T) *kgo.Client {
	t.Helper()

	brokers := os.Getenv("TRAVELAMULET_KAFKA_TEST_BROKERS")
	if brokers == "" {
		t.Skip("TRAVELAMULET_KAFKA_TEST_BROKERS is not set")
	}

	client, err := kgo.NewClient(kgo.SeedBrokers(brokers), kgo.ClientID(uuid.NewString()))
	if err != nil {
		t.Fatalf("NewClient() error = %v", err)
	}

	t.Cleanup(client.Close)

	return client
}

func TestEnsureTopicsMakesAndRepairsThem(t *testing.T) {
	t.Parallel()

	admin := kadm.NewClient(testKafka(t))
	ctx := t.Context()

	if err := events.EnsureTopics(ctx, admin); err != nil {
		t.Fatalf("EnsureTopics() error = %v", err)
	}

	wrong := "1000"
	if _, err := admin.AlterTopicConfigs(ctx, []kadm.AlterConfig{{Name: "retention.bytes", Value: &wrong}}, events.TopicDeadLetters); err != nil {
		t.Fatalf("AlterTopicConfigs() error = %v", err)
	}

	if err := events.EnsureTopics(ctx, admin); err != nil {
		t.Fatalf("second EnsureTopics() error = %v", err)
	}

	configs, err := admin.DescribeTopicConfigs(ctx, events.TopicDeadLetters)
	if err != nil {
		t.Fatalf("DescribeTopicConfigs() error = %v", err)
	}

	got := map[string]string{}
	for _, config := range configs[0].Configs {
		got[config.Key] = config.MaybeValue()
	}

	for key, want := range map[string]string{"retention.bytes": "67108864", "cleanup.policy": "delete", "flush.messages": "1"} {
		if got[key] != want {
			t.Errorf("%s = %q, want %q", key, got[key], want)
		}
	}

	topics, err := admin.ListTopics(ctx)
	if err != nil {
		t.Fatalf("ListTopics() error = %v", err)
	}

	copies := defaultReplicas(t, admin)

	for _, topic := range events.Topics() {
		if have := len(topics[topic.Name].Partitions); have != int(topic.Partitions) {
			t.Errorf("%s has %d partitions, want %d", topic.Name, have, topic.Partitions)
		}

		if have := topics[topic.Name].Partitions.NumReplicas(); have != copies {
			t.Errorf("%s has %d copies, want the broker's default of %d", topic.Name, have, copies)
		}
	}
}

func defaultReplicas(t *testing.T, admin *kadm.Client) int {
	t.Helper()

	configs, err := admin.DescribeBrokerConfigs(t.Context(), 1)
	if err != nil {
		t.Fatalf("DescribeBrokerConfigs() error = %v", err)
	}

	for _, config := range configs[0].Configs {
		if config.Key == "default.replication.factor" {
			copies, err := strconv.Atoi(config.MaybeValue())
			if err != nil {
				t.Fatalf("default.replication.factor: %v", err)
			}

			return copies
		}
	}

	t.Fatal("the broker has no default.replication.factor")

	return 0
}

// The volume is 8 GiB and nothing else enforces that.
func TestTopicsFitTheVolume(t *testing.T) {
	t.Parallel()

	var total int64
	for _, topic := range events.Topics() {
		total += topic.MaxBytes()
	}

	if limit := int64(5 << 30); total > limit {
		t.Errorf("topics can take %d bytes, want at most %d", total, limit)
	}
}

//nolint:paralleltest // Sets the process's propagator.
func TestRecordsCarryTheTrace(t *testing.T) {
	otel.SetTextMapPropagator(propagation.TraceContext{})

	span := trace.NewSpanContext(trace.SpanContextConfig{
		TraceID: trace.TraceID{1}, SpanID: trace.SpanID{2}, TraceFlags: trace.FlagsSampled,
	})
	sent := &eventsv1.EmbeddingRequest{PageId: 7, Reason: eventsv1.EmbeddingRequest_REASON_BACKFILL}

	record, err := events.NewRecord(trace.ContextWithSpanContext(t.Context(), span), events.TopicEmbeddingRequests, "7", sent)
	if err != nil {
		t.Fatalf("NewRecord() error = %v", err)
	}

	if got := events.HeaderMap(record)[events.SchemaHeader]; got != "travelamulet.events.v1.EmbeddingRequest" {
		t.Errorf("schema header = %q", got)
	}

	if got := trace.SpanContextFromContext(events.TraceContext(context.Background(), record)).TraceID(); got != span.TraceID() {
		t.Errorf("trace id = %s, want %s", got, span.TraceID())
	}

	var received eventsv1.EmbeddingRequest
	if err := proto.Unmarshal(record.Value, &received); err != nil || !proto.Equal(sent, &received) {
		t.Errorf("received = %v, error = %v", &received, err)
	}
}
