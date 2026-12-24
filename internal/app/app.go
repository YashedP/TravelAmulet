package app

import (
	"context"
	"crypto"
	"errors"
	"fmt"
	"log/slog"

	"github.com/jmoiron/sqlx"

	"github.com/YashedP/TravelAmulet/internal/aiservice"
	"github.com/YashedP/TravelAmulet/internal/authtoken"
	"github.com/YashedP/TravelAmulet/internal/clientip"
	"github.com/YashedP/TravelAmulet/internal/config"
	"github.com/YashedP/TravelAmulet/internal/db"
	"github.com/YashedP/TravelAmulet/internal/httpcookie"
	"github.com/YashedP/TravelAmulet/internal/identity"
	"github.com/YashedP/TravelAmulet/internal/identity/store"
	"github.com/YashedP/TravelAmulet/internal/middleware"
	"github.com/YashedP/TravelAmulet/internal/ratelimit"
	"github.com/YashedP/TravelAmulet/internal/repository"
	"github.com/YashedP/TravelAmulet/internal/service"
	"github.com/YashedP/TravelAmulet/internal/service/email"
)

var (
	ErrAccessTokenKeyMissing    = errors.New("ACCESS_TOKEN_SIGNING_KEY is required in production")
	ErrInvalidAccessTokenKeySet = errors.New("invalid access-token key configuration")
	// ErrAccessTokenCookieTooLarge reports an issuer and signing key whose
	// widest access token would not fit a browser cookie, which browsers drop
	// silently, signing every user out on each request.
	ErrAccessTokenCookieTooLarge = errors.New("access-token cookie would exceed the 4096-byte browser limit; shorten APP_URL or use a smaller signing key")
)

// maxCookieBytes is the browser limit on a cookie's name plus value (RFC 6265bis
// section 5.6; enforced by Chromium and Firefox).
const maxCookieBytes = 4096

type App struct {
	Cfg                *config.Config
	DB                 *sqlx.DB
	ClientIPResolver   *clientip.Resolver
	AuthCookies        *httpcookie.AuthCookies
	AccessTokens       *authtoken.Service
	IdentityService    *identity.Service
	UserService        *service.UserService
	ProfileService     *service.ProfileService
	EmailService       email.EmailService
	APIKeyService      *service.APIKeyService
	APIKeyRateLimiters middleware.APIKeyRateLimiters
	DocsService        *service.DocsService
	LegalService       *service.LegalService
	SitemapService     *service.SitemapService
	HelloService       *service.HelloService
	PlaceService       *service.PlaceService
	AnswerService      *service.AnswerService
	TripService        *service.TripService
	TravelCleanup      *service.TravelCleanup
	ExampleRefresh     *service.ExampleRefresh
}

func New(ctx context.Context, cfg *config.Config) (*App, error) {
	accessTokens, err := newAccessTokenService(ctx, cfg)
	if err != nil {
		return nil, err
	}

	clientIPResolver, err := clientip.NewResolver(clientip.Options{
		TrustedProxyCIDRs: cfg.TrustedProxyCIDRs,
		HeaderStrategy:    cfg.ClientIPStrategy,
	})
	if err != nil {
		return nil, fmt.Errorf("initialize client IP resolver: %w", err)
	}

	// Initialize database
	database, err := db.Init(ctx, cfg.DBDriver, cfg.DBConnection)
	if err != nil {
		return nil, fmt.Errorf("failed to initialize database: %w", err)
	}

	defer func() {
		if err != nil {
			_ = database.Close()
		}
	}()

	// Run database migrations
	err = db.RunMigrations(database.DB, cfg.DBDriver)
	if err != nil {
		return nil, fmt.Errorf("failed to run migrations: %w", err)
	}

	// Repositories
	userRepository := store.NewUserRepository(database)
	authRepository := store.NewAuthRepository(database)
	authIdentityRepository := store.NewAuthIdentityRepository(database)
	profileRepository := repository.NewProfileRepository(database)
	sessionRepository := store.NewSessionRepository(database)
	emailAuthChallengeRepository := store.NewEmailAuthChallengeRepository(database)
	apiKeyRepository := repository.NewAPIKeyRepository(database)

	// Services
	var emailService email.EmailService
	if cfg.IsProduction() {
		emailService = email.NewEmailService(
			cfg.ResendAPIKey,
			cfg.EmailFrom,
			cfg.AppName,
		)
	} else {
		emailService = email.NewDevEmailService(
			cfg.EmailFrom,
			cfg.AppName,
		)
	}

	apiKeyService := service.NewAPIKeyService(apiKeyRepository, cfg.APIKeyHashPepper, cfg.APIKeyPrefix, cfg.APIKeyUsageMetadataUpdateInterval)
	apiKeyRateLimiters := middleware.APIKeyRateLimiters{
		PerKey:    ratelimit.NewMemoryLimiter(cfg.APIKeyPerKeyRateLimitRequests, cfg.APIKeyRateLimitWindow),
		PerUser:   ratelimit.NewMemoryLimiter(cfg.APIKeyPerUserRateLimitRequests, cfg.APIKeyRateLimitWindow),
		FailedIP:  ratelimit.NewMemoryLimiter(cfg.APIKeyFailedIPRateLimitRequests, cfg.APIKeyFailedRateLimitWindow),
		FailedKey: ratelimit.NewMemoryLimiter(cfg.APIKeyFailedKeyRateLimitRequests, cfg.APIKeyFailedRateLimitWindow),
	}
	authCookies := httpcookie.NewAuthCookies(cfg)
	identityService := identity.NewService(
		authRepository,
		userRepository,
		authIdentityRepository,
		sessionRepository,
		emailAuthChallengeRepository,
		service.NewAccountHooks(profileRepository),
		emailService,
		accessTokens,
		cfg.SessionExpiry,
		cfg.EmailTokenExpiry,
	)
	userService := service.NewUserService(identityService, profileRepository, emailService)
	profileService := service.NewProfileService(profileRepository)
	docsService := service.NewDocsService(cfg.ContentPath)
	legalService := service.NewLegalService(cfg.ContentPath)
	sitemapService := service.NewSitemapService(cfg.AppURL)
	aiClient := aiservice.NewClient(cfg.AIServiceURL)
	helloService := service.NewHelloService(cfg.ServiceName, cfg.Version, aiClient)

	answerRepository := repository.NewAnswerRepository(database)
	askLimitRepository := repository.NewAskLimitRepository(database)
	tripRepository := repository.NewTripRepository(database)
	placeService := service.NewPlaceService(repository.NewPlaceRepository(database), aiClient)
	// The pepper only seeds a key of its own for the hashes of addresses.
	answerService := service.NewAnswerService(aiClient, placeService, answerRepository, askLimitRepository, cfg.APIKeyHashPepper,
		service.AnswerSettings{
			RateLimit:      cfg.AskRateLimitRequests,
			RateWindow:     cfg.AskRateLimitWindow,
			DailyWritten:   cfg.AskVisitorDailyWrites,
			Timeout:        cfg.AskTimeout,
			CacheTTL:       cfg.AskCacheTTL,
			Retention:      cfg.AskRetention,
			TraceQuestions: cfg.AskTraceQuestions,
		})

	return &App{
		Cfg:                cfg,
		DB:                 database,
		ClientIPResolver:   clientIPResolver,
		AuthCookies:        authCookies,
		AccessTokens:       accessTokens,
		IdentityService:    identityService,
		UserService:        userService,
		ProfileService:     profileService,
		EmailService:       emailService,
		APIKeyService:      apiKeyService,
		APIKeyRateLimiters: apiKeyRateLimiters,
		DocsService:        docsService,
		LegalService:       legalService,
		SitemapService:     sitemapService,
		HelloService:       helloService,
		PlaceService:       placeService,
		AnswerService:      answerService,
		TripService:        service.NewTripService(tripRepository, answerService, cfg.TripsPerUser),
		TravelCleanup:      service.NewTravelCleanup(answerRepository, askLimitRepository, tripRepository, cfg.AskRetention),
		ExampleRefresh:     service.NewExampleRefresh(answerService),
	}, nil
}

