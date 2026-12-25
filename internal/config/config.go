package config

import (
	"encoding/base64"
	"errors"
	"fmt"
	"log/slog"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"
	"unicode"

	"github.com/joho/godotenv"
)

var (
	ErrInvalidAppEnvironment = errors.New("APP_ENV must be exactly development or production")
	ErrInvalidAppURL         = errors.New("APP_URL must be an exact http or https origin")
	ErrInvalidFrontendURL    = errors.New("FRONTEND_URL must be an exact http or https origin")
	ErrInvalidAIServiceURL   = errors.New("AI_SERVICE_URL must be an exact http or https origin")
	ErrInvalidOAuthStateKey  = errors.New("OAUTH_STATE_ENCRYPTION_KEY must be base64-encoded 32 bytes")
	ErrInvalidAPIKeyPepper   = errors.New("API_KEY_HASH_PEPPER must be base64-encoded 32 bytes")
	ErrInvalidCORSOrigin     = errors.New("CORS_ALLOWED_ORIGINS must contain exact http or https origins")
	ErrProductionConfig      = errors.New("required configuration is missing")
	ErrConflictingKeySource  = errors.New("set either the access-token key value or its _FILE path, not both")
	ErrAccessTokenKeyFile    = errors.New("access-token key file could not be read")
	ErrTraceQuestions        = errors.New("ASK_DEBUG_TRACE_QUESTIONS must not be true in production")
	ErrInvalidAskRetention   = errors.New("ASK_RETENTION must be at least 24h longer than ASK_CACHE_TTL")
	ErrInvalidAccessTokenTTL = errors.New("ACCESS_TOKEN_EXPIRY must be between 30s and 15m and no longer than SESSION_EXPIRY")
)

const (
	defaultSessionExpiry  = 7 * 24 * time.Hour
	defaultAccessTokenTTL = 5 * time.Minute
	// MinAccessTokenTTL and MaxAccessTokenTTL bound ACCESS_TOKEN_EXPIRY: below
	// the minimum, browsers refresh constantly and the 30-second refresh grace
	// window exceeds the token lifetime; above the maximum, revocation on
	// ordinary routes lags too long.
	MinAccessTokenTTL       = 30 * time.Second
	MaxAccessTokenTTL       = 15 * time.Minute
	defaultEmailTokenExpiry = 10 * time.Minute
	oauthStateKeyBytes      = 32
	apiKeyPepperBytes       = 32
)

// resendKeyPrefix begins every Resend API key.
const resendKeyPrefix = "re_"

const (
	defaultAPIKeyPerKeyRateLimitRequests     = 300
	defaultAPIKeyPerUserRateLimitRequests    = 1000
	defaultAPIKeyFailedIPRateLimitRequests   = 20
	defaultAPIKeyFailedKeyRateLimitRequests  = 10
	defaultAPIKeyRateLimitWindow             = time.Minute
	defaultAPIKeyFailedRateLimitWindow       = 5 * time.Minute
	defaultAPIKeyUsageMetadataUpdateInterval = time.Hour
)

const (
	defaultAskRateLimitRequests  = 10
	defaultAskRateLimitWindow    = 10 * time.Minute
	defaultAskVisitorDailyWrites = 20
	defaultAskTimeout            = 90 * time.Second
	defaultAskCacheTTL           = 24 * time.Hour
	defaultAskRetention          = 72 * time.Hour
	defaultTripsPerUser          = 100
	// minAnswerReadTime is how long the last visitor to get a cached answer can
	// read it again.
	minAnswerReadTime = 24 * time.Hour
)

const (
	defaultFrontendAppPath = "/app/dashboard"
	defaultAIServiceURL    = "http://localhost:8000"
	defaultVersion         = "dev"
	appEnvDevelopment      = "development"
	appEnvProduction       = "production"
	httpScheme             = "http"
	httpsScheme            = "https"
)

