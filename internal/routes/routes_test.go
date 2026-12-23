package routes_test

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/jmoiron/sqlx"

	"github.com/YashedP/TravelAmulet/internal/api"
	"github.com/YashedP/TravelAmulet/internal/app"
	"github.com/YashedP/TravelAmulet/internal/authtoken"
	"github.com/YashedP/TravelAmulet/internal/clientip"
	"github.com/YashedP/TravelAmulet/internal/config"
	"github.com/YashedP/TravelAmulet/internal/ctxkeys"
	"github.com/YashedP/TravelAmulet/internal/db"
	"github.com/YashedP/TravelAmulet/internal/httpcookie"
	"github.com/YashedP/TravelAmulet/internal/identity"
	"github.com/YashedP/TravelAmulet/internal/identity/store"
	"github.com/YashedP/TravelAmulet/internal/middleware"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/ratelimit"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/routes"
	"github.com/YashedP/TravelAmulet/internal/service"
	"github.com/YashedP/TravelAmulet/internal/service/email"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

const routePrivateCacheControl = "private, no-store"

func TestSetupRoutesRejectsBearerBeforeCSRFOnSessionOnlyMutation(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	request := httptest.NewRequestWithContext(context.Background(), http.MethodPost, "/v1/account/password", nil)
	request.Header.Set("Authorization", "Bearer "+validRouteRawAPIKeyForTest())

	response := httptest.NewRecorder()

	handler.ServeHTTP(response, request)

	if response.Code != http.StatusForbidden {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusForbidden)
	}

	if got := response.Header().Get("WWW-Authenticate"); got != "" {
		t.Fatalf("WWW-Authenticate = %q, want none for api_key_not_allowed", got)
	}

	if body := response.Body.String(); !strings.Contains(body, `"code":"api_key_not_allowed"`) {
		t.Fatalf("body = %s, want api_key_not_allowed problem", body)
	}
}

func TestSetupRoutesRejectsBearerOnRecentAuthRoutes(t *testing.T) {
	t.Parallel()

	tests := []struct {
		name   string
		method string
		path   string
	}{
		{name: "password", method: http.MethodPost, path: "/v1/auth/recent/password"},
		{name: "email challenge", method: http.MethodPost, path: "/v1/auth/recent/email-challenges"},
		{name: "oauth", method: http.MethodPost, path: "/v1/auth/recent/oauth/google"},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			t.Parallel()

			handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
			request := httptest.NewRequestWithContext(context.Background(), test.method, test.path, nil)
			request.Header.Set("Authorization", "Bearer "+validRouteRawAPIKeyForTest())

			response := httptest.NewRecorder()
			handler.ServeHTTP(response, request)

			if response.Code != http.StatusForbidden {
				t.Fatalf("status = %d, want %d", response.Code, http.StatusForbidden)
			}

			if body := response.Body.String(); !strings.Contains(body, `"code":"api_key_not_allowed"`) {
				t.Fatalf("body = %s, want api_key_not_allowed problem", body)
			}
		})
	}
}

func TestSetupRoutesRejectsBearerOnBrowserOnlyRoutes(t *testing.T) {
	t.Parallel()

	tests := []struct {
		name   string
		method string
		path   string
	}{
		{name: "list sessions", method: http.MethodGet, path: "/v1/account/sessions"},
		{name: "delete session", method: http.MethodDelete, path: "/v1/account/sessions/550e8400-e29b-41d4-a716-446655440000"},
		{name: "change password", method: http.MethodPost, path: "/v1/account/password"},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			t.Parallel()

			handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
			request := httptest.NewRequestWithContext(context.Background(), test.method, test.path, nil)
			request.Header.Set("Authorization", "Bearer "+validRouteRawAPIKeyForTest())

			response := httptest.NewRecorder()
			handler.ServeHTTP(response, request)

			if response.Code != http.StatusForbidden {
				t.Fatalf("status = %d, want %d", response.Code, http.StatusForbidden)
			}

			if body := response.Body.String(); !strings.Contains(body, `"code":"api_key_not_allowed"`) {
				t.Fatalf("body = %s, want api_key_not_allowed problem", body)
			}
		})
	}
}

func TestSetupRoutesRejectsBearerOnKnownPublicRoute(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	request := httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/docs/api/", nil)
	request.Header.Set("Authorization", "Bearer "+validRouteRawAPIKeyForTest())

	response := httptest.NewRecorder()

	handler.ServeHTTP(response, request)

	if response.Code != http.StatusForbidden {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusForbidden)
	}

	if body := response.Body.String(); !strings.Contains(body, `"code":"api_key_not_allowed"`) {
		t.Fatalf("body = %s, want api_key_not_allowed problem", body)
	}
}

