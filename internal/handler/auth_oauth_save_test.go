//nolint:testpackage,wsl_v5 // These focused tests exercise the private OAuth flow.
package handler

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/oauth2"

	"github.com/YashedP/TravelAmulet/internal/api"
	"github.com/YashedP/TravelAmulet/internal/authtoken"
	"github.com/YashedP/TravelAmulet/internal/config"
	"github.com/YashedP/TravelAmulet/internal/ctxkeys"
	"github.com/YashedP/TravelAmulet/internal/db"
	"github.com/YashedP/TravelAmulet/internal/identity"
	"github.com/YashedP/TravelAmulet/internal/identity/store"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/service"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

const savedAnswerID = "0476a890-86e5-4745-979a-4450c59fdbe5"

// saveService can refuse a sign-in at either of its two steps.
type saveService struct {
	callbackAuthService

	signInErr, sessionErr error
}

func (s *saveService) AuthenticateOAuth(ctx context.Context, input identity.OAuthIdentityInput) (*model.User, error) {
	if s.signInErr != nil {
		return nil, s.signInErr
	}

	return s.callbackAuthService.AuthenticateOAuth(ctx, input)
}

func (s *saveService) CreateSession(ctx context.Context, userID string, info identity.SessionRequestInfo) (*identity.SessionStart, error) {
	if s.sessionErr != nil {
		return nil, s.sessionErr
	}

	return s.callbackAuthService.CreateSession(ctx, userID, info)
}

func (s *saveService) StartRecentAuthOAuth(context.Context, string, model.OAuthProvider) error {
	return nil
}

func startSignIn(t *testing.T, handler *authHandler, provider, query string) *httptest.ResponseRecorder {
	t.Helper()

	ctx := ctxkeys.Set(context.Background(), ctxkeys.Config, &config.Config{FrontendURL: "https://app.example.test"})
	request := httptest.NewRequestWithContext(ctx, http.MethodGet, "/auth/"+provider+query, nil)
	response := httptest.NewRecorder()

	if provider == "github" {
		handler.GitHubAuth(response, request)
	} else {
		handler.GoogleAuth(response, request)
	}

	return response
}

// Hypothesis: something other than one plain answer id gets into the state, or
// the id can be read in the cookie or in the address of the provider.
func TestOAuthStartKeepsOnlyAnAnswerID(t *testing.T) {
	t.Parallel()

	tests := map[string]struct{ query, want string }{
		"none":           {"", ""},
		"answer id":      {"?save=" + savedAnswerID, savedAnswerID},
		"capitals":       {"?save=" + strings.ToUpper(savedAnswerID), savedAnswerID},
		"empty":          {"?save=", ""},
		"twice":          {"?save=" + savedAnswerID + "&save=" + savedAnswerID, ""},
		"without dashes": {"?save=" + strings.ReplaceAll(savedAnswerID, "-", ""), ""},
		"braces":         {"?save={" + savedAnswerID + "}", ""},
		"urn":            {"?save=urn:uuid:" + savedAnswerID, ""},
		"address":        {"?save=https://evil.example/", ""},
		"36 other bytes": {"?save=//evil.example/aaaaaaaaaaaaaaaaaaaaa", ""},
		"line break":     {"?save=" + savedAnswerID[:34] + "%0d%0a", ""},
		"more after it":  {"?save=" + savedAnswerID + "%26auth_error=x", ""},
		"oversized":      {"?save=" + strings.Repeat("a", 100_000), ""},
	}

	for name, test := range tests {
		for _, provider := range []string{"google", "github"} {
			t.Run(name+" "+provider, func(t *testing.T) {
				t.Parallel()

				handler := oauthStateTestHandler()
				handler.githubOAuthConfig = &oauth2.Config{Endpoint: oauth2.Endpoint{AuthURL: "https://github.example/authorize"}}
				response := startSignIn(t, handler, provider, test.query)

				if response.Code != http.StatusTemporaryRedirect {
					t.Fatalf("status = %d, want the sign-in to start", response.Code)
				}

				cookie := response.Result().Cookies()[0]
				envelope, err := handler.decodeOAuthState(cookie.Value)
				if err != nil {
					t.Fatalf("decodeOAuthState() error = %v", err)
				}
				if envelope.SaveAnswerID != test.want {
					t.Fatalf("saved in state = %q, want %q", envelope.SaveAnswerID, test.want)
				}
				if test.want != "" && (strings.Contains(cookie.Value, test.want) || strings.Contains(response.Header().Get("Location"), test.want)) {
					t.Fatal("the id can be read outside the encrypted state")
				}
			})
		}
	}
}