type Config struct {
	// Application
	AppName string
	// Version is APP_VERSION, which the image build sets to the commit SHA.
	Version     string
	AppEnv      string
	AppURL      string
	FrontendURL string
	Port        string
	// SupportEmail is SUPPORT_EMAIL, where visitors can write. Empty when there is none.
	SupportEmail string
	ContentPath  string
	// EnvFileLoaded reports whether a .env file was read. False is normal in a
	// container, where every value comes from the environment.
	EnvFileLoaded bool

	// Frontend redirects
	FrontendAppPath string

	// AIServiceURL is AI_SERVICE_URL, the origin of the Python AI service.
	AIServiceURL string

	// Asking questions. ASK_RATE_LIMIT_REQUESTS questions are free at once, and
	// the allowance fills up again over ASK_RATE_LIMIT_WINDOW.
	AskRateLimitRequests int
	AskRateLimitWindow   time.Duration
	// AskVisitorDailyWrites is how many written answers one visitor gets a day.
	AskVisitorDailyWrites int
	AskTimeout            time.Duration
	AskCacheTTL           time.Duration
	// AskRetention is how long a finished answer can be read again. It covers
	// the cache's time plus a day.
	AskRetention time.Duration
	// AskTraceQuestions puts questions on trace spans. Production refuses it.
	AskTraceQuestions bool
	TripsPerUser      int

	// Database (optional driver switch via ENV, default: sqlite)
	DBDriver     string
	DBConnection string

	// Security
	SessionExpiry time.Duration
	// AccessTokenExpiry is the signed access-token lifetime.
	AccessTokenExpiry time.Duration
	// AccessTokenSigningKey is the active PKCS #8 PEM private key. Empty in
	// development selects an ephemeral ML-DSA-44 key; production requires it.
	AccessTokenSigningKey []byte
	// AccessTokenVerificationKeys holds retired PKIX PEM public keys that still
	// verify tokens during a rotation overlap.
	AccessTokenVerificationKeys       []byte
	EmailTokenExpiry                  time.Duration
	OAuthStateEncryptionKey           []byte
	APIKeyPrefix                      string
	APIKeyHashPepper                  []byte
	APIKeyPerKeyRateLimitRequests     int
	APIKeyPerUserRateLimitRequests    int
	APIKeyFailedIPRateLimitRequests   int
	APIKeyFailedKeyRateLimitRequests  int
	APIKeyRateLimitWindow             time.Duration
	APIKeyFailedRateLimitWindow       time.Duration
	APIKeyUsageMetadataUpdateInterval time.Duration
	CORSAllowedOrigins                []string
	TrustedProxyCIDRs                 string
	ClientIPStrategy                  string

	// OAuth
	GoogleClientID     string
	GoogleClientSecret string
	GitHubClientID     string
	GitHubClientSecret string

	// Email
	EmailFrom    string
	ResendAPIKey string
	// EmailEnabled says that ResendAPIKey is a real key, not the placeholder a
	// deployment starts with. Browsers read it to offer sign-in by email or not.
	EmailEnabled bool

	// Observability (optional)
	SentryDSN string
	// ServiceName is OTEL_SERVICE_NAME: the service field on log lines and the
	// service.name of traces and metrics. Defaults to APP_NAME in lower-kebab-case.
	ServiceName string
	// OTLPEndpoint is OTEL_EXPORTER_OTLP_ENDPOINT, the Collector's OTLP/HTTP
	// base URL. Empty keeps trace and metric export off; telemetry.Setup
	// checks the value and keeps export off when it is malformed.
	OTLPEndpoint string
}