func TestSetupRoutesServesPublicHealthCheck(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	request := httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/health", nil)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, request)

	if response.Code != http.StatusOK {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusOK)
	}

	if body := response.Body.String(); body != "ok\n" {
		t.Fatalf("body = %q, want %q", body, "ok\n")
	}

	if got := response.Header().Get("Cache-Control"); got != "" {
		t.Fatalf("Cache-Control = %q, want public health response unchanged", got)
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesRemovedEmailAuthHandoffRoutesReturnNotFound(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)
	tests := []struct {
		method string
		path   string
	}{
		{method: http.MethodGet, path: "/auth/magic-link/token"},
		{method: http.MethodGet, path: "/auth/recent/magic-link/token"},
		{method: http.MethodGet, path: "/v1/auth/login-attempts/00000000-0000-4000-8000-000000000001"},
		{method: http.MethodPost, path: "/v1/auth/login-attempts/00000000-0000-4000-8000-000000000001/complete"},
	}

	for _, test := range tests {
		response := httptest.NewRecorder()
		request := fixture.authenticatedJSONRequest(test.method, test.path, `{}`)
		fixture.handler.ServeHTTP(response, request)

		if response.Code != http.StatusNotFound {
			t.Fatalf("removed route %s %s status = %d, want 404; body = %s", test.method, test.path, response.Code, response.Body.String())
		}
	}
}

func TestSetupRoutesRemovedEmailChangeCallbackReturnsNotFound(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	request := httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/auth/verify-email-change/not-a-token", nil)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, request)

	if response.Code != http.StatusNotFound {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusNotFound)
	}
}

func TestSetupRoutesUnknownBearerRouteReturnsNotFound(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	request := httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/v1/does-not-exist", nil)
	request.Header.Set("Authorization", "Bearer "+validRouteRawAPIKeyForTest())

	response := httptest.NewRecorder()

	handler.ServeHTTP(response, request)

	if response.Code != http.StatusNotFound {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusNotFound)
	}
}

func TestSetupRoutesRemovedAPIPrefixReturnsNotFound(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	request := httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/api/v1/session", nil)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, request)

	if response.Code != http.StatusNotFound {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusNotFound)
	}
}

func TestSetupRoutesBrowserMutationWithoutCSRFReturnsForbidden(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	request := httptest.NewRequestWithContext(context.Background(), http.MethodPost, "/v1/account/password", nil)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, request)

	if response.Code != http.StatusForbidden {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusForbidden)
	}

	if got := response.Header().Get("Content-Type"); got != "application/problem+json" {
		t.Fatalf("Content-Type = %q, want problem json", got)
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesListsAccountSessionsForBrowserSession(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)
	response := httptest.NewRecorder()

	fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(http.MethodGet, "/v1/account/sessions", ""))

	if response.Code != http.StatusOK {
		t.Fatalf("status = %d, want %d; body = %s", response.Code, http.StatusOK, response.Body.String())
	}

	if body := response.Body.String(); !strings.Contains(body, `"id":"`+fixture.sessionStart.Session.ID+`"`) ||
		!strings.Contains(body, `"current":true`) ||
		strings.Contains(body, "token_hash") ||
		strings.Contains(body, "recent_auth_verified_at") {
		t.Fatalf("body = %s, want current session without secret/internal fields", body)
	}

	if got := response.Header().Get("Cache-Control"); got != routePrivateCacheControl {
		t.Fatalf("Cache-Control = %q, want private, no-store", got)
	}

	if got := response.Header().Get("Pragma"); got != "no-cache" {
		t.Fatalf("Pragma = %q, want no-cache", got)
	}

	if got := response.Header().Get("Vary"); !strings.Contains(got, "Cookie") {
		t.Fatalf("Vary = %q, want Cookie", got)
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesSessionMutationGuards(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)

	oldMethodResponse := httptest.NewRecorder()
	fixture.handler.ServeHTTP(
		oldMethodResponse,
		fixture.authenticatedJSONRequest(http.MethodGet, "/v1/account/password", ""),
	)

	if oldMethodResponse.Code != http.StatusMethodNotAllowed {
		t.Fatalf("GET password change status = %d, want %d; body = %s", oldMethodResponse.Code, http.StatusMethodNotAllowed, oldMethodResponse.Body.String())
	}

	if got := oldMethodResponse.Header().Get("Allow"); got != "POST, DELETE" {
		t.Fatalf("GET password change Allow = %q, want POST, DELETE", got)
	}

	missingCSRFRequest := fixture.authenticatedJSONRequest(http.MethodPost, "/v1/account/password", "")
	missingCSRFRequest.Header.Del("X-Csrf-Token")

	missingCSRFResponse := httptest.NewRecorder()
	fixture.handler.ServeHTTP(missingCSRFResponse, missingCSRFRequest)

	if missingCSRFResponse.Code != http.StatusForbidden ||
		!strings.Contains(missingCSRFResponse.Body.String(), `"code":"invalid_csrf_token"`) {
		t.Fatalf("password change without CSRF = %d/%s, want 403 invalid_csrf_token", missingCSRFResponse.Code, missingCSRFResponse.Body.String())
	}

	csrfToken := strings.Repeat("A", 43)
	missingSessionRequest := httptest.NewRequestWithContext(
		context.Background(),
		http.MethodPost,
		"/v1/account/password",
		nil,
	)
	missingSessionRequest.Header.Set("X-Csrf-Token", csrfToken)
	missingSessionRequest.AddCookie(&http.Cookie{Name: fixture.authCookies.CSRFCookieName(), Value: csrfToken})

	missingSessionResponse := httptest.NewRecorder()
	fixture.handler.ServeHTTP(missingSessionResponse, missingSessionRequest)

	if missingSessionResponse.Code != http.StatusUnauthorized {
		t.Fatalf("password change without session status = %d, want %d; body = %s", missingSessionResponse.Code, http.StatusUnauthorized, missingSessionResponse.Body.String())
	}

	response := httptest.NewRecorder()
	fixture.handler.ServeHTTP(
		response,
		fixture.authenticatedJSONRequest(http.MethodPost, "/v1/account/password", ""),
	)

	if response.Code != http.StatusBadRequest {
		t.Fatalf("password change without a body = %d/%s, want 400", response.Code, response.Body.String())
	}

	if got := response.Header().Get("Cache-Control"); got != routePrivateCacheControl {
		t.Fatalf("Cache-Control = %q, want private, no-store", got)
	}
}

