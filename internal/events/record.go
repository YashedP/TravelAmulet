package events

import (
	"context"
	"fmt"

	"github.com/twmb/franz-go/pkg/kgo"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	"google.golang.org/protobuf/proto"
)

// SchemaHeader names the message's type, so a person or a tool can decode it
// without knowing the topic.
const SchemaHeader = "schema"

// NewRecord makes a Kafka record of a message. The current span travels in the
// headers, in the same W3C form as in HTTP.
func NewRecord(ctx context.Context, topic, key string, message proto.Message) (*kgo.Record, error) {
	value, err := proto.Marshal(message)
	if err != nil {
		return nil, fmt.Errorf("encode message for %s: %w", topic, err)
	}

	record := &kgo.Record{Topic: topic, Key: []byte(key), Value: value}
	for name, value := range Headers(ctx, message) {
		record.Headers = append(record.Headers, kgo.RecordHeader{Key: name, Value: []byte(value)})
	}

	return record, nil
}

// Headers returns what NewRecord puts beside a message. The outbox stores them.
func Headers(ctx context.Context, message proto.Message) map[string]string {
	headers := propagation.MapCarrier{SchemaHeader: string(message.ProtoReflect().Descriptor().FullName())}
	otel.GetTextMapPropagator().Inject(ctx, headers)

	return headers
}

// HeaderMap returns a record's headers.
func HeaderMap(record *kgo.Record) map[string]string {
	headers := make(map[string]string, len(record.Headers))
	for _, header := range record.Headers {
		headers[header.Key] = string(header.Value)
	}

	return headers
}

// TraceContext returns ctx as a continuation of the trace in the record's headers.
func TraceContext(ctx context.Context, record *kgo.Record) context.Context {
	return otel.GetTextMapPropagator().Extract(ctx, propagation.MapCarrier(HeaderMap(record)))
}
