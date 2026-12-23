package aiservice_test

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/propagation"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
	tracenoop "go.opentelemetry.io/otel/trace/noop"

	"github.com/YashedP/TravelAmulet/internal/aiservice"
)

//nolint:paralleltest // Replaces the process-wide OpenTelemetry provider and propagator.
func TestHelloContinuesTheCallersTrace(t *testing.T) {
	provider := sdktrace.NewTracerProvider()

	otel.SetTracerProvider(provider)
	otel.SetTextMapPropagator(propagation.TraceContext{})
	t.Cleanup(func() {
		otel.SetTracerProvider(tracenoop.NewTracerProvider())
		otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator())
	})

	headers := make(chan http.Header, 1)
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.URL.Path != "/v1/hello" {
			http.NotFound(w, r)

			return
		}

		headers <- r.Header.Clone()

		_, _ = w.Write([]byte(`{"name":"travelamulet-ai","version":"abc123"}`))
	}))
	t.Cleanup(server.Close)

	ctx, span := provider.Tracer("test").Start(context.Background(), "caller")
	defer span.End()

	info, err := aiservice.NewClient(server.URL).Hello(ctx)
	if err != nil {
		t.Fatalf("Hello() error = %v", err)
	}

	if info.Name != "travelamulet-ai" || info.Version != "abc123" {
		t.Fatalf("Hello() = %+v", info)
	}

	sent := propagation.TraceContext{}.Extract(context.Background(), propagation.HeaderCarrier(<-headers))
	if got, want := trace.SpanContextFromContext(sent).TraceID().String(), span.SpanContext().TraceID().String(); got != want {
		t.Fatalf("traceparent trace id = %q, want the caller's %q", got, want)
	}
}

func TestHelloReportsUnavailable(t *testing.T) {
	t.Parallel()

	tests := []struct {
		name    string
		handler http.HandlerFunc
	}{
		{name: "error status", handler: func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusInternalServerError) }},
		{name: "not JSON", handler: func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte("<html>")) }},
		{name: "missing fields", handler: func(w http.ResponseWriter, _ *http.Request) { _, _ = w.Write([]byte(`{}`)) }},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			t.Parallel()

			server := httptest.NewServer(test.handler)
			t.Cleanup(server.Close)

			if _, err := aiservice.NewClient(server.URL).Hello(context.Background()); !errors.Is(err, aiservice.ErrUnavailable) {
				t.Fatalf("Hello() error = %v, want ErrUnavailable", err)
			}
		})
	}

	t.Run("nothing listening", func(t *testing.T) {
		t.Parallel()

		server := httptest.NewServer(http.NotFoundHandler())
		server.Close()

		if _, err := aiservice.NewClient(server.URL).Hello(context.Background()); !errors.Is(err, aiservice.ErrUnavailable) {
			t.Fatalf("Hello() error = %v, want ErrUnavailable", err)
		}
	})
}

func TestHelloGivesUpOnASlowService(t *testing.T) {
	t.Parallel()

	server := httptest.NewServer(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		<-r.Context().Done()
	}))
	t.Cleanup(server.Close)

	// The test's own deadline is far past the client's, so only the client's
	// timeout can end the call early.
	ctx, cancel := context.WithTimeout(context.Background(), time.Minute)
	defer cancel()

	_, err := aiservice.NewClient(server.URL).Hello(ctx)
	if !errors.Is(err, aiservice.ErrUnavailable) || !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("Hello() error = %v, want ErrUnavailable from a deadline", err)
	}

	if ctx.Err() != nil {
		t.Fatal("the client waited for the caller's deadline")
	}
}