func TestOAuthStartFailureKeepsTheAnswer(t *testing.T) {
	t.Parallel()

	handler := oauthStateTestHandler()
	handler.oauthStateEncryptionKey = []byte("too short")

	response := startSignIn(t, handler, "google", "?save="+savedAnswerID)
	want := "https://app.example.test/auth/complete?auth_error=oauth_start_failed&save=" + savedAnswerID
	if got := response.Header().Get("Location"); got != want {
		t.Fatalf("Location = %q, want %q", got, want)
	}
}

// Connecting an account and confirming who one is are no sign-in.
func TestOtherOAuthFlowsNeverCarryAnAnswer(t *testing.T) {
	t.Parallel()

	handler := oauthStateTestHandler()
	handler.authService = &saveService{}

	for name, start := range map[string]api.HandlerFunc{
		"connect":     handler.APIStartOAuthConnect,
		"recent auth": handler.APIStartRecentAuthOAuth,
	} {
		ctx := ctxkeys.Set(context.Background(), ctxkeys.Principal, *sessionPrincipal(ownerUserID, ownerSessionID))
		request := httptest.NewRequestWithContext(ctx, http.MethodPost, "/?save="+savedAnswerID, nil)
		request.SetPathValue("provider", "google")

		response := httptest.NewRecorder()
		if err := start(response, request); err != nil {
			t.Fatalf("%s: error = %v", name, err)
		}

		envelope, err := handler.decodeOAuthState(response.Result().Cookies()[0].Value)
		if err != nil {
			t.Fatalf("%s: decodeOAuthState() error = %v", name, err)
		}
		if envelope.SaveAnswerID != "" {
			t.Fatalf("%s: saved in state = %q, want none", name, envelope.SaveAnswerID)
		}
	}
}

// Hypothesis: an ending of the sign-in loses the answer, or a cookie that this
// API did not write puts one into the redirect.
func TestOAuthCallbackReturnsTheAnswerToSave(t *testing.T) {
	t.Parallel()

	const (
		complete = "https://app.example.test/auth/complete?"
		saved    = "&save=" + savedAnswerID
	)

	tests := map[string]struct {
		prepare func(*callbackFixture, *saveService, *oauthStateEnvelope)
		cookie  func(string) string
		query   string
		want    string
	}{
		"signed in":            {want: complete + "auth=oauth" + saved},
		"cancelled":            {query: "error=access_denied&state=" + callbackStateValue, want: complete + "auth_error=oauth_state_invalid" + saved},
		"another state":        {query: "state=other&code=code", want: complete + "auth_error=oauth_state_invalid" + saved},
		"save in the callback": {query: "error=access_denied&save=11111111-1111-1111-1111-111111111111", want: complete + "auth_error=oauth_state_invalid" + saved},
		"expired": {
			prepare: func(_ *callbackFixture, _ *saveService, e *oauthStateEnvelope) {
				e.ExpiresAt = timestamp.From(time.Now().Add(-time.Minute))
			},
			want: complete + "auth_error=oauth_state_invalid" + saved,
		},
		"exchange fails": {
			prepare: func(f *callbackFixture, _ *saveService, _ *oauthStateEnvelope) {
				f.oauthConfig.Endpoint.TokenURL = "http://127.0.0.1:0"
			},
			want: complete + "auth_error=oauth_exchange_failed" + saved,
		},
		"email belongs to another account": {
			prepare: func(_ *callbackFixture, s *saveService, _ *oauthStateEnvelope) {
				s.signInErr = identity.ErrOAuthIdentityNotLinked
			},
			want: complete + "auth_error=oauth_identity_not_linked" + saved,
		},
		"no session": {
			prepare: func(_ *callbackFixture, s *saveService, _ *oauthStateEnvelope) { s.sessionErr = io.ErrUnexpectedEOF },
			want:    complete + "auth_error=oauth_session_failed" + saved,
		},
		"nothing to save": {
			prepare: func(_ *callbackFixture, _ *saveService, e *oauthStateEnvelope) { e.SaveAnswerID = "" },
			want:    complete + "auth=oauth",
		},
		"tampered cookie": {
			cookie: func(value string) string {
				last := "A"
				if strings.HasSuffix(value[:len(value)-1], "A") {
					last = "B"
				}

				return value[:len(value)-2] + last + value[len(value)-1:]
			},
			want: complete + "auth_error=oauth_state_invalid",
		},
		"no cookie": {
			cookie: func(string) string { return "" },
			want:   complete + "auth_error=oauth_state_invalid",
		},
	}

	for name, test := range tests {
		t.Run(name, func(t *testing.T) {
			t.Parallel()

			fixture := newCallbackFixture(t)
			service := &saveService{callbackAuthService: callbackAuthService{}}
			fixture.handler.authService = service
			envelope := oauthStateEnvelope{
				State: callbackStateValue, Provider: string(model.OAuthProviderGitHub), Mode: oauthModeSignIn,
				PKCEVerifier: oauth2.GenerateVerifier(), ExpiresAt: timestamp.From(time.Now().Add(time.Minute)),
				SaveAnswerID: savedAnswerID,
			}
			if test.prepare != nil {
				test.prepare(fixture, service, &envelope)
			}

			cookie, err := fixture.handler.encodeOAuthState(envelope)
			if err != nil {
				t.Fatalf("encodeOAuthState() error = %v", err)
			}
			if test.cookie != nil {
				cookie = test.cookie(cookie)
			}

			response := fixture.callback(t, browser{stateCookie: cookie, query: test.query})
			if got := response.Header().Get("Location"); got != test.want {
				t.Fatalf("Location = %q, want %q", got, test.want)
			}
		})
	}
}