func Load() (*Config, error) {
	// Load .env file if it exists. Nothing is logged here: the logger is set
	// up from this configuration, so a line printed now would be plain text
	// with no service field. The caller reports EnvFileLoaded after logger.Init.
	envFileLoaded := godotenv.Load() == nil

	var missing missingConfig

	appEnv := envStringRequired(&missing, "APP_ENV")
	isProduction := appEnv == appEnvProduction
	appURL := envURLRequired(&missing, "APP_URL")
	frontendURL := envURLStringRequiredIfProduction(&missing, isProduction, "FRONTEND_URL", appURL)
	aiServiceURL := envURLStringRequiredIfProduction(&missing, isProduction, "AI_SERVICE_URL", defaultAIServiceURL)
	corsAllowedOrigins := envStringListRequiredIfProduction(&missing, isProduction, "CORS_ALLOWED_ORIGINS")
	oauthStateKey, oauthStateKeyErr := envBase64KeyRequired(&missing, "OAUTH_STATE_ENCRYPTION_KEY", oauthStateKeyBytes, ErrInvalidOAuthStateKey)
	apiKeyHashPepper, apiKeyPepperErr := envBase64KeyRequired(&missing, "API_KEY_HASH_PEPPER", apiKeyPepperBytes, ErrInvalidAPIKeyPepper)
	signingKey, signingKeyErr := envSecretOrFile("ACCESS_TOKEN_SIGNING_KEY")
	verificationKeys, verificationKeysErr := envSecretOrFile("ACCESS_TOKEN_VERIFICATION_KEYS")

	if isProduction && len(signingKey) == 0 && signingKeyErr == nil {
		missing.add("ACCESS_TOKEN_SIGNING_KEY")
	}

	cfg := &Config{
		// Application
		AppName:      envString("APP_NAME", "TravelAmulet"),
		Version:      envString("APP_VERSION", defaultVersion),
		AppEnv:       appEnv, // Required: 'development' or 'production'
		AppURL:       appURL,
		FrontendURL:  frontendURL,
		Port:         envString("PORT", "8090"),
		SupportEmail: envString("SUPPORT_EMAIL", ""),
		ContentPath:  envString("CONTENT_PATH", "content"),

		EnvFileLoaded: envFileLoaded,

		FrontendAppPath: envPath("FRONTEND_APP_PATH", defaultFrontendAppPath),

		AIServiceURL: aiServiceURL,

		// Asking questions
		AskRateLimitRequests:  envInt("ASK_RATE_LIMIT_REQUESTS", defaultAskRateLimitRequests),
		AskRateLimitWindow:    envPositiveDuration("ASK_RATE_LIMIT_WINDOW", defaultAskRateLimitWindow),
		AskVisitorDailyWrites: envInt("ASK_VISITOR_DAILY_WRITTEN_ANSWERS", defaultAskVisitorDailyWrites),
		AskTimeout:            envPositiveDuration("ASK_TIMEOUT", defaultAskTimeout),
		AskCacheTTL:           envPositiveDuration("ASK_CACHE_TTL", defaultAskCacheTTL),
		AskRetention:          envPositiveDuration("ASK_RETENTION", defaultAskRetention),
		AskTraceQuestions:     strings.EqualFold(strings.TrimSpace(os.Getenv("ASK_DEBUG_TRACE_QUESTIONS")), "true"),
		TripsPerUser:          envInt("TRIPS_PER_USER", defaultTripsPerUser),

		// Database
		DBDriver:     envString("DB_DRIVER", "sqlite"),
		DBConnection: envString("DB_CONNECTION", "./data/app.db?_pragma=foreign_keys(1)&_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)"),

		// Security
		SessionExpiry:                     envDuration("SESSION_EXPIRY", defaultSessionExpiry),
		AccessTokenExpiry:                 envDuration("ACCESS_TOKEN_EXPIRY", defaultAccessTokenTTL),
		AccessTokenSigningKey:             signingKey,
		AccessTokenVerificationKeys:       verificationKeys,
		EmailTokenExpiry:                  envDuration("EMAIL_TOKEN_EXPIRY", defaultEmailTokenExpiry),
		OAuthStateEncryptionKey:           oauthStateKey,
		APIKeyPrefix:                      envStringRequired(&missing, "API_KEY_PREFIX"),
		APIKeyHashPepper:                  apiKeyHashPepper,
		APIKeyPerKeyRateLimitRequests:     envInt("API_KEY_PER_KEY_RATE_LIMIT_REQUESTS", defaultAPIKeyPerKeyRateLimitRequests),
		APIKeyPerUserRateLimitRequests:    envInt("API_KEY_PER_USER_RATE_LIMIT_REQUESTS", defaultAPIKeyPerUserRateLimitRequests),
		APIKeyFailedIPRateLimitRequests:   envInt("API_KEY_FAILED_IP_RATE_LIMIT_REQUESTS", defaultAPIKeyFailedIPRateLimitRequests),
		APIKeyFailedKeyRateLimitRequests:  envInt("API_KEY_FAILED_KEY_RATE_LIMIT_REQUESTS", defaultAPIKeyFailedKeyRateLimitRequests),
		APIKeyRateLimitWindow:             envDuration("API_KEY_RATE_LIMIT_WINDOW", defaultAPIKeyRateLimitWindow),
		APIKeyFailedRateLimitWindow:       envDuration("API_KEY_FAILED_RATE_LIMIT_WINDOW", defaultAPIKeyFailedRateLimitWindow),
		APIKeyUsageMetadataUpdateInterval: envDuration("API_KEY_USAGE_METADATA_UPDATE_INTERVAL", defaultAPIKeyUsageMetadataUpdateInterval),
		CORSAllowedOrigins:                corsAllowedOrigins,
		TrustedProxyCIDRs:                 envString("TRUSTED_PROXY_CIDRS", ""),
		ClientIPStrategy:                  envString("CLIENT_IP_HEADER_STRATEGY", "generic"),

		// OAuth
		GoogleClientID:     envString("GOOGLE_CLIENT_ID", ""),
		GoogleClientSecret: envString("GOOGLE_CLIENT_SECRET", ""),
		GitHubClientID:     envString("GITHUB_CLIENT_ID", ""),
		GitHubClientSecret: envString("GITHUB_CLIENT_SECRET", ""),

		// Email (Resend configuration optional in development, required in production)
		EmailFrom:    envString("EMAIL_FROM", "noreply@example.com"),
		ResendAPIKey: envStringRequiredIfProduction(&missing, isProduction, "RESEND_API_KEY"),

		// Observability
		SentryDSN:    envString("SENTRY_DSN", ""),
		ServiceName:  envString("OTEL_SERVICE_NAME", serviceNameFromAppName(envString("APP_NAME", "TravelAmulet"))),
		OTLPEndpoint: envString("OTEL_EXPORTER_OTLP_ENDPOINT", ""),
	}

	if err := missing.Err(); err != nil {
		return nil, err
	}

	cfg.EmailEnabled = strings.HasPrefix(cfg.ResendAPIKey, resendKeyPrefix)

	// The service is reached inside the cluster, so plain http is accepted.
	normalizedAIServiceURL, err := normalizeBaseURL(cfg.AIServiceURL, false, ErrInvalidAIServiceURL)
	if err != nil {
		return nil, err
	}

	cfg.AIServiceURL = normalizedAIServiceURL

	if oauthStateKeyErr != nil {
		return nil, oauthStateKeyErr
	}

	if apiKeyPepperErr != nil {
		return nil, apiKeyPepperErr
	}

	if err := errors.Join(signingKeyErr, verificationKeysErr); err != nil {
		return nil, err
	}

	if isProduction && cfg.AskTraceQuestions {
		return nil, ErrTraceQuestions
	}

	if cfg.AskRetention < cfg.AskCacheTTL+minAnswerReadTime {
		return nil, ErrInvalidAskRetention
	}

	if cfg.AccessTokenExpiry < MinAccessTokenTTL || cfg.AccessTokenExpiry > MaxAccessTokenTTL || cfg.AccessTokenExpiry > cfg.SessionExpiry {
		return nil, ErrInvalidAccessTokenTTL
	}

	if err := cfg.Validate(); err != nil {
		return nil, err
	}

	return cfg, nil
}