func TestSessionGuardedPOSTResponseIsPrivate(t *testing.T) {
	t.Parallel()

	var subject string

	router := routes.NewRouter()
	router.HandleAPI(
		"POST /v1/widget-links",
		func(w http.ResponseWriter, r *http.Request) error {
			subject = ctxkeys.Get(r.Context(), ctxkeys.Principal).Subject

			api.WriteJSON(r.Context(), w, http.StatusOK, map[string]string{"url": "https://widgets.example/link"})

			return nil
		},
		middleware.RequireAPISessionAuth,
	)

	ctx := ctxkeys.Set(context.Background(), ctxkeys.Principal, model.Principal{
		Subject:   "widget-user-1",
		Kind:      model.CredentialKindSession,
		SessionID: "widget-session-1",
	})
	request := httptest.NewRequestWithContext(ctx, http.MethodPost, "/v1/widget-links", nil)
	response := httptest.NewRecorder()
	router.Handler().ServeHTTP(response, request)

	if response.Code != http.StatusOK ||
		!strings.Contains(response.Body.String(), `"url":"https://widgets.example/link"`) {
		t.Fatalf("response = %d/%s, want 200 URL", response.Code, response.Body.String())
	}

	if subject != "widget-user-1" {
		t.Fatalf("handler subject = %q, want widget-user-1", subject)
	}

	if got := response.Header().Get("Cache-Control"); got != routePrivateCacheControl {
		t.Fatalf("Cache-Control = %q, want private, no-store", got)
	}

	if got := response.Header().Get("Pragma"); got != "no-cache" {
		t.Fatalf("Pragma = %q, want no-cache", got)
	}

	if got := response.Header().Get("Vary"); !strings.Contains(got, "Cookie") {
		t.Fatalf("Vary = %q, want Cookie", got)
	}
}

