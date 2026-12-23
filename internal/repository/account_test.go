//nolint:paralleltest,wsl_v5 // Repository tests use readable fixture IDs and grouped invariant assertions.
package repository_test

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/jmoiron/sqlx"

	"github.com/YashedP/TravelAmulet/internal/identity/store"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

const onboardingTestName = "Ada"

// Hypothesis: completing onboarding leaves the profile unmarked or its name
// unchanged, or silently succeeds for an account with no profile.
func TestProfileRepositoryCompleteOnboarding(t *testing.T) {
	database := newRepositoryTestDB(t)
	repo := repository.NewProfileRepository(database)
	seedUserWithEmail(t, database, "onboarding-user", "onboarding@example.com")
	now := timestamp.From(repositoryTestNow())
	mustExec(t, database, `INSERT INTO profiles (id, user_id, name, created_at, updated_at) VALUES ($1, $2, '', $3, $3)`, "onboarding-profile", "onboarding-user", now)

	before, err := repo.ByUserID(context.Background(), "onboarding-user")
	if err != nil || !before.RequiresOnboarding() {
		t.Fatalf("ByUserID() before onboarding = %#v, %v; want a profile that requires onboarding", before, err)
	}

	if err := repo.CompleteOnboarding(context.Background(), "onboarding-user", onboardingTestName, now); err != nil {
		t.Fatalf("CompleteOnboarding() error = %v", err)
	}

	profile, err := repo.ByUserID(context.Background(), "onboarding-user")
	if err != nil {
		t.Fatalf("ByUserID() error = %v", err)
	}
	if profile.Name != onboardingTestName || profile.RequiresOnboarding() || !profile.OnboardedAt.Equal(now.Time) {
		t.Fatalf("onboarded profile = %#v, want name Ada and onboarded_at set", profile)
	}

	if err := repo.CompleteOnboarding(context.Background(), "missing-user", onboardingTestName, now); !errors.Is(err, repository.ErrProfileNotFound) {
		t.Fatalf("CompleteOnboarding(missing) error = %v, want ErrProfileNotFound", err)
	}
}

func TestUserRepositoryDeleteAccountIfAllowed(t *testing.T) {
	runAccountDeletionContract(t, newRepositoryTestDB(t))
}

func TestUserRepositoryDeleteAccountIfAllowedPostgres(t *testing.T) {
	runAccountDeletionContract(t, newPostgresRepositoryTestDB(t))
}

func runAccountDeletionContract(t *testing.T, database *sqlx.DB) {
	t.Helper()

	repo := newAccountRepository(database)
	now := timestamp.From(repositoryTestNow())

	seedUserWithEmail(t, database, "allowed-user", "allowed@example.com")
	seedUserWithEmail(t, database, "other-user", "other@example.com")
	mustExec(t, database, `INSERT INTO profiles (id, user_id, name, created_at, updated_at) VALUES ($1, $2, $3, $4, $5)`, "profile-allowed", "allowed-user", "Ada", now, now)

	deleted, err := repo.DeleteAccountIfAllowed(context.Background(), "allowed-user")
	if err != nil {
		t.Fatalf("DeleteAccountIfAllowed() error = %v", err)
	}
	if deleted.Email != "allowed@example.com" || deleted.DisplayName != "Ada" {
		t.Fatalf("DeleteAccountIfAllowed() = %#v, want deletion side-effect data", deleted)
	}
	if got := mustCount(t, database, `SELECT COUNT(*) FROM users WHERE id = $1`, "allowed-user"); got != 0 {
		t.Fatalf("deleted user count = %d, want 0", got)
	}
	if got := mustCount(t, database, `SELECT COUNT(*) FROM profiles WHERE user_id = $1`, "allowed-user"); got != 0 {
		t.Fatalf("deleted user profile count = %d, want cascade delete", got)
	}
	if got := mustCount(t, database, `SELECT COUNT(*) FROM users WHERE id = $1`, "other-user"); got != 1 {
		t.Fatalf("other user count = %d, want left intact", got)
	}

	if _, err := repo.DeleteAccountIfAllowed(context.Background(), "allowed-user"); !errors.Is(err, store.ErrUserNotFound) {
		t.Fatalf("DeleteAccountIfAllowed() missing user error = %v, want ErrUserNotFound", err)
	}
}