type missingConfig []string

func (m *missingConfig) Err() error {
	if len(*m) == 0 {
		return nil
	}

	return fmt.Errorf("%w: %s", ErrProductionConfig, strings.Join(*m, ", "))
}

func (m *missingConfig) add(key string) {
	*m = append(*m, key)
}

func envString(key, def string) string {
	value := os.Getenv(key)
	if value == "" {
		value = def
	}

	return value
}

func envStringRequired(missing *missingConfig, key string) string {
	value := strings.TrimSpace(os.Getenv(key))
	if value == "" {
		missing.add(key)
	}

	return value
}

func envURL(key, def string) string {
	return strings.TrimRight(envString(key, def), "/")
}

func envURLRequired(missing *missingConfig, key string) string {
	return strings.TrimRight(envStringRequired(missing, key), "/")
}

func envStringRequiredIfProduction(missing *missingConfig, isProduction bool, key string) string {
	return envStringRequiredIf(missing, isProduction, key)
}

func envStringRequiredIf(missing *missingConfig, required bool, key string) string {
	if required {
		return envStringRequired(missing, key)
	}

	return envString(key, "")
}

func envBase64KeyRequired(missing *missingConfig, key string, expectedBytes int, invalidErr error) ([]byte, error) {
	value := strings.TrimSpace(os.Getenv(key))
	if value == "" {
		missing.add(key)

		return nil, nil
	}

	decoded, err := base64.StdEncoding.DecodeString(value)
	if err != nil || len(decoded) != expectedBytes {
		return nil, invalidErr
	}

	return decoded, nil
}

