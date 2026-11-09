import json
import math
import os
import re
import secrets
import unicodedata
import uuid
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from foodoralq_catalog_store import update_json_file
from foodoralq_db import bot_polling_lock_held, connect_database
from foodoralq_order_queue import (
    enqueue_order,
    get_order_submission,
    initialize_order_queue,
)
from foodoralq_order_store import (
    ALLOWED_STATUS_TRANSITIONS,
    ORDER_STATUSES,
    load_orders,
    update_order_status,
)
from foodoralq_web_accounts import (
    create_admin_session,
    create_customer_session,
    get_customer_data,
    record_admin_audit,
    redeem_web_login_code,
    resolve_web_principal,
    save_customer_data,
    verify_admin_session,
    verify_customer_session,
)


PROJECT_DIR = Path(__file__).resolve().parent
WEB_DIR = PROJECT_DIR / "foodoralq-app"
RESTAURANTS_PATH = PROJECT_DIR / "restaurants.json"
MENUS_PATH = PROJECT_DIR / "restaurant_menus.json"
PRODUCTS_PATH = PROJECT_DIR / "products.json"
RESTAURANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
SUBMISSION_ID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)
TRACKING_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{40,64}$")
MAX_ORDER_BODY_BYTES = 16 * 1024
MAX_ORDER_LINES = 20
MAX_LINE_QUANTITY = 99
MAX_ORDER_QUANTITY = 200
MAX_CUSTOMER_NAME_LENGTH = 120
MAX_ADDRESS_LENGTH = 500
MAX_NOTES_LENGTH = 1000
MAX_MANAGEMENT_BODY_BYTES = 64 * 1024
ADMIN_COOKIE_NAME = "foodoralq_web_admin"
CUSTOMER_COOKIE_NAME = "foodoralq_customer"
class CatalogReadError(Exception):
    pass


class OrderRequestError(Exception):
    def __init__(self, code, status=400):
        super().__init__(code)
        self.code = code
        self.status = status


