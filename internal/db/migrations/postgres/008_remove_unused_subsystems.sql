-- +goose Up
-- Drop the tables of subsystems this backend does not have: billing and
-- subscriptions, goals, and files with their object storage. Migrations 001 to
-- 007 stay byte-identical to the boilerplate's. Children go before parents.

DROP INDEX IF EXISTS idx_goal_entries_completed;
DROP TABLE IF EXISTS goal_entries;

DROP INDEX IF EXISTS idx_goals_user_status;
DROP TABLE IF EXISTS goals;

DROP INDEX IF EXISTS idx_provider_events_subscription;
DROP TABLE IF EXISTS provider_events;

DROP INDEX IF EXISTS idx_checkout_reservations_provider_session;
DROP TABLE IF EXISTS checkout_reservations;

DROP INDEX IF EXISTS idx_subscriptions_provider_customer;
DROP INDEX IF EXISTS idx_subscriptions_provider_subscription;
DROP TABLE IF EXISTS subscriptions;

DROP INDEX IF EXISTS idx_object_cleanup_jobs_ready;
DROP TABLE IF EXISTS object_cleanup_jobs;

DROP INDEX IF EXISTS idx_files_owner_type;
DROP INDEX IF EXISTS idx_files_owner;
DROP INDEX IF EXISTS idx_files_user_id;
DROP TABLE IF EXISTS files;

-- +goose Down
-- Recreate the removed tables empty, with the structure migrations 001 and
-- 002 gave them. Removed data is not restored.

-- ============================================================================
-- FILES TABLE
-- File uploads (avatars, documents, etc.)
-- user_id: Who owns/created the file (enables "all user files" queries)
-- owner_type + owner_id: Polymorphic relationship (what entity it belongs to)
-- ============================================================================
CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    owner_type TEXT NOT NULL,
    owner_id TEXT NOT NULL,
    type TEXT NOT NULL,
    filename TEXT NOT NULL,
    original_name TEXT,
    mime_type TEXT,
    size INTEGER,
    storage_path TEXT NOT NULL,
    created_at TIMESTAMPTZ(0) NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_files_user_id ON files(user_id);
CREATE INDEX IF NOT EXISTS idx_files_owner ON files(owner_type, owner_id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_files_owner_type ON files(owner_type, owner_id, type) WHERE type IN ('avatar');

-- ============================================================================
-- OBJECT CLEANUP JOBS TABLE
-- Durable storage deletion work that survives deletion of its owning rows
-- ============================================================================
CREATE TABLE IF NOT EXISTS object_cleanup_jobs (
    id TEXT PRIMARY KEY,
    storage_path TEXT UNIQUE NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TIMESTAMPTZ(0) NOT NULL,
    last_attempt_at TIMESTAMPTZ(0),
    created_at TIMESTAMPTZ(0) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_object_cleanup_jobs_ready
ON object_cleanup_jobs(next_attempt_at, created_at, id);

-- ============================================================================
-- SUBSCRIPTIONS TABLE
-- Subscription plans and billing information
-- ============================================================================
CREATE TABLE IF NOT EXISTS subscriptions (
    id TEXT PRIMARY KEY,
    user_id TEXT UNIQUE NOT NULL,
    plan_id TEXT NOT NULL DEFAULT 'free',
    status TEXT NOT NULL DEFAULT 'active',
    provider_customer_id TEXT,
    provider_subscription_id TEXT,
    current_period_end TIMESTAMPTZ(0),
    cancel_at_period_end BOOLEAN NOT NULL DEFAULT FALSE,
    amount INTEGER,
    currency TEXT,
    interval TEXT,
    latest_provider_event_at TIMESTAMPTZ(0) NULL,
    latest_provider_event_rank INTEGER NOT NULL DEFAULT 0,
    latest_provider_event_id TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ(0) NOT NULL,
    updated_at TIMESTAMPTZ(0) NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- ============================================================================
-- CHECKOUT RESERVATIONS TABLE
-- Durable, single-slot Stripe Checkout creation state
-- ============================================================================
CREATE TABLE IF NOT EXISTS checkout_reservations (
    id TEXT PRIMARY KEY,
    subscription_id TEXT UNIQUE NOT NULL,
    provider TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    interval TEXT NOT NULL,
    provider_price_id TEXT NOT NULL,
    customer_email TEXT NOT NULL,
    success_url TEXT NOT NULL,
    cancel_url TEXT NOT NULL,
    status TEXT NOT NULL,
    provider_session_id TEXT NULL,
    provider_subscription_id TEXT NULL,
    checkout_url TEXT NULL,
    expires_at TIMESTAMPTZ(0) NOT NULL,
    created_at TIMESTAMPTZ(0) NOT NULL,
    updated_at TIMESTAMPTZ(0) NOT NULL,
    FOREIGN KEY (subscription_id) REFERENCES subscriptions(id) ON DELETE CASCADE
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_checkout_reservations_provider_session
ON checkout_reservations(provider, provider_session_id)
WHERE provider_session_id IS NOT NULL;

-- ============================================================================
-- PROVIDER EVENTS TABLE
-- Payment provider webhook idempotency keys
-- ============================================================================
CREATE TABLE IF NOT EXISTS provider_events (
    provider TEXT NOT NULL,
    event_id TEXT NOT NULL,
    subscription_id TEXT NOT NULL,
    PRIMARY KEY (provider, event_id),
    FOREIGN KEY (subscription_id) REFERENCES subscriptions(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_provider_events_subscription
ON provider_events(subscription_id);

-- ============================================================================
-- GOALS TABLE
-- User goals and progress tracking
-- ============================================================================
CREATE TABLE IF NOT EXISTS goals (
    id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    current_step INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ(0) NOT NULL,
    updated_at TIMESTAMPTZ(0) NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_goals_user_status ON goals(user_id, status);

-- ============================================================================
-- GOAL ENTRIES TABLE
-- Individual steps/entries for goals
-- ============================================================================
CREATE TABLE IF NOT EXISTS goal_entries (
    id TEXT PRIMARY KEY,
    goal_id TEXT NOT NULL,
    step INTEGER NOT NULL,
    completed BOOLEAN NOT NULL DEFAULT FALSE,
    note TEXT,
    completed_at TIMESTAMPTZ(0),
    created_at TIMESTAMPTZ(0) NOT NULL,
    FOREIGN KEY (goal_id) REFERENCES goals(id) ON DELETE CASCADE,
    UNIQUE(goal_id, step)
);

CREATE INDEX IF NOT EXISTS idx_goal_entries_completed ON goal_entries(goal_id, completed);


ALTER TABLE subscriptions
ADD COLUMN provider TEXT NOT NULL DEFAULT 'none';

CREATE UNIQUE INDEX IF NOT EXISTS idx_subscriptions_provider_customer
ON subscriptions(provider, provider_customer_id)
WHERE provider_customer_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_subscriptions_provider_subscription
ON subscriptions(provider, provider_subscription_id)
WHERE provider_subscription_id IS NOT NULL;
