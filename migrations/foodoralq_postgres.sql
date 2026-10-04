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