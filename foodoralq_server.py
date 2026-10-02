import json
import re
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit


PROJECT_DIR = Path(__file__).resolve().parent
WEB_DIR = PROJECT_DIR / "foodoralq-app"
RESTAURANTS_PATH = PROJECT_DIR / "restaurants.json"
MENUS_PATH = PROJECT_DIR / "restaurant_menus.json"
RESTAURANT_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")


class CatalogReadError(Exception):
    pass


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

    raw = read_catalog_file(MENUS_PATH)
    if not isinstance(raw, dict):
        raise CatalogReadError

    record = raw.get(restaurant_id)
    categories = record.get("categories") if isinstance(record, dict) else None
    if not isinstance(categories, dict):
        raise CatalogReadError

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


class FoodoralQHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(WEB_DIR), **kwargs)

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

            if path.startswith("/api/"):
                self.send_json(404, {"error": "endpoint_not_found"})
                return

            super().do_GET()
        except CatalogReadError:
            self.send_json(503, {"error": "catalog_temporarily_unavailable"})

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 5000), FoodoralQHandler)
    print("FoodoralQ preview and read-only catalog API listening on 0.0.0.0:5000")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()