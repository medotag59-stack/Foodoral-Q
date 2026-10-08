import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid
from pathlib import Path

from psycopg.types.json import Jsonb

from foodoralq_db import connect_database
from foodoralq_order_store import load_customer_orders


PROJECT_DIR = Path(__file__).resolve().parent
RESTAURANTS_PATH = PROJECT_DIR / "restaurants.json"
LOGIN_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
LOGIN_CODE_PATTERN = re.compile(r"^[ABCDEFGHJKLMNPQRSTUVWXYZ23456789]{10}$")
ADMIN_SESSION_SECONDS = 12 * 60 * 60
CUSTOMER_SESSION_SECONDS = 365 * 24 * 60 * 60


def _session_key():
    value = os.environ.get("SESSION_SECRET")
    if not value:
        raise RuntimeError("SESSION_SECRET is not configured")
    return value.encode("utf-8")


def _encode_signed_payload(payload, purpose):
    encoded = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    ).rstrip(b"=")
    signature = hmac.new(
        _session_key(), purpose.encode("ascii") + b"." + encoded, hashlib.sha256
    ).digest()
    return encoded.decode("ascii") + "." + base64.urlsafe_b64encode(
        signature
    ).rstrip(b"=").decode("ascii")


def _decode_signed_payload(token, purpose):
    try:
        encoded, supplied_signature = token.split(".", 1)
        signature = base64.urlsafe_b64decode(
            supplied_signature + "=" * (-len(supplied_signature) % 4)
        )
        expected = hmac.new(
            _session_key(),
            purpose.encode("ascii") + b"." + encoded.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(signature, expected):
            return None
        raw = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        payload = json.loads(raw.decode("utf-8"))
        if not isinstance(payload, dict) or int(payload.get("exp", 0)) <= int(time.time()):
            return None
        return payload
    except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def create_admin_session(telegram_user_id):
    now = int(time.time())
    return _encode_signed_payload(
        {"uid": int(telegram_user_id), "iat": now, "exp": now + ADMIN_SESSION_SECONDS},
        "foodoralq-admin-session-v1",
    )


def verify_admin_session(token):
    payload = _decode_signed_payload(token, "foodoralq-admin-session-v1")
    if not payload:
        return None
    try:
        return int(payload["uid"])
    except (KeyError, TypeError, ValueError):
        return None


def create_customer_session(customer_id):
    customer_id = str(uuid.UUID(str(customer_id)))
    now = int(time.time())
    return _encode_signed_payload(
        {"cid": customer_id, "iat": now, "exp": now + CUSTOMER_SESSION_SECONDS},
        "foodoralq-customer-session-v1",
    )


def verify_customer_session(token):
    payload = _decode_signed_payload(token, "foodoralq-customer-session-v1")
    if not payload:
        return None
    try:
        return str(uuid.UUID(str(payload["cid"])))
    except (KeyError, TypeError, ValueError):
        return None


def issue_web_login_code(telegram_user_id):
    telegram_user_id = int(telegram_user_id)
    with connect_database() as connection:
        with connection.transaction():
            recent = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM foodoralq_web_login_codes
                WHERE telegram_user_id = %s
                  AND created_at > now() - interval '15 minutes'
                """,
                (telegram_user_id,),
            ).fetchone()["count"]
            if recent >= 3:
                return None
            connection.execute(
                """
                UPDATE foodoralq_web_login_codes
                SET consumed_at = now()
                WHERE telegram_user_id = %s AND consumed_at IS NULL
                """,
                (telegram_user_id,),
            )
            connection.execute(
                "DELETE FROM foodoralq_web_login_codes WHERE created_at < now() - interval '2 days'"
            )
            for _ in range(4):
                code = "".join(
                    secrets.choice(LOGIN_CODE_ALPHABET) for _ in range(10)
                )
                digest = hashlib.sha256(code.encode("ascii")).hexdigest()
                result = connection.execute(
                    """
                    INSERT INTO foodoralq_web_login_codes
                        (challenge_hash, telegram_user_id, expires_at)
                    VALUES (%s, %s, now() + interval '5 minutes')
                    ON CONFLICT (challenge_hash) DO NOTHING
                    RETURNING challenge_hash
                    """,
                    (digest, telegram_user_id),
                ).fetchone()
                if result:
                    return f"{code[:5]}-{code[5:]}"
    raise RuntimeError("could not create a unique web login code")


def redeem_web_login_code(code):
    if not isinstance(code, str):
        return None
    normalized = code.replace("-", "").replace(" ", "").upper()
    if not LOGIN_CODE_PATTERN.fullmatch(normalized):
        return None
    digest = hashlib.sha256(normalized.encode("ascii")).hexdigest()
    with connect_database() as connection:
        with connection.transaction():
            row = connection.execute(
                """
                SELECT telegram_user_id
                FROM foodoralq_web_login_codes
                WHERE challenge_hash = %s
                  AND consumed_at IS NULL
                  AND expires_at > now()
                FOR UPDATE
                """,
                (digest,),
            ).fetchone()
            if not row:
                return None
            connection.execute(
                """
                UPDATE foodoralq_web_login_codes
                SET consumed_at = now()
                WHERE challenge_hash = %s AND consumed_at IS NULL
                """,
                (digest,),
            )
            return int(row["telegram_user_id"])


def _clean_customer_id(customer_id):
    return str(uuid.UUID(str(customer_id)))


def get_customer_data(customer_id):
    customer_id = _clean_customer_id(customer_id)
    with connect_database() as connection:
        connection.execute(
            """
            INSERT INTO foodoralq_web_customers (customer_id)
            VALUES (%s::uuid)
            ON CONFLICT (customer_id) DO NOTHING
            """,
            (customer_id,),
        )
        row = connection.execute(
            """
            SELECT profile, favorites
            FROM foodoralq_web_customers
            WHERE customer_id = %s::uuid
            """,
            (customer_id,),
        ).fetchone()
    return {
        "profile": row["profile"] if row else {},
        "favorites": row["favorites"] if row else [],
        "orders": load_customer_orders(customer_id),
    }


def save_customer_data(customer_id, profile, favorites):
    customer_id = _clean_customer_id(customer_id)
    with connect_database() as connection:
        connection.execute(
            """
            INSERT INTO foodoralq_web_customers
                (customer_id, profile, favorites, updated_at)
            VALUES (%s::uuid, %s, %s, now())
            ON CONFLICT (customer_id) DO UPDATE
            SET profile = EXCLUDED.profile,
                favorites = EXCLUDED.favorites,
                updated_at = now()
            """,
            (customer_id, Jsonb(profile), Jsonb(favorites)),
        )


def record_admin_audit(actor_id, actor_role, action, target_type, target_id, details=None):
    with connect_database() as connection:
        connection.execute(
            """
            INSERT INTO foodoralq_web_admin_audit
                (actor_id, actor_role, action, target_type, target_id, details)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                int(actor_id),
                str(actor_role),
                str(action)[:80],
                str(target_type)[:80],
                str(target_id)[:160],
                Jsonb(details or {}),
            ),
        )


def resolve_web_principal(telegram_user_id):
    try:
        telegram_user_id = int(telegram_user_id)
        from config import ADMIN_ID

        if telegram_user_id == int(ADMIN_ID):
            return {"role": "admin", "restaurant_id": None}
    except (ImportError, TypeError, ValueError):
        return None

    try:
        restaurants = json.loads(RESTAURANTS_PATH.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(restaurants, list):
        return None
    matches = [
        str(restaurant.get("id"))
        for restaurant in restaurants
        if isinstance(restaurant, dict)
        and str(restaurant.get("manager_id") or "").strip() == str(telegram_user_id)
    ]
    if len(matches) != 1:
        return None
    return {"role": "manager", "restaurant_id": matches[0]}