func TestSetupRoutesAccountSessionsRequireBrowserAuth(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/v1/account/sessions", nil))

	if response.Code != http.StatusUnauthorized {
		t.Fatalf("status = %d, want %d; body = %s", response.Code, http.StatusUnauthorized, response.Body.String())
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesRevokeAccountSessionRequiresCSRF(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)
	targetSessionID := fixture.sessionStart.Session.ID
	request := httptest.NewRequestWithContext(
		context.Background(),
		http.MethodDelete,
		"/v1/account/sessions/"+targetSessionID,
		nil,
	)
	csrfToken := strings.Repeat("A", 43)

	request.Header.Set("Content-Type", api.JSONContentType)
	request.AddCookie(&http.Cookie{Name: fixture.authCookies.CSRFCookieName(), Value: csrfToken})
	request.AddCookie(&http.Cookie{Name: fixture.authCookies.AccessTokenCookieName(), Value: fixture.sessionStart.AccessToken.Value})

	response := httptest.NewRecorder()
	fixture.handler.ServeHTTP(response, request)

	if response.Code != http.StatusForbidden {
		t.Fatalf("status = %d, want %d; body = %s", response.Code, http.StatusForbidden, response.Body.String())
	}

	if body := response.Body.String(); !strings.Contains(body, `"code":"invalid_csrf_token"`) {
		t.Fatalf("body = %s, want invalid_csrf_token problem", body)
	}

	if _, err := fixture.sessionRepo.ByID(context.Background(), targetSessionID); err != nil {
		t.Fatalf("ByID() after blocked deletion error = %v", err)
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesRequiresRecentAuthForSensitiveAccountMutations(t *testing.T) {
	tests := []struct {
		name   string
		method string
		path   string
		body   string
	}{
		{
			name:   "email change",
			method: http.MethodPost,
			path:   "/v1/account/email-challenges",
			body:   `{"email":"new-route@example.com"}`,
		},
		{
			name:   "account deletion",
			method: http.MethodDelete,
			path:   "/v1/account",
			body:   `{"delete_confirmation":"DELETE"}`,
		},
		{
			name:   "session revocation",
			method: http.MethodDelete,
			path:   "",
			body:   "",
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			fixture := newAuthenticatedSecurityRouteFixture(t)

			path := test.path
			if path == "" {
				path = "/v1/account/sessions/" + fixture.sessionStart.Session.ID
			}

			staleVerifiedAt := timestamp.Now().Add(-time.Hour)
			if _, err := fixture.sessionRepo.UpdateRecentAuthVerifiedAt(
				context.Background(),
				fixture.sessionStart.Session.ID,
				fixture.userID,
				staleVerifiedAt,
			); err != nil {
				t.Fatalf("UpdateRecentAuthVerifiedAt() error = %v", err)
			}

			response := httptest.NewRecorder()
			fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(test.method, path, test.body))

			if response.Code != http.StatusForbidden {
				t.Fatalf("status = %d, want %d", response.Code, http.StatusForbidden)
			}

			if body := response.Body.String(); !strings.Contains(body, `"code":"recent_auth_required"`) {
				t.Fatalf("body = %s, want recent_auth_required problem", body)
			}

			user, err := fixture.userRepo.ByID(context.Background(), fixture.userID)
			if err != nil {
				t.Fatalf("user lookup after blocked request error = %v", err)
			}

			if user.PendingEmail != nil {
				t.Fatalf("pending email = %q, want nil because handler should be blocked", *user.PendingEmail)
			}
		})
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesFreshRecentAuthReachesSensitiveAccountHandlers(t *testing.T) {
	tests := []struct {
		name       string
		method     string
		path       string
		body       string
		wantStatus int
		assert     func(t *testing.T, fixture *authenticatedSecurityRouteFixture)
	}{
		{
			name:       "email change",
			method:     http.MethodPost,
			path:       "/v1/account/email-challenges",
			body:       `{"email":"new-route@example.com"}`,
			wantStatus: http.StatusAccepted,
			assert: func(t *testing.T, fixture *authenticatedSecurityRouteFixture) {
				t.Helper()

				user, err := fixture.userRepo.ByID(context.Background(), fixture.userID)
				if err != nil {
					t.Fatalf("user lookup error = %v", err)
				}

				if user.PendingEmail == nil || *user.PendingEmail != "new-route@example.com" {
					t.Fatalf("pending email = %v, want new-route@example.com", user.PendingEmail)
				}
			},
		},
		{
			name:       "account deletion",
			method:     http.MethodDelete,
			path:       "/v1/account",
			body:       `{"delete_confirmation":"DELETE"}`,
			wantStatus: http.StatusNoContent,
			assert: func(t *testing.T, fixture *authenticatedSecurityRouteFixture) {
				t.Helper()

				_, err := fixture.userRepo.ByID(context.Background(), fixture.userID)
				if !errors.Is(err, store.ErrUserNotFound) {
					t.Fatalf("user lookup error = %v, want ErrUserNotFound", err)
				}
			},
		},
		{
			name:       "session deletion",
			method:     http.MethodDelete,
			path:       "",
			body:       "",
			wantStatus: http.StatusNoContent,
			assert: func(t *testing.T, fixture *authenticatedSecurityRouteFixture) {
				t.Helper()

				if _, err := fixture.sessionRepo.ByID(context.Background(), fixture.sessionStart.Session.ID); !errors.Is(err, store.ErrSessionNotFound) {
					t.Fatalf("ByID() after delete error = %v, want ErrSessionNotFound", err)
				}
			},
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			fixture := newAuthenticatedSecurityRouteFixture(t)

			path := test.path
			if path == "" {
				path = "/v1/account/sessions/" + fixture.sessionStart.Session.ID
			}

			response := httptest.NewRecorder()

			fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(test.method, path, test.body))

			if response.Code != test.wantStatus {
				t.Fatalf("status = %d, want %d; body = %s", response.Code, test.wantStatus, response.Body.String())
			}

			test.assert(t, fixture)
		})
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesRateLimitsRecentAuthPassword(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)
	setRouteUserPassword(t, fixture, "correct-password")

	for range 5 {
		response := httptest.NewRecorder()
		fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(
			http.MethodPost,
			"/v1/auth/recent/password",
			`{"password":"wrong-password"}`,
		))

		if response.Code != http.StatusUnauthorized {
			t.Fatalf("pre-limit status = %d, want %d; body = %s", response.Code, http.StatusUnauthorized, response.Body.String())
		}
	}

	response := httptest.NewRecorder()
	fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(
		http.MethodPost,
		"/v1/auth/recent/password",
		`{"password":"wrong-password"}`,
	))

	if response.Code != http.StatusTooManyRequests {
		t.Fatalf("sixth status = %d, want %d; body = %s", response.Code, http.StatusTooManyRequests, response.Body.String())
	}

	if got := response.Header().Get("Retry-After"); got == "" {
		t.Fatal("sixth response missing Retry-After")
	}

	if body := response.Body.String(); !strings.Contains(body, `"code":"rate_limited"`) {
		t.Fatalf("body = %s, want rate_limited problem", body)
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesRateLimitsRecentAuthEmailChallenge(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)

	for range 5 {
		response := httptest.NewRecorder()
		fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(
			http.MethodPost,
			"/v1/auth/recent/email-challenges",
			`{}`,
		))

		if response.Code != http.StatusAccepted {
			t.Fatalf("pre-limit status = %d, want %d; body = %s", response.Code, http.StatusAccepted, response.Body.String())
		}
	}

	response := httptest.NewRecorder()
	fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(
		http.MethodPost,
		"/v1/auth/recent/email-challenges",
		`{}`,
	))

	if response.Code != http.StatusTooManyRequests {
		t.Fatalf("sixth status = %d, want %d; body = %s", response.Code, http.StatusTooManyRequests, response.Body.String())
	}

	if got := response.Header().Get("Retry-After"); got == "" {
		t.Fatal("sixth response missing Retry-After")
	}

	if body := response.Body.String(); !strings.Contains(body, `"code":"rate_limited"`) {
		t.Fatalf("body = %s, want rate_limited problem", body)
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesEmailChallengeSendLimitDoesNotBlockPasswordLogin(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)

	for range 5 {
		response := httptest.NewRecorder()
		fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(
			http.MethodPost,
			"/v1/auth/email-challenges",
			`{"email":"route@example.com"}`,
		))

		if response.Code != http.StatusAccepted {
			t.Fatalf("status = %d, want %d; body = %s", response.Code, http.StatusAccepted, response.Body.String())
		}
	}

	magicResponse := httptest.NewRecorder()
	fixture.handler.ServeHTTP(magicResponse, fixture.authenticatedJSONRequest(
		http.MethodPost,
		"/v1/auth/email-challenges",
		`{"email":"route@example.com"}`,
	))

	if magicResponse.Code != http.StatusTooManyRequests {
		t.Fatalf("sixth email challenge status = %d, want %d; body = %s", magicResponse.Code, http.StatusTooManyRequests, magicResponse.Body.String())
	}

	passwordResponse := httptest.NewRecorder()
	fixture.handler.ServeHTTP(passwordResponse, fixture.authenticatedJSONRequest(
		http.MethodPost,
		"/v1/auth/password",
		`{"email":"route@example.com","password":"wrong-password"}`,
	))

	if passwordResponse.Code == http.StatusTooManyRequests {
		t.Fatalf("password login was blocked by email-challenges bucket: body = %s", passwordResponse.Body.String())
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesFailedPasswordAuthConsumesGeneralRateLimit(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)
	setRouteUserPassword(t, fixture, "correct-password")

	for range 5 {
		response := httptest.NewRecorder()
		fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(
			http.MethodPost,
			"/v1/auth/password",
			`{"email":"route@example.com","password":"wrong-password"}`,
		))

		if response.Code != http.StatusUnauthorized {
			t.Fatalf("pre-limit status = %d, want %d; body = %s", response.Code, http.StatusUnauthorized, response.Body.String())
		}
	}

	response := httptest.NewRecorder()
	fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(
		http.MethodPost,
		"/v1/auth/password",
		`{"email":"route@example.com","password":"wrong-password"}`,
	))

	if response.Code != http.StatusTooManyRequests {
		t.Fatalf("sixth status = %d, want %d; body = %s", response.Code, http.StatusTooManyRequests, response.Body.String())
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesPasswordSuccessResetKeepsIPFailureBucket(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)
	setRouteUserPassword(t, fixture, "correct-password")

	for range 4 {
		response := httptest.NewRecorder()
		fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(
			http.MethodPost,
			"/v1/auth/password",
			`{"email":"route@example.com","password":"wrong-password"}`,
		))

		if response.Code != http.StatusUnauthorized {
			t.Fatalf("pre-success failure status = %d, want %d; body = %s", response.Code, http.StatusUnauthorized, response.Body.String())
		}
	}

	success := httptest.NewRecorder()
	fixture.handler.ServeHTTP(success, fixture.authenticatedJSONRequest(
		http.MethodPost,
		"/v1/auth/password",
		`{"email":"route@example.com","password":"correct-password"}`,
	))

	if success.Code != http.StatusOK {
		t.Fatalf("success status = %d, want %d; body = %s", success.Code, http.StatusOK, success.Body.String())
	}

	fifthFailure := httptest.NewRecorder()
	fixture.handler.ServeHTTP(fifthFailure, fixture.authenticatedJSONRequest(
		http.MethodPost,
		"/v1/auth/password",
		`{"email":"route@example.com","password":"wrong-password"}`,
	))

	if fifthFailure.Code != http.StatusUnauthorized {
		t.Fatalf("fifth failure status = %d, want %d; body = %s", fifthFailure.Code, http.StatusUnauthorized, fifthFailure.Body.String())
	}

	blocked := httptest.NewRecorder()
	fixture.handler.ServeHTTP(blocked, fixture.authenticatedJSONRequest(
		http.MethodPost,
		"/v1/auth/password",
		`{"email":"fresh@example.com","password":"wrong-password"}`,
	))

	if blocked.Code != http.StatusTooManyRequests {
		t.Fatalf("blocked status = %d, want %d; body = %s", blocked.Code, http.StatusTooManyRequests, blocked.Body.String())
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesRateLimitsEmailCodeVerificationMissingCookie(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)
	challengeID := "00000000-0000-4000-8000-000000000001"
	verifyPath := "/v1/auth/email-challenges/" + challengeID + "/verify"

	for range 5 {
		response := httptest.NewRecorder()
		fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(http.MethodPost, verifyPath, `{"code":"ABCD-EFGH"}`))

		if response.Code != http.StatusUnauthorized {
			t.Fatalf("missing-cookie verification status = %d, want %d; body = %s", response.Code, http.StatusUnauthorized, response.Body.String())
		}
	}

	blocked := httptest.NewRecorder()
	fixture.handler.ServeHTTP(blocked, fixture.authenticatedJSONRequest(http.MethodPost, verifyPath, `{"code":"ABCD-EFGH"}`))

	if blocked.Code != http.StatusTooManyRequests {
		t.Fatalf("sixth verification status = %d, want %d; body = %s", blocked.Code, http.StatusTooManyRequests, blocked.Body.String())
	}
}

