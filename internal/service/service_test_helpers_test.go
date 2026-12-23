//nolint:wsl_v5 // Service test fakes group setup and state mutation tightly for readability.
package service_test

import (
	"context"
	"errors"
	"fmt"
	"testing"
	"time"

	"golang.org/x/crypto/bcrypt"

	"github.com/YashedP/TravelAmulet/internal/identity"
	"github.com/YashedP/TravelAmulet/internal/model"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/timestamp"
)

const (
	serviceTestUserID          = "user-1"
	serviceTestDisplayName     = "Ada"
	serviceTestOnboardingEmail = "onboarding@example.com"
)

var (
	errWelcomeEmailDown = errors.New("welcome email down")
	errEmailDown        = errors.New("email down")
	errDatabaseDown     = errors.New("database down")
)

// fakeAccountIdentity stands in for identity's half of the account
// lifecycle. It runs nothing inside a transaction: it type-asserts the product
// hook to read and fill its fields as the real hook would.
type fakeAccountIdentity struct {
	users            map[string]*model.User
	deleteAccountErr error
	accountDeletion  *repository.AccountDeletion
	deletedID        string
}

func newFakeAccountIdentity() *fakeAccountIdentity {
	return &fakeAccountIdentity{
		users: map[string]*model.User{},
	}
}

func (a *fakeAccountIdentity) DeleteAccount(_ context.Context, userID string, product identity.TxHook) (string, error) {
	deletion, ok := product.(*repository.AccountDeletion)
	if !ok {
		return "", fmt.Errorf("%w: account deletion hook %T", errUnexpectedTxHook, product)
	}

	if a.deleteAccountErr != nil {
		return "", a.deleteAccountErr
	}

	user, ok := a.users[userID]
	if !ok {
		return "", identity.ErrUserNotFound
	}

	deletion.DisplayName = fallbackDisplayName
	if a.accountDeletion != nil {
		deletion.DisplayName = a.accountDeletion.DisplayName
	}

	delete(a.users, userID)
	a.deletedID = userID

	return user.Email, nil
}

func (a *fakeAccountIdentity) ByID(_ context.Context, userID string) (*model.User, error) {
	user, ok := a.users[userID]
	if !ok {
		return nil, identity.ErrUserNotFound
	}

	clone := *user

	return &clone, nil
}

var errUnexpectedTxHook = errors.New("unexpected identity transaction hook")

// fallbackDisplayName is the greeting product hooks use without a profile name.
const fallbackDisplayName = "User"

type fakeProfileRepo struct {
	profiles    map[string]*model.Profile
	byUserIDErr error
	createErr   error
	updateErr   error
	lastUpdate  profileUpdateCall
}

type profileUpdateCall struct {
	userID string
	name   string
}

func newFakeProfileRepo() *fakeProfileRepo {
	return &fakeProfileRepo{profiles: map[string]*model.Profile{}}
}

func (r *fakeProfileRepo) ByUserID(_ context.Context, userID string) (*model.Profile, error) {
	if r.byUserIDErr != nil {
		return nil, r.byUserIDErr
	}

	profile, ok := r.profiles[userID]
	if !ok {
		return nil, repository.ErrProfileNotFound
	}

	return cloneProfile(profile), nil
}

func (r *fakeProfileRepo) Create(_ context.Context, profile *model.Profile) error {
	if r.createErr != nil {
		return r.createErr
	}

	r.profiles[profile.UserID] = cloneProfile(profile)

	return nil
}

func (r *fakeProfileRepo) CompleteOnboarding(_ context.Context, userID, name string, now timestamp.Time) error {
	profile, ok := r.profiles[userID]
	if !ok {
		return repository.ErrProfileNotFound
	}

	profile.Name = name
	profile.OnboardedAt = &now
	profile.UpdatedAt = now

	return nil
}

func (r *fakeProfileRepo) UpdateName(_ context.Context, userID, name string) (*model.Profile, error) {
	r.lastUpdate = profileUpdateCall{userID: userID, name: name}
	if r.updateErr != nil {
		return nil, r.updateErr
	}

	profile, ok := r.profiles[userID]
	if !ok {
		return nil, repository.ErrProfileNotFound
	}

	profile.Name = name
	profile.UpdatedAt = timestamp.Now()

	return cloneProfile(profile), nil
}

type fakeEmailService struct {
	welcomeEmails   []emailNameCall
	accountDeleted  []emailNameCall
	err             error
	notificationErr error
}

type emailNameCall struct {
	email string
	name  string
}

func (s *fakeEmailService) SendWelcomeEmail(_ context.Context, email, name string) error {
	s.welcomeEmails = append(s.welcomeEmails, emailNameCall{email: email, name: name})

	return s.notificationErr
}

func (s *fakeEmailService) SendAccountDeletedEmail(_ context.Context, email, name string) error {
	s.accountDeleted = append(s.accountDeleted, emailNameCall{email: email, name: name})

	return s.err
}

func testUser(t *testing.T, id, email, password string, _ bool) *model.User {
	t.Helper()

	user := &model.User{
		ID:        id,
		Email:     email,
		CreatedAt: timestamp.From(time.Date(2026, 7, 4, 12, 0, 0, 0, time.UTC)),
	}
	if password != "" {
		hash, err := bcrypt.GenerateFromPassword([]byte(password), bcrypt.DefaultCost)
		if err != nil {
			t.Fatalf("hash test password: %v", err)
		}

		hashString := string(hash)
		user.PasswordHash = &hashString
	}

	return user
}

func cloneProfile(profile *model.Profile) *model.Profile {
	if profile == nil {
		return nil
	}

	cloned := *profile

	return &cloned
}
