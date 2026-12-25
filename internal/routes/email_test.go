package routes_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/YashedP/TravelAmulet/internal/routes"
)

// The app has no identity service, so a request that got past the check for a
// mail key would panic.
func TestSetupRoutesRefusesCodesWithoutAMailKey(t *testing.T) {
	t.Parallel()

	app := newSecurityRouteTestApp(t)
	app.Cfg.AppEnv = "production"
	handler := routes.SetupRoutes(app)

	session := httptest.NewRecorder()
	handler.ServeHTTP(session, httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/v1/session", nil))

	var body struct {
		CSRFToken    string `json:"csrf_token"`
		PublicConfig struct {
			EmailEnabled *bool `json:"email_enabled"`
		} `json:"public_config"`
	}
	if err := json.Unmarshal(session.Body.Bytes(), &body); err != nil {
		t.Fatalf("decode session: %v", err)
	}

	if enabled := body.PublicConfig.EmailEnabled; enabled == nil || *enabled {
		t.Fatalf("session = %s, want email_enabled false", session.Body.String())
	}

	if !strings.Contains(session.Body.String(), `"support_email":"support@example.com"`) {
		t.Fatalf("session = %s, want the configured support address", session.Body.String())
	}

	for _, path := range []string{"/v1/auth/email-challenges", "/v1/auth/password-reset/email-challenges"} {
		request := httptest.NewRequestWithContext(context.Background(), http.MethodPost, path, strings.NewReader(`{"email":"reader@example.com"}`))
		request.Header.Set("Content-Type", "application/json")
		request.Header.Set("X-Csrf-Token", body.CSRFToken)

		for _, cookie := range session.Result().Cookies() {
			request.AddCookie(cookie)
		}

		response := httptest.NewRecorder()
		handler.ServeHTTP(response, request)

		if response.Code != http.StatusServiceUnavailable || !strings.Contains(response.Body.String(), `"code":"email_not_configured"`) {
			t.Fatalf("%s: status = %d, body = %s, want 503 email_not_configured", path, response.Code, response.Body.String())
		}
	}
}

// A made-up address would send visitors nowhere, so without one the field is missing.
func TestSessionLeavesOutAMissingSupportAddress(t *testing.T) {
	t.Parallel()

	app := newSecurityRouteTestApp(t)
	app.Cfg.SupportEmail = ""

	session := httptest.NewRecorder()
	routes.SetupRoutes(app).ServeHTTP(session, httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/v1/session", nil))

	if body := session.Body.String(); !strings.Contains(body, `"public_config"`) || strings.Contains(body, "support_email") {
		t.Fatalf("session = %s, want public_config without support_email", body)
	}
}