//nolint:paralleltest // Uses real goose migrations; goose keeps package-level migration state.
func TestSetupRoutesRecentAuthCSRFRejectionDoesNotConsumeRateLimit(t *testing.T) {
	fixture := newAuthenticatedSecurityRouteFixture(t)

	for range 6 {
		response := httptest.NewRecorder()
		request := fixture.authenticatedJSONRequest(http.MethodPost, "/v1/auth/recent/password", `{"password":"wrong-password"}`)
		request.Header.Del("X-Csrf-Token")

		fixture.handler.ServeHTTP(response, request)

		if response.Code != http.StatusForbidden {
			t.Fatalf("csrf status = %d, want %d; body = %s", response.Code, http.StatusForbidden, response.Body.String())
		}

		if body := response.Body.String(); !strings.Contains(body, `"code":"invalid_csrf_token"`) {
			t.Fatalf("body = %s, want invalid_csrf_token problem", body)
		}
	}

	response := httptest.NewRecorder()
	fixture.handler.ServeHTTP(response, fixture.authenticatedJSONRequest(
		http.MethodPost,
		"/v1/auth/recent/password",
		`{"password":"wrong-password"}`,
	))

	if response.Code == http.StatusTooManyRequests {
		t.Fatalf("valid request after csrf failures was rate limited: body = %s", response.Body.String())
	}

	if response.Code != http.StatusUnprocessableEntity {
		t.Fatalf("valid request status = %d, want passwordless validation; body = %s", response.Code, response.Body.String())
	}
}

