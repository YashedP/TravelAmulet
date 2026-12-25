package app_test

import (
	"bytes"
	"fmt"
	"log/slog"
	"strings"
	"testing"

	"go.opentelemetry.io/otel"
	metricnoop "go.opentelemetry.io/otel/metric/noop"
	"go.opentelemetry.io/otel/propagation"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/metric/metricdata"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	tracenoop "go.opentelemetry.io/otel/trace/noop"

	"github.com/YashedP/TravelAmulet/internal/config"
)

// Hypotheses: a question, an id, or an address reaches a label or a log line,
// or the trace ends at the AI service.
//
//nolint:paralleltest,gocognit,forcetypeassert // Replaces the process-wide OpenTelemetry providers and slog default.
func TestAnswerTelemetry(t *testing.T) {
	spans := tracetest.NewInMemoryExporter()
	reader := sdkmetric.NewManualReader()
	previousLogger := slog.Default()

	var logs bytes.Buffer

	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSyncer(spans)))
	otel.SetMeterProvider(sdkmetric.NewMeterProvider(sdkmetric.WithReader(reader)))
	otel.SetTextMapPropagator(propagation.TraceContext{})
	slog.SetDefault(slog.New(slog.NewJSONHandler(&logs, nil)))

	t.Cleanup(func() {
		otel.SetTracerProvider(tracenoop.NewTracerProvider())
		otel.SetMeterProvider(metricnoop.NewMeterProvider())
		otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator())
		slog.SetDefault(previousLogger)
	})

	const secret = "zebra crossing"

	ai := newFakeAI(t)
	api, dsn := startSeeded(t, ai, nil)
	v := newVisitor(t, api, "203.0.113.40")
	id := v.ask(api, secret)[0].data["id"].(string)
	v.ask(api, secret)
	ai.script("broken "+secret, events(sse("start", startWritten), sse("lead", `{"text":"`+secret)))
	v.ask(api, "broken "+secret)

	ai.script("slow "+secret, events(sse("start", startNoModel), sse("error", `{"code":"timeout"}`)))
	v.ask(api, "slow "+secret)

	ai.script("chosen "+secret, events(sse("start", startWritten), sse("candidates", oneLine(threePlaces)), sse("places", oneLine(threePlaces)), sse("lead", lead0), sse("done", doneAnswered)))
	v.ask(api, "chosen "+secret)

	var trace string

	for _, span := range spans.GetSpans() {
		if strings.Contains(fmt.Sprint(span.Attributes), secret) || strings.Contains(span.Name, secret) {
			t.Errorf("span %s holds the question", span.Name)
		}

		if span.Name == "answer question" && trace == "" {
			trace = span.SpanContext.TraceID().String()
		}
	}

	if trace == "" || !strings.Contains(ai.traces[0], trace) {
		t.Errorf("traceparent = %q, want trace %q", ai.traces[0], trace)
	}

	if strings.Contains(logs.String(), secret) {
		t.Errorf("logs hold the question: %s", logs.String())
	}

	var metrics metricdata.ResourceMetrics
	if err := reader.Collect(t.Context(), &metrics); err != nil {
		t.Fatalf("collect metrics: %v", err)
	}

	cache, failures := map[string]int64{}, map[string]int64{}

	for _, scope := range metrics.ScopeMetrics {
		for _, metric := range scope.Metrics {
			if !strings.HasPrefix(metric.Name, "travelamulet.") {
				continue
			}

			if text := fmt.Sprintf("%+v", metric.Data); strings.Contains(text, secret) || strings.Contains(text, id) || strings.Contains(text, "203.0.113") {
				t.Errorf("%s holds a question, an id, or an address", metric.Name)
			}

			// The reliability target counts outcome="failed".
			if sum, ok := metric.Data.(metricdata.Sum[int64]); ok && metric.Name == "travelamulet.answers" {
				for _, point := range sum.DataPoints {
					outcome, _ := point.Attributes.Value("outcome")
					failure, _ := point.Attributes.Value("failure")
					failures[outcome.AsString()+" "+failure.AsString()] += point.Value
				}
			}

			if sum, ok := metric.Data.(metricdata.Sum[int64]); ok && metric.Name == "travelamulet.answer.cache" {
				for _, point := range sum.DataPoints {
					result, _ := point.Attributes.Value("result")
					cache[result.AsString()] = point.Value
				}
			}
		}
	}

	if cache["hit"] != 1 || cache["miss"] != 4 {
		t.Errorf("cache metric = %v", cache)
	}

	if failures["failed timeout"] != 1 || failures["failed search_unavailable"] != 1 || failures["answered none"] != 3 {
		t.Errorf("answers metric = %v", failures)
	}

	checkFirstPlaces(t, metrics)

	debugging := startAPI(t, dsn, ai.URL, func(cfg *config.Config) { cfg.AskTraceQuestions = true })

	spans.Reset()
	newVisitor(t, debugging, "203.0.113.41").ask(debugging, secret)

	if !strings.Contains(fmt.Sprint(spans.GetSpans()), secret) {
		t.Error("the debug setting put no question on a span")
	}
}

// checkFirstPlaces expects that the answer with candidates and then places has
// one first time, and not two.
func checkFirstPlaces(t *testing.T, metrics metricdata.ResourceMetrics) {
	t.Helper()

	timed := map[string]uint64{}

	for _, scope := range metrics.ScopeMetrics {
		for _, metric := range scope.Metrics {
			if times, ok := metric.Data.(metricdata.Histogram[float64]); ok && len(times.DataPoints) == 1 {
				timed[metric.Name] = times.DataPoints[0].Count
			}
		}
	}

	places, first := timed["travelamulet.answer.time_to_places"], timed["travelamulet.answer.time_to_first_places"]
	if timed["travelamulet.answer.time_to_candidates"] != 1 || places == 0 || first != places {
		t.Errorf("times = %v, want one with candidates, and as many first places as places", timed)
	}
}
