//nolint:wsl_v5 // Service tests group setup, action, and assertions tightly for readability.
package service_test

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"strings"
	"testing"

	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/service"
)

func TestUserServiceCompleteOnboarding(t *testing.T) {
	t.Parallel()

	accounts, profiles := newOnboardingFakes()
	emailService := &fakeEmailService{notificationErr: errWelcomeEmailDown}
	svc := service.NewUserService(accounts, profiles, emailService)

	if err := svc.CompleteOnboarding(context.Background(), serviceTestUserID, serviceTestDisplayName); err != nil {
		t.Fatalf("CompleteOnboarding() returned best-effort email error = %v", err)
	}

	profile := profiles.profiles[serviceTestUserID]
	if profile.Name != serviceTestDisplayName || profile.RequiresOnboarding() ||
		len(emailService.welcomeEmails) != 1 ||
		emailService.welcomeEmails[0].email != serviceTestOnboardingEmail ||
		emailService.welcomeEmails[0].name != serviceTestDisplayName {
		t.Fatalf("CompleteOnboarding() emails=%#v, want updated profile and welcome email attempt", emailService.welcomeEmails)
	}
}

func TestUserServiceOnboardingLogOmitsDisplayName(t *testing.T) { //nolint:paralleltest // Temporarily replaces the process-global slog default.
	const privateDisplayName = "Private Display Name"

	var logs bytes.Buffer
	originalLogger := slog.Default()
	slog.SetDefault(slog.New(slog.NewJSONHandler(&logs, nil)))
	t.Cleanup(func() { slog.SetDefault(originalLogger) })

	accounts, profiles := newOnboardingFakes()
	emailService := &fakeEmailService{}
	svc := service.NewUserService(accounts, profiles, emailService)
	if err := svc.CompleteOnboarding(context.Background(), serviceTestUserID, privateDisplayName); err != nil {
		t.Fatalf("CompleteOnboarding() error = %v", err)
	}

	output := logs.String()
	if !strings.Contains(output, `"msg":"onboarding completed"`) || !strings.Contains(output, `"user_id":"`+serviceTestUserID+`"`) {
		t.Fatalf("CompleteOnboarding() log = %q, want event and user_id", output)
	}
	if strings.Contains(output, privateDisplayName) || strings.Contains(output, `"name":`) {
		t.Fatalf("CompleteOnboarding() log = %q, want no display name", output)
	}
	if profiles.profiles[serviceTestUserID].Name != privateDisplayName || len(emailService.welcomeEmails) != 1 || emailService.welcomeEmails[0].name != privateDisplayName {
		t.Fatalf("CompleteOnboarding() did not preserve display name persistence and welcome email behavior")
	}
}

// Hypothesis: onboarding fails, or skips the profile update, when the
// best-effort welcome email cannot find the account.
func TestUserServiceCompleteOnboardingWithoutAccountEmail(t *testing.T) {
	t.Parallel()

	_, profiles := newOnboardingFakes()
	emailService := &fakeEmailService{}
	svc := service.NewUserService(newFakeAccountIdentity(), profiles, emailService)

	if err := svc.CompleteOnboarding(context.Background(), serviceTestUserID, serviceTestDisplayName); err != nil {
		t.Fatalf("CompleteOnboarding() error = %v, want nil when only the welcome email is lost", err)
	}

	if profiles.profiles[serviceTestUserID].RequiresOnboarding() || len(emailService.welcomeEmails) != 0 {
		t.Fatalf("CompleteOnboarding() profile/emails = %#v/%#v, want onboarded and no email", profiles.profiles[serviceTestUserID], emailService.welcomeEmails)
	}

	missing := service.NewUserService(newFakeAccountIdentity(), newFakeProfileRepo(), emailService)
	if err := missing.CompleteOnboarding(context.Background(), serviceTestUserID, serviceTestDisplayName); !errors.Is(err, repository.ErrProfileNotFound) {
		t.Fatalf("CompleteOnboarding(no profile) error = %v, want ErrProfileNotFound", err)
	}
}

func newOnboardingFakes() (*fakeAccountIdentity, *fakeProfileRepo) {
	accounts := newFakeAccountIdentity()
	accounts.users[serviceTestUserID] = &model.User{ID: serviceTestUserID, Email: serviceTestOnboardingEmail}

	profiles := newFakeProfileRepo()
	profiles.profiles[serviceTestUserID] = &model.Profile{ID: "onboarding-profile", UserID: serviceTestUserID}

	return accounts, profiles
}

