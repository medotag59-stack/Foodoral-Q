import os

import psycopg
from psycopg.rows import dict_row


BOT_POLLING_LOCK_KEY = 741205913081


def connect_database():
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise RuntimeError("DATABASE_URL is not configured")
    return psycopg.connect(
        database_url,
        connect_timeout=10,
        row_factory=dict_row,
    )


def acquire_bot_polling_lock():
    connection = connect_database()
    try:
        result = connection.execute(
            "SELECT pg_try_advisory_lock(%s) AS acquired",
            (BOT_POLLING_LOCK_KEY,),
        ).fetchone()
        connection.commit()
        if not result["acquired"]:
            connection.close()
            return None
        return connection
    except Exception:
        connection.close()
        raise


def bot_polling_lock_held():
    connection = connect_database()
    try:
        result = connection.execute(
            "SELECT pg_try_advisory_lock(%s) AS acquired",
            (BOT_POLLING_LOCK_KEY,),
        ).fetchone()
        acquired_here = bool(result["acquired"])
        if acquired_here:
            connection.execute(
                "SELECT pg_advisory_unlock(%s)",
                (BOT_POLLING_LOCK_KEY,),
            )
        connection.commit()
        return not acquired_here
    finally:
        connection.close()


def release_bot_polling_lock(connection):
    if connection is None:
        return
    try:
        connection.close()
    finally:
        if not connection.closed:
            connection.close()