def read_catalog_file(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise CatalogReadError from exc


def load_restaurants():
    raw = read_catalog_file(RESTAURANTS_PATH)
    if not isinstance(raw, list):
        raise CatalogReadError

    restaurants = []
    for item in raw:
        if not isinstance(item, dict):
            raise CatalogReadError
        restaurant_id = str(item.get("id", "")).strip()
        name = str(item.get("name", "")).strip()
        if not restaurant_id or not name:
            raise CatalogReadError

        restaurants.append(
            {
                "id": restaurant_id,
                "name": name,
                "available": bool(item.get("available", True)),
            }
        )
    return restaurants


def load_restaurant_menu(restaurant_id):
    restaurant = next(
        (
            item
            for item in load_restaurants()
            if item["id"] == restaurant_id and item["available"]
        ),
        None,
    )
    if restaurant is None:
        return None

    # Ø§ÙÙÙÙÙ Ø§ÙÙØ³ØªÙÙ ÙÙÙ ÙØ·Ø¹Ù ÙÙ Ø§ÙÙØµØ¯Ø± Ø§ÙØ£Ø³Ø§Ø³Ù.
    # Ø¥Ø°Ø§ ÙØ§Ù restaurant_menus.json ØºÙØ± ÙÙØ¬ÙØ¯ Ø£Ù ÙØ§ ÙØ­ØªÙÙ Ø§ÙÙØ·Ø¹ÙØ
    # ÙØ³ØªØ®Ø¯Ù products.json Ø§ÙØ­Ø§ÙÙ ÙØ®Ø·Ø© Ø§Ø­ØªÙØ§Ø·ÙØ© Ø­ØªÙ ÙØ§ ØªØªØ¹Ø·Ù ÙØ§Ø¬ÙØ© Ø§ÙØ·ÙØ¨.
    raw = None
    if MENUS_PATH.exists():
        try:
            raw = read_catalog_file(MENUS_PATH)
        except CatalogReadError:
            raw = None

    record = raw.get(restaurant_id) if isinstance(raw, dict) else None
    categories = record.get("categories") if isinstance(record, dict) else None

    if not isinstance(categories, dict):
        if not PRODUCTS_PATH.exists():
            raise CatalogReadError
        legacy = read_catalog_file(PRODUCTS_PATH)
        if not isinstance(legacy, dict):
            raise CatalogReadError
        categories = legacy

    menu_categories = []
    for category_name, items in categories.items():
        if not isinstance(items, dict):
            raise CatalogReadError

        products = []
        for product_name, info in items.items():
            if isinstance(info, dict):
                raw_price = info.get("price")
                available = bool(info.get("available", True))
            else:
                raw_price = info
                available = True

            try:
                price = int(raw_price)
            except (TypeError, ValueError) as exc:
                raise CatalogReadError from exc

            products.append(
                {
                    "name": str(product_name),
                    "price": price,
                    "available": available,
                }
            )

        menu_categories.append(
            {"name": str(category_name), "products": products}
        )

    return {"restaurant": restaurant, "categories": menu_categories}


def normalize_phone(value):
    if not isinstance(value, str) or len(value) > 32:
        raise OrderRequestError("invalid_phone")

    digits = []
    has_plus = False
    for character in value.strip():
        if character == "+" and not digits and not has_plus:
            has_plus = True
            continue
        if character in " -().":
            continue
        try:
            digits.append(str(unicodedata.decimal(character)))
        except (TypeError, ValueError):
            raise OrderRequestError("invalid_phone") from None

    if not 8 <= len(digits) <= 15:
        raise OrderRequestError("invalid_phone")
    return ("+" if has_plus else "") + "".join(digits)


def normalize_location(value):
    if not isinstance(value, dict):
        raise OrderRequestError("location_required")

    try:
        raw_latitude = value.get("lat")
        raw_longitude = value.get("lon")
        if isinstance(raw_latitude, bool) or isinstance(raw_longitude, bool):
            raise ValueError
        latitude = float(raw_latitude)
        longitude = float(raw_longitude)
    except (TypeError, ValueError):
        raise OrderRequestError("invalid_location") from None

    if (
        not math.isfinite(latitude)
        or not math.isfinite(longitude)
        or not -90 <= latitude <= 90
        or not -180 <= longitude <= 180
    ):
        raise OrderRequestError("invalid_location")

    return {"lat": round(latitude, 6), "lon": round(longitude, 6)}


def normalize_order_text(value, max_length, error_code):
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > max_length:
        raise OrderRequestError(error_code)
    return value.strip()


def validate_web_order(payload):
    if not isinstance(payload, dict):
        raise OrderRequestError("invalid_payload")
    if payload.get("website"):
        raise OrderRequestError("invalid_payload")
    if payload.get("consent") is not True:
        raise OrderRequestError("consent_required")

    customer_name = normalize_order_text(
        payload.get("customer_name", payload.get("customerName")),
        MAX_CUSTOMER_NAME_LENGTH,
        "invalid_customer_name",
    )
    address = normalize_order_text(
        payload.get("address"),
        MAX_ADDRESS_LENGTH,
        "invalid_address",
    )
    notes = normalize_order_text(
        payload.get("notes"),
        MAX_NOTES_LENGTH,
        "invalid_notes",
    )
    delivery_method = payload.get("delivery_method", "delivery")
    if not isinstance(delivery_method, str) or delivery_method not in {
        "delivery",
        "pickup",
    }:
        raise OrderRequestError("invalid_delivery_method")
    payment_method = payload.get("payment_method", "cash")
    if not isinstance(payment_method, str) or payment_method != "cash":
        raise OrderRequestError("unsupported_payment_method")

    location_payload = payload.get("location")
    location = (
        None
        if delivery_method == "pickup" and location_payload is None
        else normalize_location(location_payload)
    )

    restaurant_id = str(payload.get("restaurant_id", "")).strip()
    if not RESTAURANT_ID_PATTERN.fullmatch(restaurant_id):
        raise OrderRequestError("invalid_restaurant", 404)

    restaurant = next(
        (
            item
            for item in load_restaurants()
            if item["id"] == restaurant_id and item["available"]
        ),
        None,
    )
    if restaurant is None:
        raise OrderRequestError("restaurant_unavailable", 409)

    menu = load_restaurant_menu(restaurant_id)
    if menu is None:
        raise OrderRequestError("restaurant_unavailable", 409)

    requested_items = payload.get("items")
    if not isinstance(requested_items, list) or not requested_items:
        raise OrderRequestError("empty_cart")
    if len(requested_items) > MAX_ORDER_LINES:
        raise OrderRequestError("too_many_items")

    catalog = {}
    for section in menu["categories"]:
        for product in section["products"]:
            key = (section["name"], product["name"])
            if key in catalog:
                raise CatalogReadError
            catalog[key] = product

    items = []
    seen = set()
    total_quantity = 0
    total = 0
    for requested in requested_items:
        if not isinstance(requested, dict):
            raise OrderRequestError("invalid_items")
        category = requested.get("category")
        name = requested.get("name")
        quantity = requested.get("qty")
        if not isinstance(category, str) or not isinstance(name, str):
            raise OrderRequestError("invalid_items")
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            raise OrderRequestError("invalid_quantity")
        if not 1 <= quantity <= MAX_LINE_QUANTITY:
            raise OrderRequestError("invalid_quantity")

        key = (category, name)
        if key in seen:
            raise OrderRequestError("duplicate_item")
        seen.add(key)

        product = catalog.get(key)
        if not product or not product["available"]:
            raise OrderRequestError("product_unavailable", 409)
        price = product["price"]
        if price <= 0:
            raise CatalogReadError

        total_quantity += quantity
        if total_quantity > MAX_ORDER_QUANTITY:
            raise OrderRequestError("invalid_quantity")

        line_total = price * quantity
        total += line_total
        items.append(
            {
                "category": category,
                "name": name,
                "qty": quantity,
                "unit_price": price,
                "price": line_total,
            }
        )

    return {
        "restaurant_id": restaurant_id,
        "restaurant_name": restaurant["name"],
        "customer_name": customer_name,
        "phone": normalize_phone(payload.get("phone")),
        "location": location,
        "address": address,
        "delivery_method": delivery_method,
        "payment_method": payment_method,
        "notes": notes,
        "items": items,
        "total": total,
    }


def read_orders_for_tracking():
    try:
        return load_orders()
    except Exception as exc:
        raise CatalogReadError from exc


def public_order_status(tracking_token):
    for order in read_orders_for_tracking():
        stored_token = order.get("web_tracking_token")
        if (
            order.get("source") == "web"
            and isinstance(stored_token, str)
            and secrets.compare_digest(stored_token, tracking_token)
        ):
            items = []
            for item in order.get("items", []):
                try:
                    quantity = int(item.get("qty", 0))
                    unit_price = int(item.get("unit_price", 0))
                except (TypeError, ValueError):
                    raise CatalogReadError from None
                items.append(
                    {
                        "name": str(item.get("name", "")),
                        "qty": quantity,
                        "price": unit_price * quantity,
                    }
                )
            return {
                "order_id": str(order.get("id", "")),
                "restaurant_name": str(order.get("restaurant_name") or ""),
                "status": str(order.get("status", "new")),
                "total": sum(item["price"] for item in items),
                "items": items,
            }
    return None


class FoodoralQHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

    def _allowed_api_origin(self):
        origin = self.headers.get("Origin", "").strip()
        if not origin:
            return None

        parsed = urlsplit(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return None

        hostname = parsed.hostname.lower().rstrip(".")
        if hostname in {"localhost", "127.0.0.1", "::1"}:
            return origin

        configured_domains = {
            value.strip().lower().rstrip(".")
            for key in (
                "REPLIT_DEV_DOMAIN",
                "REPLIT_EXPO_DEV_DOMAIN",
                "EXPO_PUBLIC_DOMAIN",
            )
            for value in [os.environ.get(key, "")]
            if value.strip()
        }
        configured_domains.update(
            value.strip().lower().rstrip(".")
            for value in os.environ.get("REPLIT_DOMAINS", "").split(",")
            if value.strip()
        )
        if hostname in configured_domains:
            return origin

        # Replit preview hosts vary by artifact/session. They are permitted
        # only over HTTPS; credentials are never enabled for cross-origin API calls.
        if parsed.scheme == "https" and hostname.endswith(
            (".replit.dev", ".pike.replit.dev", ".replit.app")
        ):
            return origin
        return None

    def end_headers(self):
        if urlsplit(self.path).path.startswith("/api/"):
            origin = self._allowed_api_origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
        super().end_headers()

    def do_OPTIONS(self):
        if not urlsplit(self.path).path.startswith("/api/"):
            self.send_json(404, {"error": "endpoint_not_found"})
            return

        origin = self._allowed_api_origin()
        if not origin:
            self.send_json(403, {"error": "origin_not_allowed"})
            return

        self.send_response(204)
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Accept, Content-Type")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path == "/api/restaurants":
                restaurants = [
                    item for item in load_restaurants() if item["available"]
                ]
                self.send_json(200, {"restaurants": restaurants})
                return

            match = re.fullmatch(r"/api/restaurants/([^/]+)/menu", path)
            if match:
                restaurant_id = match.group(1)
                if not RESTAURANT_ID_PATTERN.fullmatch(restaurant_id):
                    self.send_json(400, {"error": "invalid_restaurant_id"})
                    return

                menu = load_restaurant_menu(restaurant_id)
                if menu is None:
                    self.send_json(404, {"error": "restaurant_not_found"})
                else:
                    self.send_json(200, menu)
                return

            match = re.fullmatch(
                r"/api/order-submissions/([0-9a-fA-F-]{36})", path
            )
            if match:
                submission_id = match.group(1)
                if not SUBMISSION_ID_PATTERN.fullmatch(submission_id):
                    self.send_json(400, {"error": "invalid_submission_id"})
                    return
                submission = get_order_submission(submission_id)
                if submission is None:
                    self.send_json(404, {"error": "submission_not_found"})
                    return
                self.send_json(
                    200,
                    {
                        "status": submission["status"],
                        "order_id": submission["order_id"],
                        "tracking_token": submission["tracking_token"],
                        "error": submission["error_code"],
                    },
                )
                return

            match = re.fullmatch(r"/api/web-orders/([A-Za-z0-9_-]{1,64})", path)
            if match:
                tracking_token = match.group(1)
                if not TRACKING_TOKEN_PATTERN.fullmatch(tracking_token):
                    self.send_json(404, {"error": "order_not_found"})
                    return
                order = public_order_status(tracking_token)
                if order is None:
                    self.send_json(404, {"error": "order_not_found"})
                else:
                    self.send_json(200, order)
                return

            if path.startswith("/api/"):
                self.send_json(404, {"error": "endpoint_not_found"})
                return

            super().do_GET()
        except CatalogReadError:
            self.send_json(503, {"error": "catalog_temporarily_unavailable"})
        except Exception:
            self.send_json(503, {"error": "service_temporarily_unavailable"})

    def do_POST(self):
        path = urlsplit(self.path).path
        if path != "/api/orders":
            self.send_json(404, {"error": "endpoint_not_found"})
            return
        if os.environ.get("FOODORALQ_WEB_ORDERS_ENABLED", "").strip() != "1":
            self.send_json(503, {"error": "order_intake_disabled"})
            return
        try:
            if not bot_polling_lock_held():
                self.send_json(503, {"error": "bot_worker_unavailable"})
                return
        except Exception:
            self.send_json(503, {"error": "service_temporarily_unavailable"})
            return

        content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip()
        if content_type != "application/json":
            self.send_json(415, {"error": "json_required"})
            return
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self.send_json(400, {"error": "invalid_request"})
            return
        if content_length <= 0 or content_length > MAX_ORDER_BODY_BYTES:
            self.send_json(413, {"error": "request_too_large"})
            return

        try:
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
            if not isinstance(payload, dict):
                raise ValueError("invalid request body")
            submission_id = str(uuid.UUID(str(payload.get("submission_id", ""))))
            if not SUBMISSION_ID_PATTERN.fullmatch(submission_id):
                raise ValueError("invalid submission id")
            order = validate_web_order(payload)
            initialize_order_queue()
            submission, was_duplicate = enqueue_order(submission_id, order)
        except OrderRequestError as exc:
            self.send_json(exc.status, {"error": exc.code})
            return
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError):
            self.send_json(400, {"error": "invalid_request"})
            return
        except CatalogReadError:
            self.send_json(503, {"error": "catalog_temporarily_unavailable"})
            return
        except Exception:
            self.send_json(503, {"error": "service_temporarily_unavailable"})
            return

        status = 200 if was_duplicate else 202
        self.send_json(
            status,
            {
                "submission_id": submission_id,
                "status": submission["status"],
                "quoted_total": order["total"],
                "restaurant_name": order["restaurant_name"],
            },
        )

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        path = urlsplit(self.path).path
        if path.startswith("/api/order-submissions/") or path.startswith(
            "/api/web-orders/"
        ):
            return
        super().log_message(format, *args)


if __name__ == "__main__":
    port = int(os.environ.get("FOODORALQ_PORT", "5000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), FoodoralQHandler)
    print(f"FoodoralQ preview and order API listening on 0.0.0.0:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()