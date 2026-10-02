import json
import os
import sqlite3
import time
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_QUEUE_PATH = PROJECT_DIR / ".foodoralq_web_order_queue.sqlite3"


def queue_path():
    return Path(os.environ.get("FOODORALQ_ORDER_QUEUE_DB", DEFAULT_QUEUE_PATH))


def _connect():
    path = queue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    os.chmod(path, 0o600)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 10000")
    connection.execute("PRAGMA secure_delete = ON")
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS web_order_submissions (
            submission_id TEXT PRIMARY KEY,
            payload_json TEXT,
            status TEXT NOT NULL,
            order_id TEXT,
            tracking_token TEXT,
            error_code TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL,
            next_attempt_at REAL NOT NULL DEFAULT 0,
            admin_notified INTEGER NOT NULL DEFAULT 0,
            manager_notified INTEGER NOT NULL DEFAULT 0,
            notification_attempts INTEGER NOT NULL DEFAULT 0,
            notification_after REAL NOT NULL DEFAULT 0
        )
        """
    )
    return connection


def initialize_order_queue():
    connection = _connect()
    connection.close()


def enqueue_order(submission_id, payload):
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    now = time.time()
    connection = _connect()
    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT OR IGNORE INTO web_order_submissions
                    (submission_id, payload_json, status, created_at, updated_at)
                VALUES (?, ?, 'pending', ?, ?)
                """,
                (submission_id, encoded, now, now),
            )
            row = connection.execute(
                "SELECT * FROM web_order_submissions WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
            return dict(row), cursor.rowcount == 0
    finally:
        connection.close()


def claim_next_order(stale_after_seconds=300):
    now = time.time()
    connection = _connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            UPDATE web_order_submissions
            SET status = 'pending', updated_at = ?
            WHERE status = 'processing' AND updated_at < ?
            """,
            (now, now - stale_after_seconds),
        )
        row = connection.execute(
            """
            SELECT * FROM web_order_submissions
            WHERE status = 'pending' AND next_attempt_at <= ?
              AND payload_json IS NOT NULL
            ORDER BY created_at
            LIMIT 1
            """,
            (now,),
        ).fetchone()
        if row is None:
            connection.commit()
            return None

        connection.execute(
            """
            UPDATE web_order_submissions
            SET status = 'processing', updated_at = ?
            WHERE submission_id = ?
            """,
            (now, row["submission_id"]),
        )
        connection.commit()
        result = dict(row)
        result["payload"] = json.loads(result.pop("payload_json"))
        return result
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def get_order_submission(submission_id):
    connection = _connect()
    try:
        row = connection.execute(
            """
            SELECT submission_id, status, order_id, tracking_token, error_code
            FROM web_order_submissions
            WHERE submission_id = ?
            """,
            (submission_id,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        connection.close()


def accept_order_submission(submission_id, order_id, tracking_token):
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """
                UPDATE web_order_submissions
                SET payload_json = NULL, status = 'accepted',
                    order_id = ?, tracking_token = ?, error_code = NULL,
                    updated_at = ?, admin_notified = 0, manager_notified = 0,
                    notification_after = 0
                WHERE submission_id = ?
                """,
                (str(order_id), tracking_token, time.time(), submission_id),
            )
    finally:
        connection.close()


def reject_order_submission(submission_id, error_code):
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """
                UPDATE web_order_submissions
                SET payload_json = NULL, status = 'rejected',
                    error_code = ?, updated_at = ?
                WHERE submission_id = ?
                """,
                (error_code, time.time(), submission_id),
            )
    finally:
        connection.close()


def retry_order_submission(submission_id, max_attempts=6):
    connection = _connect()
    try:
        with connection:
            row = connection.execute(
                "SELECT attempts FROM web_order_submissions WHERE submission_id = ?",
                (submission_id,),
            ).fetchone()
            if row is None:
                return
            attempts = int(row["attempts"]) + 1
            if attempts >= max_attempts:
                connection.execute(
                    """
                    UPDATE web_order_submissions
                    SET payload_json = NULL, status = 'rejected',
                        error_code = 'processing_failed', attempts = ?,
                        updated_at = ?
                    WHERE submission_id = ?
                    """,
                    (attempts, time.time(), submission_id),
                )
            else:
                delay = min(60, 2 ** attempts)
                connection.execute(
                    """
                    UPDATE web_order_submissions
                    SET status = 'pending', attempts = ?, updated_at = ?,
                        next_attempt_at = ?
                    WHERE submission_id = ?
                    """,
                    (attempts, time.time(), time.time() + delay, submission_id),
                )
    finally:
        connection.close()


def pending_order_notifications(limit=20):
    connection = _connect()
    try:
        rows = connection.execute(
            """
            SELECT submission_id, order_id, admin_notified, manager_notified,
                   notification_attempts
            FROM web_order_submissions
            WHERE status = 'accepted'
              AND (admin_notified = 0 OR manager_notified = 0)
              AND notification_after <= ?
            ORDER BY updated_at
            LIMIT ?
            """,
            (time.time(), limit),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        connection.close()


def mark_order_notification_sent(submission_id, recipient):
    column = {
        "admin": "admin_notified",
        "manager": "manager_notified",
    }.get(recipient)
    if column is None:
        raise ValueError("unsupported notification recipient")
    connection = _connect()
    try:
        with connection:
            connection.execute(
                f"""
                UPDATE web_order_submissions
                SET {column} = 1, updated_at = ?
                WHERE submission_id = ?
                """,
                (time.time(), submission_id),
            )
    finally:
        connection.close()


def delay_order_notifications(submission_id):
    connection = _connect()
    try:
        with connection:
            row = connection.execute(
                """
                SELECT notification_attempts
                FROM web_order_submissions
                WHERE submission_id = ?
                """,
                (submission_id,),
            ).fetchone()
            if row is None:
                return
            attempts = int(row["notification_attempts"]) + 1
            delay = min(300, 5 * (2 ** min(attempts, 6)))
            connection.execute(
                """
                UPDATE web_order_submissions
                SET notification_attempts = ?, notification_after = ?,
                    updated_at = ?
                WHERE submission_id = ?
                """,
                (attempts, time.time() + delay, time.time(), submission_id),
            )
    finally:
        connection.close()