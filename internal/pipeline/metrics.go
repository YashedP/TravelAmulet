package pipeline

import (
	"context"
	"log/slog"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/metric"

	"github.com/YashedP/TravelAmulet/internal/telemetry"
)

type observer func(value float64, labels ...attribute.KeyValue)

// observeGauge registers a gauge whose value is read at each export.
func observeGauge(name, description, unit string, read func(observer)) {
	_, err := telemetry.Meter().Float64ObservableGauge(name, metric.WithDescription(description), metric.WithUnit(unit),
		metric.WithFloat64Callback(func(_ context.Context, result metric.Float64Observer) error {
			read(func(value float64, labels ...attribute.KeyValue) {
				result.Observe(value, metric.WithAttributes(labels...))
			})

			return nil
		}))
	if err != nil {
		slog.Warn("metric not created", "metric", name, "error", err)
	}
}
