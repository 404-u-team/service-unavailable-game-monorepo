-- Additive, idempotent migration for both existing and new Core API databases.
CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    login VARCHAR(255) NOT NULL UNIQUE,
    email VARCHAR(255) NOT NULL UNIQUE,
    password_hash VARCHAR(255) NOT NULL,
    balance INT NOT NULL DEFAULT 10000,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS games (
    owner TEXT NOT NULL,
    id UUID NOT NULL,
    state JSONB NOT NULL,
    clock_at TIMESTAMPTZ NOT NULL,
    saved_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner, id)
);

CREATE INDEX IF NOT EXISTS games_owner_saved_idx ON games (owner, saved_at DESC);

CREATE TABLE IF NOT EXISTS game_actions (
    owner TEXT NOT NULL,
    game_id UUID NOT NULL,
    request_id UUID NOT NULL,
    fingerprint TEXT NOT NULL,
    PRIMARY KEY (owner, game_id, request_id),
    FOREIGN KEY (owner, game_id) REFERENCES games (owner, id) ON DELETE CASCADE
);

ALTER TABLE users ALTER COLUMN password_hash DROP NOT NULL;
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS users_email_ci_idx ON users (lower(email));
CREATE INDEX IF NOT EXISTS users_login_ci_idx ON users (lower(login));

CREATE TABLE IF NOT EXISTS account_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS account_sessions_user_idx ON account_sessions (user_id);

CREATE TABLE IF NOT EXISTS account_challenges (
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    purpose TEXT NOT NULL CHECK (purpose IN ('verify', 'reset')),
    digest TEXT NOT NULL,
    issued_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    attempts INTEGER NOT NULL,
    PRIMARY KEY (user_id, purpose)
);

CREATE TABLE IF NOT EXISTS account_identities (
    issuer TEXT NOT NULL,
    subject TEXT NOT NULL,
    user_id UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,
    PRIMARY KEY (issuer, subject),
    UNIQUE (user_id, issuer)
);

CREATE TABLE IF NOT EXISTS oidc_requests (
    state_hash TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    verifier TEXT NOT NULL,
    nonce TEXT NOT NULL,
    session_hash TEXT,
    user_id UUID REFERENCES users(id) ON DELETE CASCADE,
    return_to TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

ALTER TABLE games ADD COLUMN IF NOT EXISTS mode TEXT NOT NULL DEFAULT 'solo' CHECK (mode IN ('solo', 'online'));
-- Existing saves are generation zero. New campaigns start with a clean list.
ALTER TABLE games ADD COLUMN IF NOT EXISTS generation INTEGER NOT NULL DEFAULT 0;
ALTER TABLE games ALTER COLUMN generation SET DEFAULT 1;
ALTER TABLE games ADD COLUMN IF NOT EXISTS last_seen TIMESTAMPTZ NOT NULL DEFAULT now();
CREATE INDEX IF NOT EXISTS games_realtime_mode_idx ON games (mode, owner) WHERE generation = 1;
CREATE UNIQUE INDEX IF NOT EXISTS games_account_online_idx ON games (owner)
    WHERE generation = 1 AND mode = 'online' AND owner LIKE 'account:%';

CREATE TABLE IF NOT EXISTS world_clock (
    singleton BOOLEAN PRIMARY KEY DEFAULT true CHECK (singleton),
    tick BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS world_offers (
    id UUID PRIMARY KEY,
    owner TEXT NOT NULL,
    game_id UUID NOT NULL,
    window_id BIGINT NOT NULL,
    target_owner TEXT NOT NULL,
    target_id UUID NOT NULL,
    target_name TEXT NOT NULL,
    market TEXT NOT NULL,
    bot BOOLEAN NOT NULL,
    FOREIGN KEY (owner, game_id) REFERENCES games (owner, id) ON DELETE CASCADE,
    UNIQUE (owner, game_id, window_id, target_id)
);
CREATE INDEX IF NOT EXISTS world_offers_owner_idx ON world_offers (owner, game_id, window_id);

CREATE TABLE IF NOT EXISTS world_operations (
    id UUID PRIMARY KEY,
    owner TEXT NOT NULL,
    game_id UUID NOT NULL,
    request_id UUID NOT NULL,
    fingerprint TEXT NOT NULL,
    window_id BIGINT NOT NULL,
    target_owner TEXT NOT NULL,
    target_id UUID NOT NULL,
    target_name TEXT NOT NULL,
    start_tick BIGINT NOT NULL,
    end_tick BIGINT NOT NULL,
    synthetic_rps INTEGER NOT NULL,
    price DOUBLE PRECISION NOT NULL,
    refunded BOOLEAN NOT NULL DEFAULT false,
    UNIQUE (owner, game_id, request_id),
    UNIQUE (owner, game_id, window_id)
);
CREATE INDEX IF NOT EXISTS world_operations_target_idx ON world_operations (target_owner, target_id, start_tick);

CREATE TABLE IF NOT EXISTS auth_rate_limits (
    bucket TEXT PRIMARY KEY,
    requests INTEGER NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS world_market_holds (
    market TEXT NOT NULL,
    release_tick BIGINT NOT NULL,
    population DOUBLE PRECISION NOT NULL CHECK (population >= 0),
    PRIMARY KEY (market, release_tick)
);