// envSecretOrFile reads key from its value or from the file named by key_FILE.
// Neither value nor file content is ever logged.
func envSecretOrFile(key string) ([]byte, error) {
	value := strings.TrimSpace(os.Getenv(key))
	path := strings.TrimSpace(os.Getenv(key + "_FILE"))

	switch {
	case value != "" && path != "":
		return nil, fmt.Errorf("%w: %s", ErrConflictingKeySource, key)
	case path != "":
		data, err := os.ReadFile(path) //nolint:gosec // Operator-configured secret path.
		if err != nil {
			return nil, fmt.Errorf("%w: %s_FILE", ErrAccessTokenKeyFile, key)
		}

		return data, nil
	case value != "":
		return []byte(value), nil
	default:
		return nil, nil
	}
}

func envInt(key string, def int) int {
	v := strings.TrimSpace(os.Getenv(key))
	if v == "" {
		return def
	}

	parsed, err := strconv.Atoi(v)
	if err != nil || parsed <= 0 {
		slog.Warn("config invalid integer, using default", "key", key, "default", def)

		return def
	}

	return parsed
}

func envStringListRequiredIfProduction(missing *missingConfig, isProduction bool, key string) []string {
	value := strings.TrimSpace(os.Getenv(key))
	if value == "" {
		if isProduction {
			missing.add(key)
		}

		return nil
	}

	parts := strings.Split(value, ",")
	values := make([]string, 0, len(parts))
	seen := map[string]struct{}{}

	for _, part := range parts {
		item := strings.TrimSpace(part)
		if _, ok := seen[item]; ok {
			continue
		}

		seen[item] = struct{}{}
		values = append(values, item)
	}

	return values
}

func normalizeOrigin(value string) (string, error) {
	value = strings.TrimSpace(value)
	if value == "" || strings.Contains(value, "*") {
		return "", ErrInvalidCORSOrigin
	}

	parsed, err := url.Parse(value)
	if err != nil {
		return "", ErrInvalidCORSOrigin
	}

	if parsed.Scheme != httpScheme && parsed.Scheme != httpsScheme {
		return "", ErrInvalidCORSOrigin
	}

	if parsed.Host == "" || parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "" {
		return "", ErrInvalidCORSOrigin
	}

	if parsed.Path != "" && parsed.Path != "/" {
		return "", ErrInvalidCORSOrigin
	}

	return parsed.Scheme + "://" + parsed.Host, nil
}

func normalizeBaseURL(value string, requireHTTPS bool, invalidErr error) (string, error) {
	value = strings.TrimSpace(value)

	parsed, err := url.Parse(value)
	if err != nil || !parsed.IsAbs() || parsed.Host == "" || parsed.User != nil || parsed.Opaque != "" || parsed.RawQuery != "" || parsed.Fragment != "" {
		return "", invalidErr
	}

	if parsed.Scheme != httpScheme && parsed.Scheme != httpsScheme {
		return "", invalidErr
	}

	if requireHTTPS && parsed.Scheme != httpsScheme {
		return "", invalidErr
	}

	if parsed.Path != "" && parsed.Path != "/" {
		return "", invalidErr
	}

	return parsed.Scheme + "://" + parsed.Host, nil
}