func TestSetupRoutesCORSPreflightRunsBeforeAuthAndCSRF(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	request := httptest.NewRequestWithContext(context.Background(), http.MethodOptions, "/v1/account/password", nil)
	request.Header.Set("Origin", "https://app.example.com")

	response := httptest.NewRecorder()

	handler.ServeHTTP(response, request)

	if response.Code != http.StatusNoContent {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusNoContent)
	}

	if got := response.Header().Get("Access-Control-Allow-Origin"); got != "https://app.example.com" {
		t.Fatalf("Access-Control-Allow-Origin = %q, want allowed origin", got)
	}

	if got := response.Header().Get("Access-Control-Allow-Headers"); !strings.Contains(got, "X-CSRF-Token") {
		t.Fatalf("Access-Control-Allow-Headers = %q, want X-CSRF-Token", got)
	}
}

func TestSetupRoutesAddsRequestAndSecurityHeaders(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/v1/session", nil))

	if response.Code != http.StatusOK {
		t.Fatalf("status = %d, want %d", response.Code, http.StatusOK)
	}

	if response.Header().Get("X-Request-ID") == "" {
		t.Fatal("missing X-Request-ID header")
	}

	if got := response.Header().Get("X-Frame-Options"); got != "DENY" {
		t.Fatalf("X-Frame-Options = %q, want DENY", got)
	}

	if got := response.Header().Get("X-Content-Type-Options"); got != "nosniff" {
		t.Fatalf("X-Content-Type-Options = %q, want nosniff", got)
	}

	if csp := response.Header().Get("Content-Security-Policy"); !strings.Contains(csp, "script-src 'self' 'nonce-") {
		t.Fatalf("Content-Security-Policy = %q, want nonce script policy", csp)
	}

	if len(response.Result().Cookies()) == 0 {
		t.Fatal("missing CSRF cookie from safe session request")
	}
}

