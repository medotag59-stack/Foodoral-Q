CREATE TABLE IF NOT EXISTS foodoralq_orders (
    order_id TEXT PRIMARY KEY,
    position BIGINT NOT NULL,
    order_data JSONB NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS foodoralq_orders_web_submission_id_uq
    ON foodoralq_orders ((order_data ->> 'web_submission_id'))
    WHERE order_data ? 'web_submission_id';

CREATE UNIQUE INDEX IF NOT EXISTS foodoralq_orders_web_tracking_token_uq
    ON foodoralq_orders ((order_data ->> 'web_tracking_token'))
    WHERE order_data ? 'web_tracking_token';

CREATE TABLE IF NOT EXISTS foodoralq_web_order_submissions (
    submission_id TEXT PRIMARY KEY,
    payload_json JSONB,
    status TEXT NOT NULL,
    order_id TEXT,
    tracking_token TEXT,
    error_code TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    next_attempt_at DOUBLE PRECISION NOT NULL DEFAULT 0,
    admin_notified BOOLEAN NOT NULL DEFAULT FALSE,
    manager_notified BOOLEAN NOT NULL DEFAULT FALSE,
    notification_attempts INTEGER NOT NULL DEFAULT 0,
    notification_after DOUBLE PRECISION NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS foodoralq_web_order_pending_idx
    ON foodoralq_web_order_submissions (created_at)
    WHERE status IN ('pending', 'processing');

CREATE INDEX IF NOT EXISTS foodoralq_web_order_notifications_idx
    ON foodoralq_web_order_submissions (notification_after, updated_at)
    WHERE status = 'accepted'
      AND (admin_notified = FALSE OR manager_notified = FALSE);

CREATE TABLE IF NOT EXISTS foodoralq_web_login_codes (
    challenge_hash TEXT PRIMARY KEY,
    telegram_user_id BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS foodoralq_web_login_codes_user_recent_idx
    ON foodoralq_web_login_codes (telegram_user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS foodoralq_web_customers (
    customer_id UUID PRIMARY KEY,
    profile JSONB NOT NULL DEFAULT '{}'::jsonb,
    favorites JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS foodoralq_web_admin_audit (
    audit_id BIGSERIAL PRIMARY KEY,
    actor_id BIGINT NOT NULL,
    actor_role TEXT NOT NULL CHECK (actor_role IN ('admin', 'manager')),
    action TEXT NOT NULL,
    target_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS foodoralq_web_admin_audit_recent_idx
    ON foodoralq_web_admin_audit (created_at DESC);

CREATE TABLE IF NOT EXISTS foodoralq_web_notification_outbox (
    notification_id BIGSERIAL PRIMARY KEY,
    order_id TEXT NOT NULL,
    telegram_user_id BIGINT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('preparing', 'ready', 'completed', 'cancelled')
    ),
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    next_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered_at TIMESTAMPTZ,
    UNIQUE (order_id, telegram_user_id, status)
);

CREATE INDEX IF NOT EXISTS foodoralq_web_notification_outbox_pending_idx
    ON foodoralq_web_notification_outbox (next_attempt_at, notification_id)
    WHERE delivered_at IS NULL;

CREATE INDEX IF NOT EXISTS foodoralq_orders_web_customer_idx
    ON foodoralq_orders ((order_data ->> 'web_customer_id'))
    WHERE order_data ? 'web_customer_id';