func TestProfileRepositoryUniquenessAndNotFound(t *testing.T) {
	database := newRepositoryTestDB(t)
	seedUserWithEmail(t, database, "user-1", "user@example.com")
	seedUserWithEmail(t, database, "user-2", "other@example.com")
	repo := repository.NewProfileRepository(database)

	if _, err := repo.ByUserID(context.Background(), "missing-user"); !errors.Is(err, repository.ErrProfileNotFound) {
		t.Fatalf("ByUserID() missing error = %v, want ErrProfileNotFound", err)
	}

	profile := &model.Profile{UserID: "user-1", Name: "Ada"}
	if err := repo.Create(context.Background(), profile); err != nil {
		t.Fatalf("Create() error = %v", err)
	}
	if profile.ID == "" || profile.CreatedAt.IsZero() || profile.UpdatedAt.IsZero() {
		t.Fatalf("Create() did not fill defaults: %#v", profile)
	}

	loaded, err := repo.ByUserID(context.Background(), "user-1")
	if err != nil {
		t.Fatalf("ByUserID() error = %v", err)
	}
	if loaded.Name != "Ada" {
		t.Fatalf("ByUserID() name = %q, want Ada", loaded.Name)
	}

	duplicate := &model.Profile{ID: "profile-duplicate", UserID: "user-1", Name: "Duplicate"}
	if err := repo.Create(context.Background(), duplicate); err == nil {
		t.Fatal("Create() duplicate profile error = nil, want unique constraint error")
	}

	updated, err := repo.UpdateName(context.Background(), "user-1", "Grace")
	if err != nil {
		t.Fatalf("UpdateName() error = %v", err)
	}
	if updated.Name != "Grace" || updated.UserID != "user-1" {
		t.Fatalf("UpdateName() = %#v", updated)
	}

	if _, err := repo.UpdateName(context.Background(), "user-2", "No Profile"); !errors.Is(err, repository.ErrProfileNotFound) {
		t.Fatalf("UpdateName() missing error = %v, want ErrProfileNotFound", err)
	}
}

// Hypothesis: sign-up must create the user and its product rows atomically;
// a product insert failure must not leave a user without a profile.
func TestAccountProvisioningCommitsWithIdentityTransaction(t *testing.T) {
	database := newRepositoryTestDB(t)
	auth := store.NewAuthRepository(database)
	ctx := context.Background()
	now := timestamp.From(repositoryTestNow())

	newAccount := func(id string) (*model.User, *model.AuthIdentity, *repository.AccountProvisioning) {
		user := &model.User{ID: id, Email: id + "@example.com", CreatedAt: now}
		identity := &model.AuthIdentity{
			ID: "identity-" + id, UserID: id, Provider: model.OAuthProviderGoogle,
			ProviderSubject: "subject-" + id, ProviderEmail: user.Email, CreatedAt: now, UpdatedAt: now,
		}
		provision := &repository.AccountProvisioning{
			Profile: &model.Profile{ID: "profile-" + id, UserID: id, CreatedAt: now, UpdatedAt: now},
		}

		return user, identity, provision
	}

	user, identity, provision := newAccount("provisioned")
	if err := auth.ProvisionOAuthAccount(ctx, user, identity, provision); err != nil {
		t.Fatalf("ProvisionOAuthAccount() error = %v", err)
	}
	if got := mustCount(t, database, `SELECT COUNT(*) FROM profiles WHERE id = $1 AND user_id = $2`, provision.Profile.ID, user.ID); got != 1 {
		t.Fatalf("provisioned profile count = %d, want 1", got)
	}

	failing, failingIdentity, failingProvision := newAccount("failing")
	failingProvision.Profile.ID = provision.Profile.ID
	if err := auth.ProvisionOAuthAccount(ctx, failing, failingIdentity, failingProvision); err == nil {
		t.Fatal("ProvisionOAuthAccount() error = nil, want duplicate profile failure")
	}
	for _, query := range []string{
		`SELECT COUNT(*) FROM users WHERE id = $1`,
		`SELECT COUNT(*) FROM profiles WHERE user_id = $1`,
		`SELECT COUNT(*) FROM auth_identities WHERE user_id = $1`,
	} {
		if got := mustCount(t, database, query, failing.ID); got != 0 {
			t.Fatalf("%s after failed provisioning = %d, want 0", query, got)
		}
	}
}

func TestEmailChangeDisplayNameFallsBackToUser(t *testing.T) {
	database := newRepositoryTestDB(t)
	auth := store.NewAuthRepository(database)
	ctx := context.Background()
	now := timestamp.From(repositoryTestNow())

	for _, test := range []struct {
		userID  string
		profile *string
		want    string
	}{
		{userID: "named", profile: new("Ada"), want: "Ada"},
		{userID: "blank", profile: new(""), want: "User"},
		{userID: "profileless", want: "User"},
	} {
		seedUser(t, database, test.userID)
		seedSession(t, database, "session-"+test.userID, test.userID, "session-hash-"+test.userID)
		if test.profile != nil {
			mustExec(t, database, `INSERT INTO profiles (id, user_id, name, created_at, updated_at) VALUES ($1, $2, $3, $4, $4)`, "profile-"+test.userID, test.userID, *test.profile, now)
		}
		challenge := &model.EmailAuthChallenge{
			ID: "email-change-" + test.userID, Email: "new-" + test.userID + "@example.com",
			Purpose: model.EmailAuthChallengePurposeEmailChange, BrowserSecretHash: "browser-" + test.userID, CodeHash: "code-" + test.userID,
			ExpiresAt: now.Add(time.Hour), CreatedAt: now,
		}
		displayName := &repository.EmailChangeDisplayName{UserID: test.userID}
		oldEmail, err := auth.RequestEmailChange(ctx, test.userID, "session-"+test.userID, challenge, displayName)
		if err != nil {
			t.Fatalf("%s RequestEmailChange() error = %v", test.userID, err)
		}
		if oldEmail != test.userID+"@example.com" || displayName.DisplayName != test.want {
			t.Fatalf("%s old email/display name = %q/%q, want %q", test.userID, oldEmail, displayName.DisplayName, test.want)
		}
	}
}