func newSecurityRouteTestApp(t *testing.T) *app.App {
	t.Helper()

	cfg := &config.Config{
		AppName:            "Test App",
		AppEnv:             "development",
		AppURL:             "https://api.example.com",
		FrontendURL:        "https://app.example.com",
		SupportEmail:       "support@example.com",
		APIKeyPrefix:       "gbp",
		CORSAllowedOrigins: []string{"https://app.example.com"},
	}

	resolver, err := clientip.NewResolver(clientip.Options{})
	if err != nil {
		t.Fatalf("NewResolver() error = %v", err)
	}

	return &app.App{
		Cfg:              cfg,
		ClientIPResolver: resolver,
		AuthCookies:      httpcookie.NewAuthCookies(cfg),
		DocsService:      service.NewDocsService(t.TempDir()),
		LegalService:     service.NewLegalService(t.TempDir()),
		SitemapService:   service.NewSitemapService(cfg.AppURL),
		APIKeyRateLimiters: middleware.APIKeyRateLimiters{
			PerKey:    routeAllowLimiter{},
			PerUser:   routeAllowLimiter{},
			FailedIP:  routeAllowLimiter{},
			FailedKey: routeAllowLimiter{},
		},
	}
}

type authenticatedSecurityRouteFixture struct {
	handler     http.Handler
	authCookies *httpcookie.AuthCookies
	sessionRepo interface {
		UpdateRecentAuthVerifiedAt(ctx context.Context, sessionID, userID string, verifiedAt timestamp.Time) (*model.Session, error)
		ByID(ctx context.Context, id string) (*model.Session, error)
	}
	sessionStart *identity.SessionStart
	userRepo     store.UserRepository
	authService  *identity.Service
	accessTokens *authtoken.Service
	database     *sqlx.DB
	userID       string
}

func newAuthenticatedSecurityRouteFixture(t *testing.T) *authenticatedSecurityRouteFixture {
	t.Helper()

	return newAuthenticatedSecurityRouteFixtureWithSQLiteOptions(t, "")
}

// newAuthenticatedSecurityRouteFixtureWithSQLiteOptions appends SQLite DSN
// options, such as a journal mode, to the fixture's database file.
func newAuthenticatedSecurityRouteFixtureWithSQLiteOptions(tb testing.TB, sqliteOptions string) *authenticatedSecurityRouteFixture {
	tb.Helper()

	ctx := context.Background()
	cfg := &config.Config{
		AppName:          "Test App",
		AppEnv:           "development",
		AppURL:           "https://api.example.com",
		FrontendURL:      "https://app.example.com",
		SupportEmail:     "support@example.com",
		APIKeyPrefix:     "gbp",
		EmailFrom:        "noreply@example.com",
		SessionExpiry:    time.Hour,
		EmailTokenExpiry: time.Hour,
	}

	database, err := db.Init(ctx, "sqlite", filepath.Join(tb.TempDir(), "app.db")+sqliteOptions)
	if err != nil {
		tb.Fatalf("db.Init() error = %v", err)
	}

	tb.Cleanup(func() {
		_ = database.Close()
	})

	if err := db.RunMigrations(database.DB, "sqlite"); err != nil {
		tb.Fatalf("RunMigrations() error = %v", err)
	}

	authRepo := store.NewAuthRepository(database)
	userRepo := store.NewUserRepository(database)
	authIdentityRepo := store.NewAuthIdentityRepository(database)
	profileRepo := repository.NewProfileRepository(database)
	sessionRepo := store.NewSessionRepository(database)
	emailChallengeRepo := store.NewEmailAuthChallengeRepository(database)
	emailService := email.NewDevEmailService(cfg.EmailFrom, cfg.AppName)
	accessTokens := newRouteAccessTokens(tb, cfg.AppURL)
	authService := identity.NewService(
		authRepo,
		userRepo,
		authIdentityRepo,
		sessionRepo,
		emailChallengeRepo,
		service.NewAccountHooks(profileRepo),
		emailService,
		accessTokens,
		cfg.SessionExpiry,
		cfg.EmailTokenExpiry,
	)
	userService := service.NewUserService(authService, profileRepo, emailService)
	profileService := service.NewProfileService(profileRepo)
	authCookies := httpcookie.NewAuthCookies(cfg)

	resolver, err := clientip.NewResolver(clientip.Options{})
	if err != nil {
		tb.Fatalf("NewResolver() error = %v", err)
	}

	now := timestamp.Now()
	user := &model.User{
		ID:        "route-user",
		Email:     "route@example.com",
		CreatedAt: now,
	}
	profile := &model.Profile{
		ID:          "route-profile",
		UserID:      user.ID,
		Name:        "Route User",
		OnboardedAt: &now,
		CreatedAt:   now,
		UpdatedAt:   now,
	}

	authIdentity := &model.AuthIdentity{
		ID:              "route-identity",
		UserID:          user.ID,
		Provider:        model.OAuthProviderGoogle,
		ProviderSubject: "route-subject",
		ProviderEmail:   user.Email,
		CreatedAt:       now,
		UpdatedAt:       now,
	}
	if err := authRepo.ProvisionOAuthAccount(ctx, user, authIdentity, &repository.AccountProvisioning{Profile: profile}); err != nil {
		tb.Fatalf("provision route user: %v", err)
	}

	sessionStart, err := authService.CreateSession(ctx, user.ID, identity.SessionRequestInfo{
		UserAgent: "route-test",
		IPAddress: "127.0.0.1",
	})
	if err != nil {
		tb.Fatalf("CreateSession() error = %v", err)
	}

	application := &app.App{
		Cfg:              cfg,
		DB:               database,
		ClientIPResolver: resolver,
		AuthCookies:      authCookies,
		AccessTokens:     accessTokens,
		IdentityService:  authService,
		UserService:      userService,
		ProfileService:   profileService,
		EmailService:     emailService,
		APIKeyRateLimiters: middleware.APIKeyRateLimiters{
			PerKey:    routeAllowLimiter{},
			PerUser:   routeAllowLimiter{},
			FailedIP:  routeAllowLimiter{},
			FailedKey: routeAllowLimiter{},
		},
		DocsService:    service.NewDocsService(tb.TempDir()),
		LegalService:   service.NewLegalService(tb.TempDir()),
		SitemapService: service.NewSitemapService(cfg.AppURL),
	}

	return &authenticatedSecurityRouteFixture{
		handler:      routes.SetupRoutes(application),
		authCookies:  authCookies,
		sessionRepo:  sessionRepo,
		sessionStart: sessionStart,
		userRepo:     userRepo,
		authService:  authService,
		accessTokens: accessTokens,
		database:     database,
		userID:       user.ID,
	}
}