func TestUserServiceDeleteAccount(t *testing.T) {
	t.Parallel()

	t.Run("deletes database state before best-effort email", func(t *testing.T) {
		t.Parallel()

		accounts := newFakeAccountIdentity()
		accounts.users[serviceTestUserID] = testUser(t, serviceTestUserID, "user@example.com", "password", true)
		accounts.accountDeletion = &repository.AccountDeletion{DisplayName: serviceTestDisplayName}
		emailService := &fakeEmailService{err: errEmailDown}
		svc := service.NewUserService(accounts, newFakeProfileRepo(), emailService)

		if err := svc.DeleteAccount(context.Background(), serviceTestUserID); err != nil {
			t.Fatalf("DeleteAccount() returned best-effort side-effect error = %v", err)
		}

		if accounts.deletedID != serviceTestUserID {
			t.Fatalf("DeleteAccount() deleted user = %q, want %q", accounts.deletedID, serviceTestUserID)
		}

		if len(emailService.accountDeleted) != 1 || emailService.accountDeleted[0].name != serviceTestDisplayName {
			t.Fatalf("SendAccountDeletedEmail() calls = %#v, want profile display name", emailService.accountDeleted)
		}
	})

	t.Run("failed deletion is returned and sends no email", func(t *testing.T) {
		t.Parallel()

		accounts := newFakeAccountIdentity()
		accounts.deleteAccountErr = errDatabaseDown
		emailService := &fakeEmailService{}
		svc := service.NewUserService(accounts, newFakeProfileRepo(), emailService)

		if err := svc.DeleteAccount(context.Background(), serviceTestUserID); !errors.Is(err, errDatabaseDown) {
			t.Fatalf("DeleteAccount() error = %v, want the deletion failure", err)
		}

		if len(emailService.accountDeleted) != 0 {
			t.Fatalf("SendAccountDeletedEmail() calls = %#v, want none", emailService.accountDeleted)
		}
	})

	t.Run("profile not found falls back to generic display name", func(t *testing.T) {
		t.Parallel()

		accounts := newFakeAccountIdentity()
		accounts.users[serviceTestUserID] = testUser(t, serviceTestUserID, "user@example.com", "password", true)
		emailService := &fakeEmailService{}
		svc := service.NewUserService(accounts, newFakeProfileRepo(), emailService)

		if err := svc.DeleteAccount(context.Background(), serviceTestUserID); err != nil {
			t.Fatalf("DeleteAccount() error = %v", err)
		}

		if len(emailService.accountDeleted) != 1 || emailService.accountDeleted[0].name != "User" {
			t.Fatalf("SendAccountDeletedEmail() calls = %#v, want generic User name", emailService.accountDeleted)
		}
	})
}

func TestProfileServicePassThrough(t *testing.T) {
	t.Parallel()

	repo := newFakeProfileRepo()
	repo.profiles[serviceTestUserID] = &model.Profile{UserID: serviceTestUserID, Name: serviceTestDisplayName}
	svc := service.NewProfileService(repo)

	profile, err := svc.ByUserID(context.Background(), serviceTestUserID)
	if err != nil {
		t.Fatalf("ByUserID() error = %v", err)
	}

	if profile.Name != serviceTestDisplayName {
		t.Fatalf("ByUserID() profile = %#v, want %s", profile, serviceTestDisplayName)
	}

	updated, err := svc.UpdateName(context.Background(), serviceTestUserID, "Grace")
	if err != nil {
		t.Fatalf("UpdateName() error = %v", err)
	}

	if updated.Name != "Grace" || repo.lastUpdate.userID != serviceTestUserID {
		t.Fatalf("UpdateName() = %#v call=%#v, want authenticated user update", updated, repo.lastUpdate)
	}

	repo.updateErr = repository.ErrProfileNotFound
	if _, err := svc.UpdateName(context.Background(), serviceTestUserID, "Missing"); !errors.Is(err, repository.ErrProfileNotFound) {
		t.Fatalf("UpdateName() error = %v, want wrapped ErrProfileNotFound", err)
	}
}
