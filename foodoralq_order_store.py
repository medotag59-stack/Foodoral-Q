from psycopg.types.json import Jsonb

from foodoralq_db import connect_database


ORDER_STATUSES = frozenset(
    {"new", "preparing", "ready", "completed", "cancelled"}
)
ALLOWED_STATUS_TRANSITIONS = {
    "new": frozenset({"preparing", "cancelled"}),
    "preparing": frozenset({"ready", "cancelled"}),
    "ready": frozenset({"completed", "cancelled"}),
    "completed": frozenset(),
    "cancelled": frozenset(),
}


class InvalidOrderStatusTransition(ValueError):
    def __init__(self, current_status, requested_status):
        self.current_status = current_status
        self.requested_status = requested_status
        self.already_applied = current_status == requested_status
        super().__init__(
            f"cannot change order status from {current_status} "
            f"to {requested_status}"
        )


def initialize_order_store():
    with connect_database() as connection:
        connection.execute("SELECT 1 FROM foodoralq_orders LIMIT 0")


def load_orders():
    with connect_database() as connection:
        rows = connection.execute(
            """
            SELECT order_data
            FROM foodoralq_orders
            ORDER BY position, order_id
            """
        ).fetchall()
    return [row["order_data"] for row in rows]


def save_orders(orders):
    if not isinstance(orders, list):
        raise ValueError("orders must be a list")

    prepared = []
    seen_ids = set()
    for position, order in enumerate(orders):
        if not isinstance(order, dict) or order.get("id") is None:
            raise ValueError("every order must have an id")
        order_id = str(order["id"])
        if order_id in seen_ids:
            raise ValueError("duplicate order id")
        seen_ids.add(order_id)
        prepared.append((order_id, position, Jsonb(order)))

    # Orders are append/update-only in the current bot; snapshots never delete history.
    if not prepared:
        return

    with connect_database() as connection:
        with connection.transaction():
            for order_id, position, order_data in prepared:
                connection.execute(
                    """
                    INSERT INTO foodoralq_orders (order_id, position, order_data)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (order_id) DO UPDATE
                    SET position = EXCLUDED.position,
                        order_data = EXCLUDED.order_data
                    """,
                    (order_id, position, order_data),
                )


def find_web_order(submission_id):
    with connect_database() as connection:
        row = connection.execute(
            """
            SELECT order_data
            FROM foodoralq_orders
            WHERE order_data ->> 'web_submission_id' = %s
            """,
            (submission_id,),
        ).fetchone()
    return row["order_data"] if row else None


def load_customer_orders(customer_id, limit=100):
    with connect_database() as connection:
        rows = connection.execute(
            """
            SELECT order_data
            FROM foodoralq_orders
            WHERE order_data ->> 'web_customer_id' = %s
            ORDER BY position DESC, order_id DESC
            LIMIT %s
            """,
            (str(customer_id), int(limit)),
        ).fetchall()
    result = []
    for row in rows:
        order = row["order_data"]
        result.append(
            {
                "id": str(order.get("id", "")),
                "restaurant_id": str(order.get("restaurant_id", "")),
                "restaurant_name": str(order.get("restaurant_name", "")),
                "status": str(order.get("status", "new")),
                "total": order.get("total", 0),
                "items": order.get("items", []),
                "tracking_token": order.get("web_tracking_token"),
            }
        )
    return result


def update_order_status(
    order_id, status, restaurant_id=None, queue_notification=True
):
    requested_status = str(status)
    restaurant_filter = str(restaurant_id) if restaurant_id is not None else None
    with connect_database() as connection:
        with connection.transaction():
            if restaurant_filter is None:
                current_row = connection.execute(
                    """
                    SELECT order_data
                    FROM foodoralq_orders
                    WHERE order_id = %s
                    FOR UPDATE
                    """,
                    (str(order_id),),
                ).fetchone()
            else:
                current_row = connection.execute(
                    """
                    SELECT order_data
                    FROM foodoralq_orders
                    WHERE order_id = %s
                      AND order_data ->> 'restaurant_id' = %s
                    FOR UPDATE
                    """,
                    (str(order_id), restaurant_filter),
                ).fetchone()
            if not current_row:
                return None

            current_order = current_row["order_data"]
            current_status = str(current_order.get("status") or "new")
            if requested_status not in ORDER_STATUSES or requested_status not in (
                ALLOWED_STATUS_TRANSITIONS.get(current_status, frozenset())
            ):
                raise InvalidOrderStatusTransition(
                    current_status, requested_status
                )

            if restaurant_filter is None:
                row = connection.execute(
                    """
                    UPDATE foodoralq_orders
                    SET order_data = jsonb_set(
                        order_data, '{status}', to_jsonb(%s::text), true
                    )
                    WHERE order_id = %s
                    RETURNING order_data
                    """,
                    (requested_status, str(order_id)),
                ).fetchone()
            else:
                row = connection.execute(
                    """
                    UPDATE foodoralq_orders
                    SET order_data = jsonb_set(
                        order_data, '{status}', to_jsonb(%s::text), true
                    )
                    WHERE order_id = %s
                      AND order_data ->> 'restaurant_id' = %s
                    RETURNING order_data
                    """,
                    (requested_status, str(order_id), restaurant_filter),
                ).fetchone()
            if not row:
                return None
            order = row["order_data"]
            user_id = order.get("user_id")
            if (
                queue_notification
                and user_id
                and requested_status
                in {"preparing", "ready", "completed", "cancelled"}
            ):
                connection.execute(
                    """
                    INSERT INTO foodoralq_web_notification_outbox
                        (order_id, telegram_user_id, status)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (order_id, telegram_user_id, status) DO NOTHING
                    """,
                    (str(order_id), int(user_id), requested_status),
                )
            return order


def claim_web_status_notifications(limit=10):
    with connect_database() as connection:
        with connection.transaction():
            rows = connection.execute(
                """
                WITH pending AS (
                    SELECT notification_id
                    FROM foodoralq_web_notification_outbox
                    WHERE delivered_at IS NULL AND next_attempt_at <= now()
                    ORDER BY notification_id
                    FOR UPDATE SKIP LOCKED
                    LIMIT %s
                )
                UPDATE foodoralq_web_notification_outbox AS notification
                SET attempts = attempts + 1,
                    next_attempt_at = now() + interval '30 seconds'
                FROM pending
                WHERE notification.notification_id = pending.notification_id
                RETURNING notification.notification_id,
                          notification.order_id,
                          notification.telegram_user_id,
                          notification.status
                """,
                (int(limit),),
            ).fetchall()
    return rows


def web_status_notification_outbox_available():
    with connect_database() as connection:
        row = connection.execute(
            "SELECT to_regclass('public.foodoralq_web_notification_outbox') AS table_name"
        ).fetchone()
    return bool(row and row["table_name"])


def mark_web_status_notification_delivered(notification_id):
    with connect_database() as connection:
        connection.execute(
            """
            UPDATE foodoralq_web_notification_outbox
            SET delivered_at = now()
            WHERE notification_id = %s AND delivered_at IS NULL
            """,
            (int(notification_id),),
        )