func newRouteAccessTokens(tb testing.TB, issuer string) *authtoken.Service {
	tb.Helper()

	key, err := authtoken.GenerateKey(authtoken.AlgorithmMLDSA44)
	if err != nil {
		tb.Fatalf("GenerateKey() error = %v", err)
	}

	keys, err := authtoken.NewKeySet(key)
	if err != nil {
		tb.Fatalf("NewKeySet() error = %v", err)
	}

	accessTokens, err := authtoken.NewService(keys, issuer, 5*time.Minute)
	if err != nil {
		tb.Fatalf("NewService() error = %v", err)
	}

	return accessTokens
}

func (f *authenticatedSecurityRouteFixture) authenticatedJSONRequest(method, path, body string) *http.Request {
	request := httptest.NewRequestWithContext(context.Background(), method, path, strings.NewReader(body))
	csrfToken := strings.Repeat("A", 43)

	request.Header.Set("Content-Type", api.JSONContentType)
	request.Header.Set("X-Csrf-Token", csrfToken)
	request.AddCookie(&http.Cookie{Name: f.authCookies.CSRFCookieName(), Value: csrfToken})
	request.AddCookie(&http.Cookie{Name: f.authCookies.AccessTokenCookieName(), Value: f.sessionStart.AccessToken.Value})

	return request
}

func setRouteUserPassword(t *testing.T, fixture *authenticatedSecurityRouteFixture, password string) {
	t.Helper()

	hash, err := fixture.authService.HashPassword(password)
	if err != nil {
		t.Fatalf("HashPassword() error = %v", err)
	}

	user, err := fixture.userRepo.ByID(context.Background(), fixture.userID)
	if err != nil {
		t.Fatalf("ByID() error = %v", err)
	}

	user.PasswordHash = &hash
	if err := fixture.userRepo.Update(context.Background(), user); err != nil {
		t.Fatalf("Update() error = %v", err)
	}
}

type routeAllowLimiter struct{}

func (routeAllowLimiter) Allow(context.Context, string) ratelimit.Result {
	return ratelimit.Result{
		Allowed:    true,
		Limit:      10,
		Remaining:  9,
		ResetAfter: time.Minute,
	}
}

func validRouteRawAPIKeyForTest() string {
	keyID := "ak000000000000000001"
	secret := strings.Repeat("A", 52)
	checksumInput := strings.Join([]string{"gbp", keyID, secret}, "_")
	hash := sha256.Sum256([]byte(checksumInput))
	checksum := hex.EncodeToString(hash[:4])

	return strings.Join([]string{"gbp", keyID, secret, checksum}, "_")
}

// Hypothesis: a subsystem this repository removed is still reachable. GET is
// 404 rather than 405 only when no method is registered for the path.
func TestSetupRoutesRemovedSubsystemsAreNotRegistered(t *testing.T) {
	t.Parallel()

	handler := routes.SetupRoutes(newSecurityRouteTestApp(t))

	for _, path := range []string{
		"/v1/goals",
		"/v1/goals/550e8400-e29b-41d4-a716-446655440000/entries/1",
		"/v1/billing/subscription",
		"/v1/billing/checkout",
		"/v1/billing/portal",
		"/v1/content/blog/posts",
		"/v1/newsletter/subscribe",
		"/v1/account/avatar",
		"/webhooks/payment/stripe",
	} {
		request := httptest.NewRequestWithContext(context.Background(), http.MethodGet, path, nil)
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, request)

		if response.Code != http.StatusNotFound {
			t.Errorf("GET %s status = %d, want %d", path, response.Code, http.StatusNotFound)
		}
	}
}
