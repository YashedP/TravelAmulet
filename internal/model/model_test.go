package model_test

import (
	"encoding/json"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

func TestIsOAuthProvider(t *testing.T) {
	t.Parallel()

	tests := []struct {
		provider model.OAuthProvider
		want     bool
	}{
		{provider: model.OAuthProviderGoogle, want: true},
		{provider: model.OAuthProviderGitHub, want: true},
		{provider: model.OAuthProvider("linkedin")},
		{provider: ""},
	}

	for _, tt := range tests {
		t.Run(string(tt.provider), func(t *testing.T) {
			t.Parallel()

			if got := model.IsOAuthProvider(tt.provider); got != tt.want {
				t.Fatalf("IsOAuthProvider(%q) = %v, want %v", tt.provider, got, tt.want)
			}
		})
	}
}

func TestAPIActionHelpers(t *testing.T) {
	t.Parallel()

	allowTests := []struct {
		name     string
		actions  model.APIKeyActions
		required model.APIAction
		want     bool
	}{
		{name: "same action", actions: model.APIKeyActions{model.APIActionAccountRead}, required: model.APIActionAccountRead, want: true},
		{name: "another action is not implied", actions: model.APIKeyActions{model.APIActionAccountRead}, required: model.APIAction("example:read")},
		{name: "unknown denied", actions: model.APIKeyActions{model.APIAction("unknown")}, required: model.APIActionAccountRead},
	}

	for _, tt := range allowTests {
		t.Run(tt.name, func(t *testing.T) {
			t.Parallel()

			if got := model.APIActionAllows(tt.actions, tt.required); got != tt.want {
				t.Fatalf("APIActionAllows(%#v, %q) = %v, want %v", tt.actions, tt.required, got, tt.want)
			}
		})
	}

	actionTests := []struct {
		value string
		want  bool
	}{
		{value: string(model.APIActionAccountRead), want: true},
		{value: ""},
		{value: "invalid:write"},
	}

	for _, tt := range actionTests {
		t.Run("action_"+tt.value, func(t *testing.T) {
			t.Parallel()

			if got := model.IsAPIKeyAction(tt.value); got != tt.want {
				t.Fatalf("IsAPIKeyAction(%q) = %v, want %v", tt.value, got, tt.want)
			}
		})
	}

	normalized, err := model.NormalizeAPIKeyActions([]string{
		string(model.APIActionAccountRead),
		" " + string(model.APIActionAccountRead) + " ",
		string(model.APIActionAccountRead),
	})
	if err != nil {
		t.Fatalf("NormalizeAPIKeyActions() error = %v", err)
	}

	want := model.APIKeyActions{model.APIActionAccountRead}
	if !reflect.DeepEqual(normalized, want) {
		t.Fatalf("NormalizeAPIKeyActions() = %#v, want %#v", normalized, want)
	}

	if _, err := model.NormalizeAPIKeyActions(nil); err == nil {
		t.Fatal("NormalizeAPIKeyActions(nil) error = nil, want error")
	}

	if _, err := model.NormalizeAPIKeyActions([]string{"unknown"}); err == nil {
		t.Fatal("NormalizeAPIKeyActions(unknown) error = nil, want error")
	}
}

func TestAPIKeyIPAllowlistSQLAndJSON(t *testing.T) {
	t.Parallel()

	allowlist := model.APIKeyIPAllowlist{"127.0.0.1/32", "203.0.113.0/24"}

	value, err := allowlist.Value()
	if err != nil {
		t.Fatalf("APIKeyIPAllowlist.Value() error = %v", err)
	}

	if value != `["127.0.0.1/32","203.0.113.0/24"]` {
		t.Fatalf("APIKeyIPAllowlist.Value() = %v, want JSON array", value)
	}

	var scanned model.APIKeyIPAllowlist
	if err := scanned.Scan([]byte(`["127.0.0.1/32","203.0.113.0/24"]`)); err != nil {
		t.Fatalf("APIKeyIPAllowlist.Scan([]byte) error = %v", err)
	}

	if !reflect.DeepEqual(scanned, allowlist) {
		t.Fatalf("APIKeyIPAllowlist.Scan([]byte) = %#v, want %#v", scanned, allowlist)
	}

	if err := scanned.Scan(`["198.51.100.0/24"]`); err != nil {
		t.Fatalf("APIKeyIPAllowlist.Scan(string) error = %v", err)
	}

	if !reflect.DeepEqual(scanned, model.APIKeyIPAllowlist{"198.51.100.0/24"}) {
		t.Fatalf("APIKeyIPAllowlist.Scan(string) = %#v", scanned)
	}

	if err := scanned.Scan(`{"cidr":"127.0.0.1/32"}`); err == nil {
		t.Fatal("APIKeyIPAllowlist.Scan(object) error = nil, want error")
	}

	if err := scanned.Scan(123); err == nil {
		t.Fatal("APIKeyIPAllowlist.Scan(int) error = nil, want error")
	}
}

func TestAPIKeyJSONExposure(t *testing.T) {
	t.Parallel()

	key := model.APIKey{
		ID:          "key-1",
		KeyID:       "ak123",
		UserID:      "user-1",
		Name:        "Worker",
		KeyPrefix:   "gbp_ak123",
		KeyHash:     "hash-material",
		HashVersion: model.APIKeyHashVersionHMACSHA256,
		Actions:     model.APIKeyActions{model.APIActionAccountRead},
		Status:      model.APIKeyStatusActive,
		IPAllowlist: model.APIKeyIPAllowlist{"127.0.0.1/32"},
		CreatedAt:   timestamp.From(time.Date(2026, 7, 5, 15, 19, 23, 0, time.UTC)),
		UpdatedAt:   timestamp.From(time.Date(2026, 7, 5, 15, 19, 23, 0, time.UTC)),
	}

	encoded, err := json.Marshal(key)
	if err != nil {
		t.Fatalf("json.Marshal(APIKey) error = %v", err)
	}

	body := string(encoded)
	for _, leaked := range []string{"user_id", "key_hash", "hash_version", "hash-material"} {
		if strings.Contains(body, leaked) {
			t.Fatalf("APIKey JSON leaked %q: %s", leaked, body)
		}
	}

	if !strings.Contains(body, `"ip_allowlist":["127.0.0.1/32"]`) {
		t.Fatalf("APIKey JSON = %s, want ip_allowlist array", body)
	}
}

func TestSessionIsActive(t *testing.T) {
	t.Parallel()

	now := time.Date(2026, 7, 4, 12, 0, 0, 0, time.UTC)

	tests := []struct {
		name    string
		session model.Session
		want    bool
	}{
		{name: "before expiry", session: model.Session{ExpiresAt: timestamp.From(now.Add(time.Minute))}, want: true},
		{name: "at exact expiry", session: model.Session{ExpiresAt: timestamp.From(now)}},
		{name: "after expiry", session: model.Session{ExpiresAt: timestamp.From(now.Add(-time.Second))}},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			t.Parallel()

			if got := tt.session.IsActive(now); got != tt.want {
				t.Fatalf("IsActive() = %v, want %v", got, tt.want)
			}
		})
	}
}

