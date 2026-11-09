"""Safe FoodoralQ contract tests; these never write orders or contact Telegram."""

import asyncio
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import foodoralq_server
from foodoralq_order_store import (
    ALLOWED_STATUS_TRANSITIONS,
    ORDER_STATUSES,
    InvalidOrderStatusTransition,
)


class FoodoralQApiContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), foodoralq_server.FoodoralQHandler
        )
        cls.thread = threading.Thread(
            target=cls.server.serve_forever, daemon=True
        )
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def test_restaurant_response_uses_restaurants_object_and_cors(self):
        request = urllib.request.Request(
            f"{self.base_url}/api/restaurants",
            headers={"Origin": "http://127.0.0.1:25406"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            body = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual(
                response.headers.get("Access-Control-Allow-Origin"),
                "http://127.0.0.1:25406",
            )
        self.assertIsInstance(body.get("restaurants"), list)

    def test_preflight_allows_customer_api_methods_once(self):
        request = urllib.request.Request(
            f"{self.base_url}/api/orders",
            method="OPTIONS",
            headers={
                "Origin": "http://127.0.0.1:25406",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 204)
            self.assertEqual(
                response.headers.get_all("Access-Control-Allow-Origin"),
                ["http://127.0.0.1:25406"],
            )
            self.assertIn("POST", response.headers["Access-Control-Allow-Methods"])

    def test_untrusted_origin_is_not_granted_cors_access(self):
        request = urllib.request.Request(
            f"{self.base_url}/api/restaurants",
            headers={"Origin": "https://untrusted.example"},
        )
        with urllib.request.urlopen(request, timeout=5) as response:
            self.assertEqual(response.status, 200)
            self.assertIsNone(response.headers.get("Access-Control-Allow-Origin"))

    def test_web_order_validation_uses_existing_catalog_without_persisting(self):
        restaurant = next(
            item for item in foodoralq_server.load_restaurants() if item["available"]
        )
        menu = foodoralq_server.load_restaurant_menu(restaurant["id"])
        category = next(item for item in menu["categories"] if item["products"])
        product = next(
            item
            for item in category["products"]
            if item["available"] and item["price"] > 0
        )
        result = foodoralq_server.validate_web_order(
            {
                "consent": True,
                "restaurant_id": restaurant["id"],
                "customer_name": "Safe Test Customer",
                "phone": "07000000000",
                "location": {"lat": 0.0, "lon": 0.0},
                "address": "Automated test only",
                "delivery_method": "delivery",
                "payment_method": "cash",
                "items": [
                    {
                        "category": category["name"],
                        "name": product["name"],
                        "qty": 1,
                    }
                ],
            }
        )
        self.assertEqual(result["restaurant_id"], restaurant["id"])
        self.assertEqual(result["total"], product["price"])

    def test_order_validation_requires_explicit_consent(self):
        with self.assertRaises(foodoralq_server.OrderRequestError) as caught:
            foodoralq_server.validate_web_order({"consent": False})
        self.assertEqual(caught.exception.code, "consent_required")


class TelegramOrderActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Bot calls are tested with mocks below; no Telegram network call is made.
        import main

        cls.main = main

    def test_only_supported_statuses_and_transitions_are_exposed(self):
        self.assertEqual(
            ORDER_STATUSES,
            frozenset({"new", "preparing", "ready", "completed", "cancelled"}),
        )
        self.assertEqual(
            ALLOWED_STATUS_TRANSITIONS["new"],
            frozenset({"preparing", "cancelled"}),
        )
        self.assertNotIn("completed", ALLOWED_STATUS_TRANSITIONS["new"])
        self.assertIn("completed", ALLOWED_STATUS_TRANSITIONS["ready"])

        actions = self.main.order_status_action_rows(
            "safe-test-order", "new", manager=True
        )
        callback_data = [
            button.callback_data for row in actions for button in row
        ]
        self.assertIn("mstatus:safe-test-order:preparing", callback_data)
        self.assertIn("mstatus:safe-test-order:cancelled", callback_data)
        self.assertNotIn("mstatus:safe-test-order:completed", callback_data)

    def test_invalid_manager_transition_does_not_notify_customer(self):
        main = self.main
        callback = SimpleNamespace(
            data="mstatus:safe-test-order:completed",
            from_user=SimpleNamespace(id=987654321),
            answer=AsyncMock(),
            message=SimpleNamespace(edit_text=AsyncMock()),
        )
        order = {
            "id": "safe-test-order",
            "restaurant_id": "safe-test-restaurant",
            "status": "new",
        }

        async def exercise():
            with (
                patch.object(main, "find_order", return_value=order),
                patch.object(main, "manager_guard", new=AsyncMock(return_value=True)),
                patch.object(
                    main,
                    "update_order_status",
                    side_effect=InvalidOrderStatusTransition("new", "completed"),
                ) as update_status,
                patch.object(main, "notify_customer", new=AsyncMock()) as notify,
                patch.object(main, "format_order", return_value="safe test order"),
                patch.object(main, "manager_web_order_keyboard", return_value=None),
            ):
                await main.manager_change_status(callback)
                update_status.assert_called_once_with(
                    "safe-test-order",
                    "completed",
                    restaurant_id="safe-test-restaurant",
                    queue_notification=False,
                )
                notify.assert_not_awaited()

        asyncio.run(exercise())
        callback.answer.assert_awaited_once()
        callback.message.edit_text.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
