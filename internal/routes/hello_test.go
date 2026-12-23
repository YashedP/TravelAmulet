package routes_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/YashedP/TravelAmulet/internal/aiservice"
	"github.com/YashedP/TravelAmulet/internal/api"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/routes"
	"github.com/YashedP/TravelAmulet/internal/service"
)

// serveHello runs GET /v1/hello through the whole application, with ai
// standing in for the AI service.
func serveHello(t *testing.T, ai http.HandlerFunc) *httptest.ResponseRecorder {
	t.Helper()

	server := httptest.NewServer(ai)
	t.Cleanup(server.Close)

	application := newSecurityRouteTestApp(t)
	application.HelloService = service.NewHelloService("travelamulet-api", "api-sha", aiservice.NewClient(server.URL))

	response := httptest.NewRecorder()
	request := httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/v1/hello", nil)
	routes.SetupRoutes(application).ServeHTTP(response, request)

	return response
}

func TestHelloReturnsBothServices(t *testing.T) {
	t.Parallel()

	response := serveHello(t, func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`{"name":"travelamulet-ai","version":"ai-sha"}`))
	})

	if response.Code != http.StatusOK {
		t.Fatalf("status = %d, body = %s", response.Code, response.Body.String())
	}

	var got model.HelloResponse
	if err := json.NewDecoder(response.Body).Decode(&got); err != nil {
		t.Fatalf("decode response: %v", err)
	}

	want := model.HelloResponse{
		API: model.ServiceInfo{Name: "travelamulet-api", Version: "api-sha"},
		AI:  model.ServiceInfo{Name: "travelamulet-ai", Version: "ai-sha"},
	}
	if got != want {
		t.Fatalf("response = %+v, want %+v", got, want)
	}
}

func TestHelloHidesWhyTheAIServiceFailed(t *testing.T) {
	t.Parallel()

	response := serveHello(t, func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "internal-detail", http.StatusInternalServerError)
	})

	if response.Code != http.StatusBadGateway {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusBadGateway)
	}

	if contentType := response.Header().Get("Content-Type"); contentType != api.ProblemContentType {
		t.Fatalf("Content-Type = %q, want %q", contentType, api.ProblemContentType)
	}

	body := response.Body.String()
	if !strings.Contains(body, `"code":"ai_service_unavailable"`) || strings.Contains(body, "internal-detail") || strings.Contains(body, "127.0.0.1") {
		t.Fatalf("body = %s", body)
	}
}
