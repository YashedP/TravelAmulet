package events

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"slices"
	"strconv"

	"github.com/twmb/franz-go/pkg/kadm"
	"github.com/twmb/franz-go/pkg/kerr"
)

// ErrTopicMismatch is a difference that changing a setting cannot repair.
var ErrTopicMismatch = errors.New("topic does not match")

// segmentsPerRetention bounds how much longer than its retention a quiet topic
// keeps a message.
const segmentsPerRetention = 7

// brokerReplicas leaves the number of copies to the broker's
// default.replication.factor. A number here would keep one copy of every topic
// on a cluster of three brokers.
const brokerReplicas = -1

func (t Topic) config() map[string]string {
	config := map[string]string{
		// Not "compact": a compacted topic would keep each page's newest request
		// for ever, and the database already holds each page's newest state.
		"cleanup.policy":  "delete",
		"retention.ms":    strconv.FormatInt(t.Retention.Milliseconds(), 10),
		"retention.bytes": strconv.FormatInt(t.PartitionBytes, 10),
		"segment.bytes":   strconv.FormatInt(t.SegmentBytes, 10),
		// A quiet topic closes a segment only after this time, and only a closed
		// one can be deleted.
		"segment.ms": strconv.FormatInt((t.Retention / segmentsPerRetention).Milliseconds(), 10),
	}

	if t.FlushEachMessage {
		config["flush.messages"] = "1"
	}

	return config
}

// EnsureTopics makes the broker match Topics. It adds what is missing and never
// deletes anything, so it is safe to run at every start.
func EnsureTopics(ctx context.Context, admin *kadm.Client) error {
	existing, err := admin.ListTopics(ctx)
	if err != nil {
		return fmt.Errorf("list topics: %w", err)
	}

	for _, topic := range Topics() {
		detail, found := existing[topic.Name]
		if !found || errors.Is(detail.Err, kerr.UnknownTopicOrPartition) {
			if err := createTopic(ctx, admin, topic); err != nil {
				return err
			}

			continue
		}

		if have := len(detail.Partitions); have != int(topic.Partitions) {
			return fmt.Errorf("%w: %s has %d partitions, want %d", ErrTopicMismatch, topic.Name, have, topic.Partitions)
		}

		if err := configureTopic(ctx, admin, topic); err != nil {
			return err
		}
	}

	return nil
}

func createTopic(ctx context.Context, admin *kadm.Client, topic Topic) error {
	config := map[string]*string{}
	for key, value := range topic.config() {
		config[key] = &value
	}

	_, err := admin.CreateTopic(ctx, topic.Partitions, brokerReplicas, config, topic.Name)
	// Another copy of this program can be faster.
	if err != nil && !errors.Is(err, kerr.TopicAlreadyExists) {
		return fmt.Errorf("create topic %s: %w", topic.Name, err)
	}

	slog.InfoContext(ctx, "topic created", "topic", topic.Name, "partitions", topic.Partitions)

	return nil
}

func configureTopic(ctx context.Context, admin *kadm.Client, topic Topic) error {
	config := topic.config()

	changes := make([]kadm.AlterConfig, 0, len(config))
	for _, key := range slices.Sorted(maps.Keys(config)) {
		value := config[key]
		changes = append(changes, kadm.AlterConfig{Op: kadm.SetConfig, Name: key, Value: &value})
	}

	responses, err := admin.AlterTopicConfigs(ctx, changes, topic.Name)
	if err != nil {
		return fmt.Errorf("configure topic %s: %w", topic.Name, err)
	}

	for _, response := range responses {
		if response.Err != nil {
			return fmt.Errorf("configure topic %s: %w", topic.Name, response.Err)
		}
	}

	return nil
}
