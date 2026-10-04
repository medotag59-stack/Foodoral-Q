from psycopg.types.json import Jsonb

from foodoralq_db import connect_database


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