func TestUserPasswordHelpers(t *testing.T) {
	t.Parallel()

	emptyHash := ""
	hash := "hashed-password"

	if (&model.User{}).HasPasswordConfigured() {
		t.Fatal("HasPasswordConfigured() with nil hash = true, want false")
	}

	if (&model.User{PasswordHash: &emptyHash}).HasPasswordConfigured() {
		t.Fatal("HasPasswordConfigured() with empty hash = true, want false")
	}

	user := &model.User{PasswordHash: &hash}
	if !user.HasPasswordConfigured() {
		t.Fatal("HasPasswordConfigured() with non-empty hash = false, want true")
	}

	response := model.NewUserResponse(user)
	if response == nil {
		t.Fatal("NewUserResponse() returned nil")
	}

	if user.PasswordHash == nil || *user.PasswordHash != hash {
		t.Fatal("NewUserResponse() mutated PasswordHash")
	}

	if !response.HasPassword {
		t.Fatal("NewUserResponse() HasPassword = false, want true")
	}

	var nilUser *model.User
	if model.NewUserResponse(nilUser) != nil {
		t.Fatal("NewUserResponse() on nil user returned non-nil")
	}
}

func TestProfileRequiresOnboarding(t *testing.T) {
	t.Parallel()

	onboardedAt := timestamp.Now()

	tests := []struct {
		name    string
		profile *model.Profile
		want    bool
	}{
		{name: "nil profile", want: true},
		{name: "nil onboarded at", profile: &model.Profile{}, want: true},
		{name: "onboarded", profile: &model.Profile{OnboardedAt: &onboardedAt}},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			t.Parallel()

			if got := tt.profile.RequiresOnboarding(); got != tt.want {
				t.Fatalf("RequiresOnboarding() = %v, want %v", got, tt.want)
			}
		})
	}
}
