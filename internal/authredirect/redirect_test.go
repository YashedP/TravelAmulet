package authredirect_test

import (
	"testing"

	"github.com/YashedP/TravelAmulet/internal/authredirect"
	"github.com/YashedP/TravelAmulet/internal/config"
)

func TestRedirectURLs(t *testing.T) {
	t.Parallel()

	cfg := &config.Config{FrontendURL: "https://app.example.test"}

	tests := []struct {
		name string
		got  string
		want string
	}{
		{
			name: "regular auth error",
			got:  authredirect.Error(cfg, authredirect.ErrorOAuthExchangeFailed),
			want: "https://app.example.test/auth/complete?auth_error=oauth_exchange_failed",
		},
		{
			name: "recent auth success",
			got:  authredirect.RecentSuccess(cfg, authredirect.ResultOAuth),
			want: "https://app.example.test/auth/recent/complete?recent_auth=oauth",
		},
		{
			name: "recent auth error",
			got:  authredirect.RecentError(cfg, authredirect.ErrorOAuthExchangeFailed),
			want: "https://app.example.test/auth/recent/complete?recent_auth_error=oauth_exchange_failed",
		},
		{
			name: "sign-in success with an answer to save",
			got:  authredirect.SignInSuccess(cfg, authredirect.ResultOAuth, "0476a890-86e5-4745-979a-4450c59fdbe5"),
			want: "https://app.example.test/auth/complete?auth=oauth&save=0476a890-86e5-4745-979a-4450c59fdbe5",
		},
		{
			name: "sign-in error with nothing to save",
			got:  authredirect.SignInError(cfg, authredirect.ErrorOAuthFailed, ""),
			want: "https://app.example.test/auth/complete?auth_error=oauth_failed",
		},
		{
			name: "the answer to save is encoded",
			got:  authredirect.SignInError(cfg, authredirect.ErrorOAuthFailed, "a&auth=oauth#//evil"),
			want: "https://app.example.test/auth/complete?auth_error=oauth_failed&save=a%26auth%3Doauth%23%2F%2Fevil",
		},
		{
			name: "query value is encoded",
			got:  authredirect.Error(cfg, authredirect.ErrorCode("needs review")),
			want: "https://app.example.test/auth/complete?auth_error=needs+review",
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			t.Parallel()

			if test.got != test.want {
				t.Fatalf("redirect URL = %q, want %q", test.got, test.want)
			}
		})
	}
}