// newAccessTokenService loads the configured signing and retired verification
// keys. Production refuses to start without a signing key; development
// generates an ephemeral ML-DSA-44 key, so access tokens do not survive a
// restart and browsers refresh them. Key material is never logged.
func newAccessTokenService(ctx context.Context, cfg *config.Config) (*authtoken.Service, error) {
	var (
		signingKey crypto.Signer
		err        error
	)

	switch {
	case len(cfg.AccessTokenSigningKey) > 0:
		signingKey, err = authtoken.ParsePrivateKeyPEM(cfg.AccessTokenSigningKey)
		if err != nil {
			return nil, fmt.Errorf("%w: ACCESS_TOKEN_SIGNING_KEY: %w", ErrInvalidAccessTokenKeySet, err)
		}
	case cfg.IsProduction():
		return nil, ErrAccessTokenKeyMissing
	default:
		signingKey, err = authtoken.GenerateKey(authtoken.AlgorithmMLDSA44)
		if err != nil {
			return nil, fmt.Errorf("generate development access-token key: %w", err)
		}
	}

	retired, err := authtoken.ParsePublicKeysPEM(cfg.AccessTokenVerificationKeys)
	if err != nil {
		return nil, fmt.Errorf("%w: ACCESS_TOKEN_VERIFICATION_KEYS: %w", ErrInvalidAccessTokenKeySet, err)
	}

	keys, err := authtoken.NewKeySet(signingKey, retired...)
	if err != nil {
		return nil, fmt.Errorf("%w: %w", ErrInvalidAccessTokenKeySet, err)
	}

	if len(cfg.AccessTokenSigningKey) == 0 {
		slog.WarnContext(ctx, "ACCESS_TOKEN_SIGNING_KEY is not set; using an ephemeral development key, so access tokens will not survive a restart",
			"kid", keys.ActiveKeyID(), "alg", keys.ActiveAlgorithm())
	}

	accessTokens, err := authtoken.NewService(keys, cfg.AppURL, cfg.AccessTokenExpiry)
	if err != nil {
		return nil, fmt.Errorf("initialize access tokens: %w", err)
	}

	cookieName := httpcookie.NewAuthCookies(cfg).AccessTokenCookieName()
	if size := len(cookieName) + accessTokens.MaxTokenBytes(); size > maxCookieBytes {
		return nil, fmt.Errorf("%w: worst case is %d bytes (alg %s)", ErrAccessTokenCookieTooLarge, size, keys.ActiveAlgorithm())
	}

	return accessTokens, nil
}

// HasTravelData reports whether the database can hold places, answers, and
// trips. SQLite cannot: search needs pgvector.
func (a *App) HasTravelData() bool {
	return a.Cfg.DBDriver == "pgx"
}

func (a *App) Close() error {
	if a.DB != nil {
		if err := a.DB.Close(); err != nil {
			return fmt.Errorf("close database: %w", err)
		}
	}

	return nil
}
