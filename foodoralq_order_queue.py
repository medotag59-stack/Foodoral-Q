import time

from psycopg.types.json import Jsonb

from foodoralq_db import connect_database


def initialize_order_queue():
    # Schema is managed by migrations/foodoralq_postgres.sql, not startup DDL.
    with connect_database() as connection:
        connection.execute(
            "SELECT 1 FROM foodoralq_web_order_submissions LIMIT 0"
        )


def enqueue_order(submission_id, payload):
    now = time.time()
    with connect_database() as connection:
        with connection.transaction():
            row = connection.execute(
                """
                INSERT INTO foodoralq_web_order_submissions
                    (submission_id, payload_json, status, created_at, updated_at)
                VALUES (%s, %s, 'pending', %s, %s)
                ON CONFLICT (submission_id) DO NOTHING
                RETURNING *
                """,
                (submission_id, Jsonb(payload), now, now),
            ).fetchone()
            was_duplicate = row is None
            if was_duplicate:
                row = connection.execute(
                    """
                    SELECT *
                    FROM foodoralq_web_order_submissions
                    WHERE submission_id = %s
                    """,
                    (submission_id,),
                ).fetchone()
            if row is None:
                raise RuntimeError("order submission was not persisted")
            return dict(row), was_duplicate


def claim_next_order(stale_after_seconds=300):
    now = time.time()
    with connect_database() as connection:
        with connection.transaction():
            connection.execute(
                """
                UPDATE foodoralq_web_order_submissions
                SET status = 'pending', updated_at = %s
                WHERE status = 'processing' AND updated_at < %s
                """,
                (now, now - stale_after_seconds),
            )
            row = connection.execute(
                """
                SELECT submission_id
                FROM foodoralq_web_order_submissions
                WHERE status = 'pending'
                  AND next_attempt_at <= %s
                  AND payload_json IS NOT NULL
                ORDER BY created_at
                LIMIT 1
                FOR UPDATE SKIP LOCKED
                """,
                (now,),
            ).fetchone()
            if row is None:
                return None

            claimed = connection.execute(
                """
                UPDATE foodoralq_web_order_submissions
                SET status = 'processing', updated_at = %s
                WHERE submission_id = %s
                RETURNING *
                """,
                (now, row["submission_id"]),
            ).fetchone()

    result = dict(claimed)
    result["payload"] = result.pop("payload_json")
    return result


def get_order_submission(submission_id):
    with connect_database() as connection:
        row = connection.execute(
            """
            SELECT submission_id, status, order_id, tracking_token, error_code
            FROM foodoralq_web_order_submissions
            WHERE submission_id = %s
            """,
            (submission_id,),
        ).fetchone()
    return dict(row) if row else None


def accept_order_submission(submission_id, order_id, tracking_token):
    with connect_database() as connection:
        connection.execute(
            """
            UPDATE foodoralq_web_order_submissions
            SET payload_json = NULL, status = 'accepted',
                order_id = %s, tracking_token = %s, error_code = NULL,
                updated_at = %s, admin_notified = FALSE,
                manager_notified = FALSE, notification_after = 0
            WHERE submission_id = %s
            """,
            (str(order_id), tracking_token, time.time(), submission_id),
        )


def reject_order_submission(submission_id, error_code):
    with connect_database() as connection:
        connection.execute(
            """
            UPDATE foodoralq_web_order_submissions
            SET payload_json = NULL, status = 'rejected',
                error_code = %s, updated_at = %s
            WHERE submission_id = %s
            """,
            (error_code, time.time(), submission_id),
        )


def retry_order_submission(submission_id, max_attempts=6):
    with connect_database() as connection:
        with connection.transaction():
            row = connection.execute(
                """
                SELECT attempts
                FROM foodoralq_web_order_submissions
                WHERE submission_id = %s
                FOR UPDATE
                """,
                (submission_id,),
            ).fetchone()
            if row is None:
                return

            attempts = int(row["attempts"]) + 1
            if attempts >= max_attempts:
                connection.execute(
                    """
                    UPDATE foodoralq_web_order_submissions
                    SET payload_json = NULL, status = 'rejected',
                        error_code = 'processing_failed', attempts = %s,
                        updated_at = %s
                    WHERE submission_id = %s
                    """,
                    (attempts, time.time(), submission_id),
                )
            else:
                delay = min(60, 2 ** attempts)
                connection.execute(
                    """
                    UPDATE foodoralq_web_order_submissions
                    SET status = 'pending', attempts = %s, updated_at = %s,
                        next_attempt_at = %s
                    WHERE submission_id = %s
                    """,
                    (attempts, time.time(), time.time() + delay, submission_id),
                )


def pending_order_notifications(limit=20):
    with connect_database() as connection:
        rows = connection.execute(
            """
            SELECT submission_id, order_id, admin_notified, manager_notified,
                   notification_attempts
            FROM foodoralq_web_order_submissions
            WHERE status = 'accepted'
              AND (admin_notified = FALSE OR manager_notified = FALSE)
              AND notification_after <= %s
            ORDER BY updated_at
            LIMIT %s
            """,
            (time.time(), limit),
        ).fetchall()
    return [dict(row) for row in rows]


def mark_order_notification_sent(submission_id, recipient):
    column = {
        "admin": "admin_notified",
        "manager": "manager_notified",
    }.get(recipient)
    if column is None:
        raise ValueError("unsupported notification recipient")

    with connect_database() as connection:
        connection.execute(
            f"""
            UPDATE foodoralq_web_order_submissions
            SET {column} = TRUE, updated_at = %s
            WHERE submission_id = %s
            """,
            (time.time(), submission_id),
        )


def delay_order_notifications(submission_id):
    with connect_database() as connection:
        with connection.transaction():
            row = connection.execute(
                """
                SELECT notification_attempts
                FROM foodoralq_web_order_submissions
                WHERE submission_id = %s
                FOR UPDATE
                """,
                (submission_id,),
            ).fetchone()
            if row is None:
                return

            attempts = int(row["notification_attempts"]) + 1
            delay = min(300, 5 * (2 ** min(attempts, 6)))
            connection.execute(
                """
                UPDATE foodoralq_web_order_submissions
                SET notification_attempts = %s, notification_after = %s,
                    updated_at = %s
                WHERE submission_id = %s
                """,
                (attempts, time.time() + delay, time.time(), submission_id),
            )