func saveTestTokens(t *testing.T) *authtoken.Service {
	t.Helper()

	key, err := authtoken.GenerateKey(authtoken.AlgorithmMLDSA44)
	if err != nil {
		t.Fatalf("GenerateKey() error = %v", err)
	}
	keys, err := authtoken.NewKeySet(key)
	if err != nil {
		t.Fatalf("NewKeySet() error = %v", err)
	}
	tokens, err := authtoken.NewService(keys, "https://api.example.test", 5*time.Minute)
	if err != nil {
		t.Fatalf("NewService() error = %v", err)
	}

	return tokens
}

// fakeGitHub answers the three requests of a sign-in without the network.
type fakeGitHub struct{}

func (fakeGitHub) RoundTrip(r *http.Request) (*http.Response, error) {
	body := map[string]string{
		"/login/oauth/access_token": `{"access_token":"provider-token","token_type":"Bearer"}`,
		"/user":                     `{"id":4711}`,
		"/user/emails":              `[{"email":"reader@example.com","primary":true,"verified":true}]`,
	}[r.URL.Path]

	return &http.Response{
		StatusCode: http.StatusOK, Request: r, Body: io.NopCloser(strings.NewReader(body)),
		Header: http.Header{"Content-Type": {"application/json"}},
	}, nil
}

// The whole way with the real account code: the first sign-in makes the
// account, and the second one finds it.
func TestOAuthSignInKeepsTheAnswerForNewAndExistingAccounts(t *testing.T) {
	t.Parallel()

	database, err := db.Init(context.Background(), "sqlite", filepath.Join(t.TempDir(), "app.db"))
	if err != nil {
		t.Fatalf("db.Init() error = %v", err)
	}
	t.Cleanup(func() { _ = database.Close() })
	if err := db.RunMigrations(database.DB, "sqlite"); err != nil {
		t.Fatalf("RunMigrations() error = %v", err)
	}

	handler := oauthStateTestHandler()
	handler.authService = identity.NewService(
		store.NewAuthRepository(database), store.NewUserRepository(database), store.NewAuthIdentityRepository(database),
		store.NewSessionRepository(database), store.NewEmailAuthChallengeRepository(database),
		service.NewAccountHooks(repository.NewProfileRepository(database)), nil, saveTestTokens(t), time.Hour, time.Hour,
	)
	handler.clientIPResolver = callbackIPResolver{}
	handler.providerClient = &http.Client{Transport: fakeGitHub{}}
	handler.githubOAuthConfig = &oauth2.Config{Endpoint: oauth2.Endpoint{ //nolint:gosec // Static test-only OAuth endpoints are not credentials.
		AuthURL: "https://github.example/login/oauth/authorize", TokenURL: "https://github.example/login/oauth/access_token",
	}}

	for _, account := range []string{"new", "existing"} {
		start := startSignIn(t, handler, "github", "?save="+savedAnswerID)
		provider, err := url.Parse(start.Header().Get("Location"))
		if err != nil {
			t.Fatalf("parse the provider's address: %v", err)
		}

		ctx := ctxkeys.Set(context.Background(), ctxkeys.Config, &config.Config{FrontendURL: "https://app.example.test"})
		request := httptest.NewRequestWithContext(ctx, http.MethodGet, "/auth/github/callback?code=code&state="+provider.Query().Get("state"), nil)
		request.AddCookie(start.Result().Cookies()[0])
		response := httptest.NewRecorder()
		handler.GitHubCallback(response, request)

		want := "https://app.example.test/auth/complete?auth=oauth&save=" + savedAnswerID
		if got := response.Header().Get("Location"); got != want {
			t.Fatalf("%s account: Location = %q, want %q", account, got, want)
		}

		var users int
		if err := database.Get(&users, "SELECT count(*) FROM users"); err != nil || users != 1 {
			t.Fatalf("%s account: users = %d, %v, want 1", account, users, err)
		}
	}
}