func envURLStringRequiredIfProduction(missing *missingConfig, isProduction bool, key, def string) string {
	if isProduction {
		return envURLRequired(missing, key)
	}

	return envURL(key, def)
}

func envPath(key string, def string) string {
	value := strings.Trim(envString(key, def), "/")
	if value == "" {
		return "/"
	}

	return "/" + value
}

func envDuration(key string, def time.Duration) time.Duration {
	v, ok := os.LookupEnv(key)
	if !ok || v == "" {
		return def
	}

	d, err := time.ParseDuration(v)
	if err != nil {
		slog.Warn("config invalid duration, using default", "key", key, "value", v, "default", def)

		return def
	}

	return d
}

// envPositiveDuration is envDuration for a value that zero or less makes no sense for.
func envPositiveDuration(key string, def time.Duration) time.Duration {
	value := envDuration(key, def)
	if value <= 0 {
		slog.Warn("config duration must be positive, using default", "key", key, "default", def)

		return def
	}

	return value
}

// serviceNameFromAppName turns APP_NAME into the default service name, for
// example "Example App 2" into "example-app-2".
func serviceNameFromAppName(appName string) string {
	name := strings.Join(strings.FieldsFunc(strings.ToLower(appName), func(char rune) bool {
		return !unicode.IsLetter(char) && !unicode.IsDigit(char)
	}), "-")
	if name == "" {
		return "app"
	}

	return name
}

func (c *Config) IsDevelopment() bool {
	return c.AppEnv == appEnvDevelopment
}

func (c *Config) Validate() error {
	switch c.AppEnv {
	case appEnvDevelopment, appEnvProduction:
	default:
		return ErrInvalidAppEnvironment
	}

	appURL, err := normalizeBaseURL(c.AppURL, c.IsProduction(), ErrInvalidAppURL)
	if err != nil {
		return err
	}

	frontendURL, err := normalizeBaseURL(c.FrontendURL, c.IsProduction(), ErrInvalidFrontendURL)
	if err != nil {
		return err
	}

	c.AppURL = appURL
	c.FrontendURL = frontendURL

	normalizedOrigins := make([]string, 0, len(c.CORSAllowedOrigins))
	seenOrigins := map[string]struct{}{}

	for _, origin := range c.CORSAllowedOrigins {
		normalized, err := normalizeOrigin(origin)
		if err != nil {
			return err
		}

		if _, ok := seenOrigins[normalized]; ok {
			continue
		}

		seenOrigins[normalized] = struct{}{}
		normalizedOrigins = append(normalizedOrigins, normalized)
	}

	c.CORSAllowedOrigins = normalizedOrigins

	return nil
}

func (c *Config) IsProduction() bool {
	return c.AppEnv == appEnvProduction
}

// CanSendCodes reports whether a requested sign-in code reaches its reader. In
// development the code is written to the log, so no mail key is needed.
func (c *Config) CanSendCodes() bool {
	return c.EmailEnabled || !c.IsProduction()
}

func (c *Config) FrontendURLFor(path string) string {
	if path == "" {
		return c.FrontendURL
	}

	if path == "/" {
		return c.FrontendURL + "/"
	}

	if !strings.HasPrefix(path, "/") {
		path = "/" + path
	}

	return c.FrontendURL + path
}

// Sanitized returns a copy of the config with only public/safe fields.
// All secrets, credentials, and sensitive data are excluded.
// Safe to expose in ctx, templates and client-facing contexts.
func (c *Config) Sanitized() *Config {
	return &Config{
		AppName:      c.AppName,
		AppEnv:       c.AppEnv,
		AppURL:       c.AppURL,
		FrontendURL:  c.FrontendURL,
		Port:         c.Port,
		SupportEmail: c.SupportEmail,
		ContentPath:  c.ContentPath,

		FrontendAppPath:    c.FrontendAppPath,
		CORSAllowedOrigins: append([]string(nil), c.CORSAllowedOrigins...),

		EmailFrom:    c.EmailFrom,
		EmailEnabled: c.EmailEnabled,

		GoogleClientID: c.GoogleClientID,
		GitHubClientID: c.GitHubClientID,
	}
}
