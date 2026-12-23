package pipeline

import (
	"context"
	"fmt"
	"io"
	"time"

	"github.com/twmb/franz-go/pkg/kgo"
	"google.golang.org/protobuf/encoding/protojson"
	"google.golang.org/protobuf/proto"

	"github.com/YashedP/TravelAmulet/internal/events"
	"github.com/YashedP/TravelAmulet/internal/events/eventsv1"
)

// deadLetterWait ends the list: after this long without a message there are no
// more.
const deadLetterWait = 5 * time.Second

// ReplayDeadLetters prints each dead letter that was not replayed yet. With
// apply it also sends the original message to its topic again, and remembers
// that. kafka must read with GroupReplay.
func ReplayDeadLetters(ctx context.Context, kafka kafkaClient, out io.Writer, apply bool) (int, error) {
	count := 0

	for {
		poll, cancel := context.WithTimeout(ctx, deadLetterWait)
		fetches := kafka.PollRecords(poll, pollRecords)

		cancel()

		records := fetches.Records()
		if len(records) == 0 {
			return count, ctx.Err() //nolint:wrapcheck // Nothing to add.
		}

		for _, record := range records {
			var letter eventsv1.DeadLetter
			if err := proto.Unmarshal(record.Value, &letter); err != nil {
				return count, fmt.Errorf("read dead letter %d: %w", record.Offset, err)
			}

			_, _ = fmt.Fprintf(out, "%d  %s  %s  %s %d/%d  %s\n    %s\n", record.Offset,
				letter.GetFailedAt().AsTime().Format(time.RFC3339), letter.GetFailedIn(),
				letter.GetTopic(), letter.GetPartition(), letter.GetOffset(), describePayload(&letter), letter.GetError())

			count++

			if !apply {
				continue
			}

			message := &kgo.Record{Topic: letter.GetTopic(), Key: letter.GetKey(), Value: letter.GetValue()}
			for name, value := range letter.GetHeaders() {
				message.Headers = append(message.Headers, kgo.RecordHeader{Key: name, Value: []byte(value)})
			}

			if err := kafka.ProduceSync(ctx, message).FirstErr(); err != nil {
				return count, fmt.Errorf("send dead letter %d again: %w", record.Offset, err)
			}

			if err := kafka.CommitRecords(ctx, record); err != nil {
				return count, fmt.Errorf("remember dead letter %d: %w", record.Offset, err)
			}
		}
	}
}

func describePayload(letter *eventsv1.DeadLetter) string {
	var message proto.Message

	switch letter.GetTopic() {
	case events.TopicWikiEdits:
		message = &eventsv1.WikiEdit{}
	case events.TopicPageChanges:
		message = &eventsv1.PageChange{}
	case events.TopicEmbeddingRequests:
		message = &eventsv1.EmbeddingRequest{}
	default:
		return "unknown topic"
	}

	if err := proto.Unmarshal(letter.GetValue(), message); err != nil {
		return "unreadable message"
	}

	return protojson.MarshalOptions{}.Format(message)
}
