import asyncio
from html import escape as html_escape
import json
import os
import secrets
import threading
import uuid
from http.server import ThreadingHTTPServer

from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import (
    ReplyKeyboardMarkup,
    KeyboardButton,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)

from config import BOT_TOKEN, ADMIN_ID
from foodoralq_db import (
    acquire_bot_polling_lock,
    release_bot_polling_lock,
)
from foodoralq_order_queue import (
    accept_order_submission,
    claim_next_order,
    delay_order_notifications,
    initialize_order_queue,
    mark_order_notification_sent,
    pending_order_notifications,
    reject_order_submission,
    retry_order_submission,
)
from foodoralq_order_store import (
    ALLOWED_STATUS_TRANSITIONS,
    InvalidOrderStatusTransition,
    claim_web_status_notifications,
    initialize_order_store,
    load_orders,
    mark_web_status_notification_delivered,
    save_orders,
    update_order_status,
    web_status_notification_outbox_available,
)
from foodoralq_catalog_store import save_json_atomic
from foodoralq_web_accounts import issue_web_login_code
from foodoralq_server import (
    CatalogReadError,
    FoodoralQHandler,
    OrderRequestError,
    validate_web_order,
)


# =========================================================
# تشغيل البوت
# =========================================================

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

PRODUCTS_FILE = "products.json"
CATEGORIES_FILE = "categories.json"
RESTAURANTS_FILE = "restaurants.json"
RESTAURANT_MENUS_FILE = "restaurant_menus.json"


# =========================================================
# بيانات المستخدمين والإدارة
# =========================================================

users = {}
admin_states = {}


def init(uid):
    if uid not in users:
        users[uid] = {
            "cart": {},
            "phone": None,
            "location": None,
            "step": None,
            "page": "main",
            "current_category": None,
            "current_restaurant_id": None,
        }


# =========================================================
# منيو المطاعم المستقلة
# =========================================================

def _legacy_menu_copy():
    """نسخة من المنيو القديمة لاستخدامها عند إنشاء منيو المطاعم لأول مرة."""
    result = {}
    for category, items in DEFAULT_PRODUCTS.items():
        result[category] = {}
        for name, price in items.items():
            result[category][name] = {
                "price": int(price),
                "available": True,
            }
    return result


def load_restaurant_menus():
    raw = load_json(RESTAURANT_MENUS_FILE, {})
    if not isinstance(raw, dict):
        raw = {}

    changed = False
    for restaurant in restaurants:
        rid = str(restaurant.get("id"))
        if rid not in raw or not isinstance(raw.get(rid), dict):
            raw[rid] = {"categories": _legacy_menu_copy()}
            changed = True
        elif not isinstance(raw[rid].get("categories"), dict):
            raw[rid]["categories"] = {}
            changed = True

    if changed:
        save_json(RESTAURANT_MENUS_FILE, raw)
    return raw


restaurant_menus = {}


def refresh_restaurant_menus():
    global restaurant_menus
    restaurant_menus = load_restaurant_menus()


def restaurant_menu(rid):
    refresh_restaurant_menus()
    rid = str(rid)
    if rid not in restaurant_menus:
        restaurant_menus[rid] = {"categories": {}}
    return restaurant_menus[rid].setdefault("categories", {})


def save_restaurant_menus():
    save_json(RESTAURANT_MENUS_FILE, restaurant_menus)


def find_restaurant_product(rid, product_name):
    menu = restaurant_menu(rid)
    for category, items in menu.items():
        if product_name in items:
            info = items[product_name]
            if isinstance(info, dict):
                try:
                    price = int(info.get("price", 0))
                except Exception:
                    price = 0
                available = bool(info.get("available", True))
            else:
                price = int(info)
                available = True
            return category, price, available
    return None, None, None


def restaurant_categories_keyboard(rid):
    menu = restaurant_menu(rid)
    kb = [[KeyboardButton(text=c)] for c in menu.keys()]
    kb.append([KeyboardButton(text="🔙 رجوع للمطاعم")])
    return ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True)


def customer_restaurants_keyboard():
    refresh_restaurants()
    rows = []
    for r in restaurants:
        if not r.get("available", True):
            continue
        rows.append([InlineKeyboardButton(
            text=f"🍽️ {r.get('name', 'مطعم')}",
            callback_data=f"choose_restaurant:{r.get('id')}"
        )])
    return InlineKeyboardMarkup(inline_keyboard=rows or [[InlineKeyboardButton(text="لا توجد مطاعم متاحة", callback_data="noop")]])


# =========================================================
# المنتجات الافتراضية
# =========================================================

DEFAULT_PRODUCTS = {
    "🍕 بيتزا": {
        "بيتزا لحم": 10000,
        "بيتزا دجاج": 9000,
    },
    "🍔 بركر": {
        "بركر لحم": 8000,
        "بركر دجاج": 7000,
    },
    "🍢 مشاوي": {
        "كباب": 12000,
        "تكة": 13000,
    },
    "🍽️ شرقي": {
        "دولمة": 9000,
        "برياني": 8000,
    },
}


def save_json(path, data):
    save_json_atomic(path, data)


def load_json(path, default):
    if not os.path.exists(path):
        save_json(path, default)
        return default

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        return data
    except Exception:
        return default



def load_restaurants():
    """تحميل المطاعم من restaurants.json مع دعم القائمة القديمة البسيطة."""
    raw = load_json(RESTAURANTS_FILE, None)
    if not isinstance(raw, list):
        raw = []

    normalized = []
    changed = False

    for item in raw:
        if isinstance(item, dict):
            rid = str(item.get("id", "")).strip()
            name = str(item.get("name", "")).strip()
            available = bool(item.get("available", True))
            if not rid:
                rid = str(len(normalized) + 1)
                changed = True
            if name:
                normalized.append({
                    "id": rid,
                    "name": name,
                    "available": available,
                    "manager_id": item.get("manager_id"),
                    "manager_name": item.get("manager_name"),
                })
        elif isinstance(item, str) and item.strip():
            normalized.append({
                "id": str(len(normalized) + 1),
                "name": item.strip(),
                "available": True,
                "manager_id": None,
                "manager_name": None,
            })
            changed = True

    if changed or raw != normalized:
        save_json(RESTAURANTS_FILE, normalized)

    return normalized


restaurants = load_restaurants()
restaurant_menus = load_restaurant_menus()


def refresh_restaurants():
    global restaurants
    restaurants = load_restaurants()


def restaurant_by_id(restaurant_id):
    refresh_restaurants()
    for restaurant in restaurants:
        if str(restaurant.get("id")) == str(restaurant_id):
            return restaurant
    return None


def next_restaurant_id():
    refresh_restaurants()
    numbers = []
    for restaurant in restaurants:
        try:
            numbers.append(int(restaurant.get("id", 0)))
        except Exception:
            pass
    return str(max(numbers, default=0) + 1)


def restaurant_admin_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ إضافة مطعم",
                    callback_data="restaurant_add"
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ تعديل مطعم",
                    callback_data="restaurant_edit"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🟢 إخفاء/إظهار",
                    callback_data="restaurant_toggle"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑 حذف مطعم",
                    callback_data="restaurant_delete"
                )
            ],
            [
                InlineKeyboardButton(
                    text="👤 تعيين مدير مطعم",
                    callback_data="restaurant_manager"
                )
            ],
            [
                InlineKeyboardButton(
                    text="📋 عرض المطاعم",
                    callback_data="restaurant_list"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔙 لوحة الإدارة",
                    callback_data="admin_home"
                )
            ],
        ]
    )


def restaurant_selection_keyboard(action_prefix):
    refresh_restaurants()
    buttons = []

    for restaurant in restaurants:
        rid = restaurant.get("id")
        name = restaurant.get("name", "مطعم")
        available = bool(restaurant.get("available", True))
        status = "🟢" if available else "🔴"
        buttons.append([
            InlineKeyboardButton(
                text=f"{status} {name}",
                callback_data=f"{action_prefix}:{rid}"
            )
        ])

    buttons.append([
        InlineKeyboardButton(
            text="🔙 إدارة المطاعم",
            callback_data="admin_restaurants"
        )
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def load_products():
    """
    شكل products.json:
    {
        "🍕 بيتزا": {
            "بيتزا لحم": {"price": 10000, "available": true}
        }
    }

    يدعم أيضاً الشكل القديم:
    {
        "🍕 بيتزا": {
            "بيتزا لحم": 10000
        }
    }
    """

    raw = load_json(PRODUCTS_FILE, None)

    if raw is None or not isinstance(raw, dict) or not raw:
        data = {}

        for category, items in DEFAULT_PRODUCTS.items():
            data[category] = {}

            for name, price in items.items():
                data[category][name] = {
                    "price": int(price),
                    "available": True,
                }

        save_json(PRODUCTS_FILE, data)
        return data

    changed = False
    normalized = {}

    for category, items in raw.items():
        if not isinstance(items, dict):
            continue

        normalized[category] = {}

        for name, value in items.items():

            if isinstance(value, dict):
                try:
                    price = int(value.get("price", 0))
                except Exception:
                    price = 0

                available = value.get("available", True)

                normalized[category][name] = {
                    "price": price,
                    "available": bool(available),
                }

            else:
                try:
                    price = int(value)
                except Exception:
                    price = 0

                normalized[category][name] = {
                    "price": price,
                    "available": True,
                }

                changed = True

    if not normalized:
        for category, items in DEFAULT_PRODUCTS.items():
            normalized[category] = {
                name: {
                    "price": int(price),
                    "available": True,
                }
                for name, price in items.items()
            }
        changed = True

    if changed:
        save_json(PRODUCTS_FILE, normalized)

    return normalized


def load_categories():
    """
    categories.json يخزن قائمة الأقسام.
    إذا الملف غير موجود يتم إنشاؤه من products.json.
    """

    raw = load_json(CATEGORIES_FILE, None)

    if isinstance(raw, list) and raw:
        return [str(x) for x in raw]

    products_data = load_products()
    categories = list(products_data.keys())

    if not categories:
        categories = list(DEFAULT_PRODUCTS.keys())

    save_json(CATEGORIES_FILE, categories)
    return categories


def sync_categories():
    products_data = load_products()
    categories = load_categories()

    # إضافة أي قسم موجود بالمنتجات وغير موجود بالقائمة
    changed = False

    for category in products_data.keys():
        if category not in categories:
            categories.append(category)
            changed = True

    if changed:
        save_json(CATEGORIES_FILE, categories)

    # التأكد من وجود الأقسام في products.json
    for category in categories:
        if category not in products_data:
            products_data[category] = {}

    save_json(PRODUCTS_FILE, products_data)

    return products_data, categories


products = load_products()
categories = load_categories()
products, categories = sync_categories()


def refresh_data():
    global products, categories
    products, categories = sync_categories()


# =========================================================
# أدوات المنتجات
# =========================================================

def find_product(product_name):
    refresh_data()

    for category, items in products.items():
        if product_name in items:
            info = items[product_name]

            if isinstance(info, dict):
                try:
                    price = int(info.get("price", 0))
                except Exception:
                    price = 0

                available = bool(info.get("available", True))

            else:
                price = int(info)
                available = True

            return category, price, available

    return None, None, None


def product_exists(product_name):
    category, price, available = find_product(product_name)
    return category is not None


# =========================================================
# حالات الطلب
# =========================================================

STATUS_LABELS = {
    "new": "🆕 جديد",
    "preparing": "🍳 قيد التحضير",
    "ready": "🚚 جاهز للتسليم",
    "completed": "✅ مكتمل",
    "cancelled": "❌ مرفوض",
}


def order_status_transition_message(error):
    if error.already_applied:
        current_label = STATUS_LABELS.get(
            error.current_status, error.current_status
        )
        return f"ℹ️ الطلب حالياً بهذه الحالة: {current_label}"
    current_label = STATUS_LABELS.get(
        error.current_status, error.current_status
    )
    requested_label = STATUS_LABELS.get(
        error.requested_status, error.requested_status
    )
    return (
        f"⚠️ لا يمكن تغيير حالة الطلب من {current_label} "
        f"إلى {requested_label}."
    )


# =========================================================
# القائمة الرئيسية للزبون
# =========================================================

def main_menu():
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🍽️ اختيار المطعم")],
            [KeyboardButton(text="📖 المنيو")],
            [KeyboardButton(text="🛒 السلة")],
            [KeyboardButton(text="📦 تأكيد الطلب")],
            [KeyboardButton(text="📞 مساعدة")],
        ],
        resize_keyboard=True,
    )


def categories_keyboard():
    refresh_data()

    kb = [
        [KeyboardButton(text=c)]
        for c in categories
        if c in products
    ]

    kb.append([KeyboardButton(text="🔙 رجوع")])

    return ReplyKeyboardMarkup(
        keyboard=kb,
        resize_keyboard=True
    )


def next_order_id(orders):
    if not orders:
        return 1

    numbers = []

    for order in orders:
        try:
            numbers.append(int(order.get("id", 0)))
        except Exception:
            pass

    return max(numbers, default=0) + 1


def find_order(order_id):
    orders = load_orders()

    for order in orders:
        if str(order.get("id")) == str(order_id):
            return order

    return None


# =========================================================
# أدوات الإدارة
# =========================================================

def is_admin(user_id):
    try:
        return int(user_id) == int(ADMIN_ID)
    except Exception:
        return str(user_id) == str(ADMIN_ID)


def restaurant_for_manager(user_id):
    refresh_restaurants()
    for restaurant in restaurants:
        if str(restaurant.get("manager_id")) == str(user_id):
            return restaurant
    return None


def is_restaurant_manager(user_id):
    return restaurant_for_manager(user_id) is not None


def restaurant_manager_keyboard(restaurant):
    rid = restaurant.get("id")
    name = restaurant.get("name", "المطعم")
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📦 طلبات المطعم", callback_data=f"rm_orders:{rid}")],
            [InlineKeyboardButton(text="🍔 إدارة الوجبات", callback_data=f"rm_products:{rid}")],
            [InlineKeyboardButton(text="📂 إدارة الأقسام", callback_data=f"rm_categories:{rid}")],
            [InlineKeyboardButton(text="📊 إحصائيات المطعم", callback_data=f"rm_stats:{rid}")],
        ]
    )


def admin_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="📦 الطلبات الجديدة",
                    callback_data="admin_orders_new"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🍳 قيد التحضير",
                    callback_data="admin_orders_preparing"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🚚 جاهزة للتسليم",
                    callback_data="admin_orders_ready"
                )
            ],
            [
                InlineKeyboardButton(
                    text="✅ الطلبات المكتملة",
                    callback_data="admin_orders_completed"
                )
            ],
            [
                InlineKeyboardButton(
                    text="❌ الطلبات المرفوضة",
                    callback_data="admin_orders_cancelled"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🍽️ إدارة المطاعم",
                    callback_data="admin_restaurants"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🍔 إدارة المنتجات",
                    callback_data="admin_products"
                )
            ],
            [
                InlineKeyboardButton(
                    text="📂 إدارة الأقسام",
                    callback_data="admin_categories"
                )
            ],
            [
                InlineKeyboardButton(
                    text="📊 الإحصائيات",
                    callback_data="admin_stats"
                )
            ],
        ]
    )


def order_status_action_rows(order_id, status, manager=False):
    status = str(status or "new")
    allowed = ALLOWED_STATUS_TRANSITIONS.get(status, frozenset())
    next_status = {
        "new": "preparing",
        "preparing": "ready",
        "ready": "completed",
    }.get(status)
    rows = []

    if next_status in allowed:
        if manager:
            text = {
                "preparing": "✅ موافقة الطلب",
                "ready": "🚚 جاهز للتسليم",
                "completed": "✅ تم التسليم",
            }[next_status]
            callback_data = f"mstatus:{order_id}:{next_status}"
        else:
            text = {
                "preparing": "✅ قبول الطلب",
                "ready": "🚚 جاهز للتسليم",
                "completed": "✅ تم التسليم",
            }[next_status]
            callback_name = {
                "preparing": "order_accept",
                "ready": "order_ready",
                "completed": "order_completed",
            }[next_status]
            callback_data = f"{callback_name}:{order_id}"
        rows.append(
            [InlineKeyboardButton(text=text, callback_data=callback_data)]
        )

    if "cancelled" in allowed:
        if manager:
            callback_data = f"mstatus:{order_id}:cancelled"
            text = "❌ رفض الطلب"
        else:
            callback_data = f"order_cancel:{order_id}"
            text = "❌ رفض الطلب"
        rows.append(
            [InlineKeyboardButton(text=text, callback_data=callback_data)]
        )
    return rows


def order_actions(order_id, status="new"):
    rows = [
        [
            InlineKeyboardButton(
                text="✏️ تعديل الطلب",
                callback_data=f"edit_order:{order_id}",
            )
        ]
    ]
    rows.extend(order_status_action_rows(order_id, status))
    rows.append(
        [
            InlineKeyboardButton(
                text="🔙 رجوع للوحة الإدارة",
                callback_data="admin_home",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


# =========================================================
# تنسيق الطلب
# =========================================================

def item_unit_price(item):
    """
    الطلبات الجديدة تحتوي unit_price.
    الطلبات القديمة تحتوي price = مجموع السطر.
    """

    if "unit_price" in item:
        try:
            return int(item["unit_price"])
        except Exception:
            pass

    qty = int(item.get("qty", 1) or 1)
    line_price = int(item.get("price", 0) or 0)

    if qty > 0:
        return int(line_price / qty)

    return 0


def normalize_order_items(order):
    """
    يحافظ على الطلبات القديمة ويضيف unit_price عند الحاجة.
    """

    changed = False

    for item in order.get("items", []):
        if "unit_price" not in item:
            item["unit_price"] = item_unit_price(item)
            changed = True

        unit_price = item_unit_price(item)

        try:
            qty = int(item.get("qty", 1))
        except Exception:
            qty = 1

        item["price"] = unit_price * qty

    if changed:
        orders = load_orders()

        for stored in orders:
            if str(stored.get("id")) == str(order.get("id")):
                stored["items"] = order.get("items", [])
                stored["total"] = calculate_order_total(order)
                save_orders(orders)
                break


def calculate_order_total(order):
    total = 0

    for item in order.get("items", []):
        unit_price = item_unit_price(item)

        try:
            qty = int(item.get("qty", 0))
        except Exception:
            qty = 0

        total += unit_price * qty

    return total


def format_order(order):
    normalize_order_items(order)

    order_id = order.get("id", "?")
    user_id = order.get("user_id") or (
        "طلب ويب" if order.get("source") == "web" else "?"
    )
    phone = order.get("phone", "غير متوفر")
    total = calculate_order_total(order)
    status = order.get("status", "new")

    text = (
        f"📦 <b>طلب #{order_id}</b>\n\n"
        f"👤 رقم المستخدم: <code>{user_id}</code>\n"
        f"📱 الهاتف: <code>{phone}</code>\n"
        f"🍽️ المطعم: <b>{order.get('restaurant_name') or 'غير محدد'}</b>\n"
        f"📌 الحالة: {STATUS_LABELS.get(status, status)}\n\n"
        f"🛒 <b>الطلب:</b>\n"
    )

    customer_name = order.get("customer_name")
    if customer_name:
        text += f"\n🧑 الاسم: <b>{html_escape(str(customer_name))}</b>"
    address = order.get("address")
    if address:
        text += f"\n🏠 العنوان: {html_escape(str(address))}"
    delivery_method = order.get("delivery_method")
    if delivery_method in {"delivery", "pickup"}:
        method_label = "توصيل" if delivery_method == "delivery" else "استلام من المطعم"
        text += f"\n🚗 طريقة الاستلام: {method_label}"
    if order.get("payment_method") == "cash":
        text += "\n💵 الدفع نقداً عند الاستلام"
    notes = order.get("notes")
    if notes:
        text += f"\n📝 ملاحظات: {html_escape(str(notes))}"

    for item in order.get("items", []):
        name = item.get("name", "منتج")
        qty = item.get("qty", 0)
        price = item_unit_price(item) * int(qty)

        text += f"• {name} × {qty} = {price:,} د.ع\n"

    text += f"\n💰 <b>المجموع: {total:,} د.ع</b>"

    location = order.get("location")

    if location:
        lat = location.get("lat")
        lon = location.get("lon")

        if lat is not None and lon is not None:
            text += (
                f"\n\n📍 <b>موقع الزبون:</b>\n"
                f"https://maps.google.com/?q={lat},{lon}"
            )

    return text


# =========================================================
# إشعار الزبون
# =========================================================

async def notify_customer(order, status):
    user_id = order.get("user_id")

    if not user_id:
        return False

    messages = {
        "preparing": (
            "🍳 تم قبول طلبك!\n\n"
            "طلبك الآن قيد التحضير 👨‍🍳\n"
            "شكراً لاختيارك FoodoralQ ❤️"
        ),

        "ready": (
            "🚚 طلبك أصبح جاهزاً للتسليم!\n\n"
            "يمكنك الآن استلام طلبك أو انتظار التوصيل 📦"
        ),

        "completed": (
            "✅ تم إكمال طلبك بنجاح.\n\n"
            "شكراً لطلبك من FoodoralQ ❤️"
        ),

        "cancelled": (
            "❌ نعتذر منك.\n\n"
            "تم رفض/إلغاء طلبك من الإدارة."
        ),
    }

    message = messages.get(status)

    if not message:
        return False

    try:
        await bot.send_message(
            user_id,
            message
        )
        return True
    except Exception as e:
        print(
            "⚠️ تعذر إرسال إشعار حالة الطلب للزبون: "
            f"{type(e).__name__}"
        )
        return False


async def notify_order_edited(order, changes_text):
    user_id = order.get("user_id")

    if not user_id:
        return

    total = calculate_order_total(order)

    items_text = ""

    for item in order.get("items", []):
        name = item.get("name", "منتج")
        qty = int(item.get("qty", 0))
        items_text += f"• {name} × {qty}\n"

    if not items_text:
        items_text = "لا توجد أصناف في الطلب."

    message = (
        "🔔 <b>تم تحديث طلبك</b>\n\n"
        f"{changes_text}\n\n"
        "📦 <b>الطلب الحالي:</b>\n"
        f"{items_text}\n"
        f"💰 <b>المجموع الجديد: {total:,} د.ع</b>"
    )

    try:
        await bot.send_message(
            user_id,
            message,
            parse_mode="HTML"
        )
    except Exception as e:
        print(
            f"⚠️ تعذر إرسال تحديث الطلب للزبون {user_id}: {e}"
        )


# =========================================================
# تغيير حالة الطلب
# =========================================================

async def change_order_status(callback, order_id, new_status):
    if not is_admin(callback.from_user.id):
        await callback.answer(
            "❌ غير مسموح لك بالدخول",
            show_alert=True
        )
        return

    try:
        target = update_order_status(
            order_id, new_status, queue_notification=False
        )
    except InvalidOrderStatusTransition as exc:
        await callback.answer(
            order_status_transition_message(exc), show_alert=True
        )
        current = find_order(order_id)
        if current:
            try:
                await callback.message.edit_text(
                    format_order(current),
                    reply_markup=order_actions(
                        order_id, current.get("status", "new")
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
        return
    if target is None:
        await callback.answer(
            "❌ الطلب غير موجود",
            show_alert=True
        )
        return

    await notify_customer(
        target,
        new_status
    )

    await callback.answer(
        "✅ تم تحديث حالة الطلب"
    )

    try:
        await callback.message.edit_text(
            format_order(target),
            reply_markup=order_actions(
                order_id, target.get("status", "new")
            ),
            parse_mode="HTML"
        )
    except Exception:
        pass


# =========================================================
# START
# =========================================================

@dp.message(Command("start"))
async def start(message: types.Message):
    init(message.from_user.id)

    await message.answer(
        "🍔 أهلاً بك في FoodoralQ PRO MAX\n\n"
        "اختر من القائمة أدناه 👇",
        reply_markup=main_menu()
    )


@dp.message(Command("web_login"))
async def web_login(message: types.Message):
    telegram_user_id = message.from_user.id
    if not is_admin(telegram_user_id) and not restaurant_for_manager(
        telegram_user_id
    ):
        await message.answer("❌ هذا الحساب غير مخوّل للدخول إلى لوحة الويب.")
        return

    try:
        code = issue_web_login_code(telegram_user_id)
    except Exception as exc:
        print(f"⚠️ تعذر إنشاء رمز دخول الويب: {type(exc).__name__}")
        await message.answer("تعذر إصدار رمز الدخول حالياً. حاول لاحقاً.")
        return

    if not code:
        await message.answer(
            "تم تجاوز عدد طلبات رموز الدخول المسموح بها. حاول بعد 15 دقيقة."
        )
        return
    await message.answer(
        "رمز دخول لوحة FoodoralQ للويب:\n"
        f"<code>{html_escape(code)}</code>\n\n"
        "ينتهي خلال 5 دقائق ويُستخدم مرة واحدة فقط. "
        "لا تشاركه مع أي شخص.",
        parse_mode="HTML",
    )


# =========================================================
# RESTAURANT MANAGER COMMAND
# =========================================================

@dp.message(Command("restaurant"))
async def restaurant_command(message: types.Message):
    if is_admin(message.from_user.id):
        await message.answer("👑 أنت السوبر أدمن. استخدم /admin للوصول إلى اللوحة الكاملة.")
        return

    restaurant = restaurant_for_manager(message.from_user.id)
    if not restaurant:
        await message.answer("❌ لا يوجد مطعم مرتبط بحسابك.")
        return

    await message.answer(
        f"🍽️ <b>لوحة مطعم {restaurant.get('name')}</b>\n\n"
        "صلاحياتك مرتبطة بهذا المطعم فقط.",
        reply_markup=restaurant_manager_keyboard(restaurant),
        parse_mode="HTML"
    )


# =========================================================
# ADMIN COMMAND
# =========================================================

@dp.message(Command("addrestaurant"))
async def addrestaurant_command(message: types.Message):
    if not is_admin(message.from_user.id):
        await message.answer("❌ غير مسموح")
        return
    admin_states[message.from_user.id] = {"action": "add_restaurant"}
    await message.answer("➕ أرسل اسم المطعم الجديد الآن.\nمثال: مطعم النجوم\n/cancel للإلغاء")


@dp.message(Command("admin"))
async def admin_command(message: types.Message):

    if not is_admin(message.from_user.id):
        await message.answer(
            "❌ عذراً، هذه اللوحة مخصصة للإدارة فقط."
        )
        return

    await message.answer(
        "⚙️ <b>لوحة إدارة FoodoralQ</b>\n\n"
        "اختر القسم الذي تريد إدارته:",
        reply_markup=admin_keyboard(),
        parse_mode="HTML"
    )


# =========================================================
# لوحة الإدارة الرئيسية
# =========================================================

@dp.callback_query(F.data == "admin_home")
async def admin_home(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer(
            "❌ غير مسموح",
            show_alert=True
        )
        return

    admin_states.pop(callback.from_user.id, None)

    await callback.answer()

    try:
        await callback.message.edit_text(
            "⚙️ <b>لوحة إدارة FoodoralQ</b>\n\n"
            "اختر القسم الذي تريد إدارته:",
            reply_markup=admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


# =========================================================
# عرض الطلبات حسب الحالة
# =========================================================

@dp.callback_query(F.data.startswith("admin_orders_"))
async def admin_orders(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer(
            "❌ غير مسموح",
            show_alert=True
        )
        return

    status = callback.data.replace(
        "admin_orders_",
        ""
    )

    orders = load_orders()

    filtered = [
        order
        for order in orders
        if order.get("status", "new") == status
    ]

    if not filtered:

        await callback.answer()

        try:
            await callback.message.edit_text(
                f"{STATUS_LABELS.get(status, status)}\n\n"
                "لا توجد طلبات حالياً.",
                reply_markup=InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text="🔙 رجوع",
                                callback_data="admin_home"
                            )
                        ]
                    ]
                )
            )
        except Exception:
            pass

        return

    buttons = []

    for order in reversed(filtered):

        order_id = order.get("id", "?")
        total = calculate_order_total(order)

        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"📦 طلب #{order_id} - {total:,} د.ع",
                    callback_data=f"view_order:{order_id}"
                )
            ]
        )

    buttons.append(
        [
            InlineKeyboardButton(
                text="🔙 رجوع للوحة الإدارة",
                callback_data="admin_home"
            )
        ]
    )

    await callback.answer()

    try:
        await callback.message.edit_text(
            f"{STATUS_LABELS.get(status, status)}\n\n"
            f"عدد الطلبات: <b>{len(filtered)}</b>",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=buttons
            ),
            parse_mode="HTML"
        )
    except Exception:
        pass


# =========================================================
# عرض تفاصيل طلب
# =========================================================

@dp.callback_query(F.data.startswith("view_order:"))
async def view_order(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer(
            "❌ غير مسموح",
            show_alert=True
        )
        return

    order_id = callback.data.split(":", 1)[1]

    order = find_order(order_id)

    if not order:
        await callback.answer(
            "❌ الطلب غير موجود",
            show_alert=True
        )
        return

    await callback.answer()

    try:
        await callback.message.edit_text(
            format_order(order),
            reply_markup=order_actions(
                order_id, order.get("status", "new")
            ),
            parse_mode="HTML"
        )
    except Exception:
        pass


# =========================================================
# قبول / رفض / حالات الطلب
# =========================================================

@dp.callback_query(F.data.startswith("order_accept:"))
async def order_accept(callback: types.CallbackQuery):
    order_id = callback.data.split(":", 1)[1]
    await change_order_status(callback, order_id, "preparing")


@dp.callback_query(F.data.startswith("order_cancel:"))
async def order_cancel(callback: types.CallbackQuery):
    order_id = callback.data.split(":", 1)[1]
    await change_order_status(callback, order_id, "cancelled")


@dp.callback_query(F.data.startswith("order_preparing:"))
async def order_preparing(callback: types.CallbackQuery):
    order_id = callback.data.split(":", 1)[1]
    await change_order_status(callback, order_id, "preparing")


@dp.callback_query(F.data.startswith("order_ready:"))
async def order_ready(callback: types.CallbackQuery):
    order_id = callback.data.split(":", 1)[1]
    await change_order_status(callback, order_id, "ready")


@dp.callback_query(F.data.startswith("order_completed:"))
async def order_completed(callback: types.CallbackQuery):
    order_id = callback.data.split(":", 1)[1]
    await change_order_status(callback, order_id, "completed")


# =========================================================
# تعديل الطلب بعد الإرسال
# =========================================================

def edit_order_keyboard(order, back_callback=None):
    buttons = []

    for index, item in enumerate(order.get("items", [])):
        name = item.get("name", "منتج")
        qty = item.get("qty", 0)

        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"✏️ {name} × {qty}",
                    callback_data=f"edit_item:{order.get('id')}:{index}"
                )
            ]
        )

    if back_callback is None:
        back_callback = f"view_order:{order.get('id')}"

    buttons.append(
        [
            InlineKeyboardButton(
                text="🔙 تفاصيل الطلب",
                callback_data=back_callback
            )
        ]
    )

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def edit_item_keyboard(order_id, index):
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ زيادة 1",
                    callback_data=f"item_inc:{order_id}:{index}"
                ),
                InlineKeyboardButton(
                    text="➖ نقصان 1",
                    callback_data=f"item_dec:{order_id}:{index}"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑 حذف الصنف",
                    callback_data=f"item_delete:{order_id}:{index}"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔙 رجوع",
                    callback_data=f"edit_order:{order_id}"
                )
            ]
        ]
    )


@dp.callback_query(F.data.startswith("edit_order:"))
async def edit_order(callback: types.CallbackQuery):

    order_id = callback.data.split(":", 1)[1]
    order = find_order(order_id)

    if not order:
        await callback.answer("❌ الطلب غير موجود", show_alert=True)
        return

    # السوبر أدمن يقدر يعدل أي طلب، ومدير المطعم يقدر يعدل طلب مطعمه فقط.
    if not is_admin(callback.from_user.id):
        if not await manager_guard(callback, order.get("restaurant_id")):
            return

    if not order:
        await callback.answer(
            "❌ الطلب غير موجود",
            show_alert=True
        )
        return

    if not order.get("items"):
        await callback.answer(
            "❌ لا توجد أصناف في الطلب",
            show_alert=True
        )
        return

    await callback.answer()

    text = (
        f"✏️ <b>تعديل الطلب #{order_id}</b>\n\n"
        "اختر الصنف الذي تريد تعديله:"
    )

    try:
        await callback.message.edit_text(
            text,
            reply_markup=edit_order_keyboard(
                order,
                f"morder:{order_id}" if not is_admin(callback.from_user.id) else f"view_order:{order_id}"
            ),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("edit_item:"))
async def edit_item(callback: types.CallbackQuery):

    parts = callback.data.split(":")

    if len(parts) != 3:
        await callback.answer("❌ خطأ", show_alert=True)
        return

    order_id = parts[1]

    try:
        index = int(parts[2])
    except Exception:
        await callback.answer("❌ خطأ", show_alert=True)
        return

    order = find_order(order_id)

    if not order:
        await callback.answer(
            "❌ الطلب غير موجود",
            show_alert=True
        )
        return

    if not is_admin(callback.from_user.id):
        if not await manager_guard(callback, order.get("restaurant_id")):
            return

    items = order.get("items", [])

    if index < 0 or index >= len(items):
        await callback.answer(
            "❌ الصنف غير موجود",
            show_alert=True
        )
        return

    item = items[index]

    name = item.get("name", "منتج")
    qty = int(item.get("qty", 0))
    unit_price = item_unit_price(item)

    text = (
        f"✏️ <b>تعديل الصنف</b>\n\n"
        f"🍔 {name}\n"
        f"🔢 الكمية: <b>{qty}</b>\n"
        f"💰 سعر الوحدة: <b>{unit_price:,} د.ع</b>\n"
        f"💵 المجموع: <b>{unit_price * qty:,} د.ع</b>\n\n"
        "اختر العملية:"
    )

    await callback.answer()

    try:
        await callback.message.edit_text(
            text,
            reply_markup=edit_item_keyboard(order_id, index),
            parse_mode="HTML"
        )
    except Exception:
        pass


async def modify_order_item(callback, order_id, index, action):

    orders = load_orders()
    target = None

    for order in orders:
        if str(order.get("id")) == str(order_id):
            target = order
            break

    if not target:
        await callback.answer(
            "❌ الطلب غير موجود",
            show_alert=True
        )
        return

    if not is_admin(callback.from_user.id):
        if not await manager_guard(callback, target.get("restaurant_id")):
            return

    items = target.get("items", [])

    if index < 0 or index >= len(items):
        await callback.answer(
            "❌ الصنف غير موجود",
            show_alert=True
        )
        return

    item = items[index]

    name = item.get("name", "منتج")

    try:
        old_qty = int(item.get("qty", 0))
    except Exception:
        old_qty = 0

    unit_price = item_unit_price(item)

    if action == "inc":
        new_qty = old_qty + 1

        item["qty"] = new_qty
        item["unit_price"] = unit_price
        item["price"] = unit_price * new_qty

        changes_text = (
            f"تمت زيادة <b>{name}</b> من "
            f"{old_qty} إلى <b>{new_qty}</b>."
        )

    elif action == "dec":
        new_qty = old_qty - 1

        if new_qty <= 0:
            items.pop(index)

            changes_text = (
                f"تم حذف <b>{name}</b> لأن الكمية أصبحت صفراً."
            )
        else:
            item["qty"] = new_qty
            item["unit_price"] = unit_price
            item["price"] = unit_price * new_qty

            changes_text = (
                f"تم تقليل <b>{name}</b> من "
                f"{old_qty} إلى <b>{new_qty}</b>."
            )

    elif action == "delete":
        items.pop(index)

        changes_text = (
            f"تم حذف <b>{name}</b> لعدم توفره."
        )

    else:
        await callback.answer("❌ عملية غير معروفة", show_alert=True)
        return

    target["items"] = items
    target["total"] = calculate_order_total(target)

    # إذا حذفنا آخر صنف، لا نلغي الطلب تلقائياً.
    # يبقى الطلب بنفس الرقم والحالة، ويمكن للإدارة رفضه إذا لزم.
    save_orders(orders)

    await notify_order_edited(
        target,
        changes_text
    )

    await callback.answer(
        "✅ تم تعديل الطلب"
    )

    if not target.get("items"):
        text = (
            f"⚠️ <b>الطلب #{order_id}</b>\n\n"
            "لا توجد أصناف متبقية في الطلب.\n"
            f"💰 المجموع: <b>0 د.ع</b>\n\n"
            "يمكنك رفض الطلب إذا لم يعد صالحاً."
        )

        if is_admin(callback.from_user.id):
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="❌ رفض الطلب", callback_data=f"order_cancel:{order_id}")],
                    [InlineKeyboardButton(text="🔙 تفاصيل الطلب", callback_data=f"view_order:{order_id}")]
                ]
            )
        else:
            rid = str(target.get("restaurant_id"))
            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [InlineKeyboardButton(text="❌ رفض الطلب", callback_data=f"mstatus:{order_id}:cancelled")],
                    [InlineKeyboardButton(text="🔙 تفاصيل الطلب", callback_data=f"morder:{order_id}")]
                ]
            )

    else:
        text = (
            f"✏️ <b>تم تحديث الطلب #{order_id}</b>\n\n"
            f"{format_order(target)}"
        )

        if is_admin(callback.from_user.id):
            keyboard = order_actions(
                order_id, target.get("status", "new")
            )
        else:
            keyboard = manager_web_order_keyboard(
                order_id,
                target.get("status", "new"),
                restaurant_id=target.get("restaurant_id"),
                include_view=False,
            )

    try:
        await callback.message.edit_text(
            text,
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("item_inc:"))
async def item_inc(callback: types.CallbackQuery):
    parts = callback.data.split(":")

    try:
        order_id = parts[1]
        index = int(parts[2])
    except Exception:
        await callback.answer("❌ خطأ", show_alert=True)
        return

    await modify_order_item(
        callback,
        order_id,
        index,
        "inc"
    )


@dp.callback_query(F.data.startswith("item_dec:"))
async def item_dec(callback: types.CallbackQuery):
    parts = callback.data.split(":")

    try:
        order_id = parts[1]
        index = int(parts[2])
    except Exception:
        await callback.answer("❌ خطأ", show_alert=True)
        return

    await modify_order_item(
        callback,
        order_id,
        index,
        "dec"
    )


@dp.callback_query(F.data.startswith("item_delete:"))
async def item_delete(callback: types.CallbackQuery):
    parts = callback.data.split(":")

    try:
        order_id = parts[1]
        index = int(parts[2])
    except Exception:
        await callback.answer("❌ خطأ", show_alert=True)
        return

    await modify_order_item(
        callback,
        order_id,
        index,
        "delete"
    )


# =========================================================
# إدارة المنتجات
# =========================================================

def product_admin_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ إضافة منتج",
                    callback_data="product_add"
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ تعديل منتج",
                    callback_data="product_edit"
                )
            ],
            [
                InlineKeyboardButton(
                    text="💰 تغيير السعر",
                    callback_data="product_price"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔴 إخفاء/إظهار",
                    callback_data="product_toggle"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑 حذف منتج",
                    callback_data="product_delete"
                )
            ],
            [
                InlineKeyboardButton(
                    text="📋 عرض المنتجات",
                    callback_data="product_list"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔙 لوحة الإدارة",
                    callback_data="admin_home"
                )
            ]
        ]
    )


@dp.callback_query(F.data == "admin_products")
async def admin_products(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer(
            "❌ غير مسموح",
            show_alert=True
        )
        return

    admin_states.pop(callback.from_user.id, None)

    await callback.answer()

    try:
        await callback.message.edit_text(
            "🍔 <b>إدارة المنتجات</b>\n\n"
            "اختر العملية:",
            reply_markup=product_admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


def product_list_text():
    refresh_data()

    text = "📋 <b>قائمة المنتجات</b>\n\n"

    for category in categories:
        text += f"<b>{category}</b>\n"

        items = products.get(category, {})

        if not items:
            text += "• لا توجد منتجات\n\n"
            continue

        for name, info in items.items():
            if isinstance(info, dict):
                price = int(info.get("price", 0))
                available = bool(info.get("available", True))
            else:
                price = int(info)
                available = True

            status = "🟢 متاح" if available else "🔴 مخفي"

            text += (
                f"• {name} — {price:,} د.ع "
                f"{status}\n"
            )

        text += "\n"

    return text


@dp.callback_query(F.data == "product_list")
async def product_list(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer(
            "❌ غير مسموح",
            show_alert=True
        )
        return

    await callback.answer()

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🔙 إدارة المنتجات",
                    callback_data="admin_products"
                )
            ]
        ]
    )

    try:
        await callback.message.edit_text(
            product_list_text(),
            reply_markup=keyboard,
            parse_mode="HTML"
        )
    except Exception:
        pass


def product_selection_keyboard(action_prefix):
    refresh_data()

    buttons = []

    for category in categories:
        for name, info in products.get(category, {}).items():

            if isinstance(info, dict):
                available = bool(info.get("available", True))
            else:
                available = True

            status = "🟢" if available else "🔴"

            buttons.append(
                [
                    InlineKeyboardButton(
                        text=f"{status} {name}",
                        callback_data=f"{action_prefix}:{name}"
                    )
                ]
            )

    buttons.append(
        [
            InlineKeyboardButton(
                text="🔙 رجوع",
                callback_data="admin_products"
            )
        ]
    )

    return InlineKeyboardMarkup(
        inline_keyboard=buttons
    )


@dp.callback_query(F.data == "product_edit")
async def product_edit_start(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    await callback.answer()

    try:
        await callback.message.edit_text(
            "✏️ اختر المنتج الذي تريد تعديل اسمه:",
            reply_markup=product_selection_keyboard("pe"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("pe:"))
async def product_edit_selected(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    name = callback.data.split(":", 1)[1]

    if not product_exists(name):
        await callback.answer("❌ المنتج غير موجود", show_alert=True)
        return

    admin_states[callback.from_user.id] = {
        "action": "rename_product",
        "old_name": name
    }

    await callback.answer()

    try:
        await callback.message.edit_text(
            f"✏️ تعديل المنتج: <b>{name}</b>\n\n"
            "أرسل الاسم الجديد الآن.\n"
            "أو اضغط /cancel للإلغاء.",
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "product_price")
async def product_price_start(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    await callback.answer()

    try:
        await callback.message.edit_text(
            "💰 اختر المنتج الذي تريد تغيير سعره:",
            reply_markup=product_selection_keyboard("pp"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("pp:"))
async def product_price_selected(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    name = callback.data.split(":", 1)[1]
    category, price, available = find_product(name)

    if category is None:
        await callback.answer("❌ المنتج غير موجود", show_alert=True)
        return

    admin_states[callback.from_user.id] = {
        "action": "change_price",
        "name": name
    }

    await callback.answer()

    try:
        await callback.message.edit_text(
            f"💰 المنتج: <b>{name}</b>\n"
            f"السعر الحالي: <b>{price:,} د.ع</b>\n\n"
            "أرسل السعر الجديد بالأرقام فقط.\n"
            "مثال: 12000\n\n"
            "أو اضغط /cancel للإلغاء.",
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "product_toggle")
async def product_toggle_start(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    await callback.answer()

    try:
        await callback.message.edit_text(
            "🔴🟢 اختر المنتج الذي تريد إخفاءه أو إظهاره:",
            reply_markup=product_selection_keyboard("pt"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("pt:"))
async def product_toggle_selected(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    name = callback.data.split(":", 1)[1]

    refresh_data()

    found = False

    for category, items in products.items():
        if name in items:
            info = items[name]

            if not isinstance(info, dict):
                info = {
                    "price": int(info),
                    "available": True
                }

            info["available"] = not bool(
                info.get("available", True)
            )

            items[name] = info
            found = True
            break

    if not found:
        await callback.answer("❌ المنتج غير موجود", show_alert=True)
        return

    save_json(PRODUCTS_FILE, products)

    category, price, available = find_product(name)

    status = "🟢 أصبح متاحاً" if available else "🔴 تم إخفاؤه"

    await callback.answer(
        f"✅ {status}",
        show_alert=True
    )

    try:
        await callback.message.edit_text(
            f"✅ تم تحديث المنتج <b>{name}</b>\n\n"
            f"الحالة: {'🟢 متاح' if available else '🔴 مخفي'}\n"
            f"السعر: {price:,} د.ع",
            reply_markup=product_admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "product_delete")
async def product_delete_start(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    await callback.answer()

    try:
        await callback.message.edit_text(
            "🗑 اختر المنتج الذي تريد حذفه:",
            reply_markup=product_selection_keyboard("pd"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("pd:"))
async def product_delete_selected(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    name = callback.data.split(":", 1)[1]

    refresh_data()

    deleted = False
    category_name = None

    for category, items in products.items():
        if name in items:
            del items[name]
            category_name = category
            deleted = True
            break

    if not deleted:
        await callback.answer("❌ المنتج غير موجود", show_alert=True)
        return

    save_json(PRODUCTS_FILE, products)

    await callback.answer(
        "🗑 تم حذف المنتج",
        show_alert=True
    )

    try:
        await callback.message.edit_text(
            f"🗑 تم حذف <b>{name}</b>\n\n"
            f"📂 القسم: {category_name}",
            reply_markup=product_admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "product_add")
async def product_add_start(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    admin_states[callback.from_user.id] = {
        "action": "add_product_name"
    }

    await callback.answer()

    try:
        await callback.message.edit_text(
            "➕ <b>إضافة منتج جديد</b>\n\n"
            "أرسل اسم المنتج.\n\n"
            "مثال:\n"
            "شاورما دجاج\n\n"
            "أو اضغط /cancel للإلغاء.",
            parse_mode="HTML"
        )
    except Exception:
        pass


# =========================================================
# إدارة الأقسام
# =========================================================

def category_admin_keyboard():
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="➕ إضافة قسم",
                    callback_data="category_add"
                )
            ],
            [
                InlineKeyboardButton(
                    text="✏️ تعديل قسم",
                    callback_data="category_edit"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🗑 حذف قسم",
                    callback_data="category_delete"
                )
            ],
            [
                InlineKeyboardButton(
                    text="📋 عرض الأقسام",
                    callback_data="category_list"
                )
            ],
            [
                InlineKeyboardButton(
                    text="🔙 لوحة الإدارة",
                    callback_data="admin_home"
                )
            ]
        ]
    )


@dp.callback_query(F.data == "admin_categories")
async def admin_categories(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    admin_states.pop(callback.from_user.id, None)

    await callback.answer()

    try:
        await callback.message.edit_text(
            "📂 <b>إدارة الأقسام</b>\n\n"
            "اختر العملية:",
            reply_markup=category_admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "category_list")
async def category_list(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    refresh_data()

    text = "📂 <b>الأقسام الحالية</b>\n\n"

    if not categories:
        text += "لا توجد أقسام."
    else:
        for index, category in enumerate(categories, 1):
            count = len(products.get(category, {}))
            text += f"{index}. {category} — {count} منتج\n"

    await callback.answer()

    try:
        await callback.message.edit_text(
            text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="🔙 إدارة الأقسام",
                            callback_data="admin_categories"
                        )
                    ]
                ]
            ),
            parse_mode="HTML"
        )
    except Exception:
        pass


def category_selection_keyboard(action_prefix):
    refresh_data()

    buttons = []

    for category in categories:
        buttons.append(
            [
                InlineKeyboardButton(
                    text=category,
                    callback_data=f"{action_prefix}:{category}"
                )
            ]
        )

    buttons.append(
        [
            InlineKeyboardButton(
                text="🔙 رجوع",
                callback_data="admin_categories"
            )
        ]
    )

    return InlineKeyboardMarkup(
        inline_keyboard=buttons
    )


@dp.callback_query(F.data == "category_add")
async def category_add_start(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    admin_states[callback.from_user.id] = {
        "action": "add_category"
    }

    await callback.answer()

    try:
        await callback.message.edit_text(
            "➕ <b>إضافة قسم جديد</b>\n\n"
            "أرسل اسم القسم.\n\n"
            "مثال:\n"
            "🥤 مشروبات\n\n"
            "أو اضغط /cancel للإلغاء.",
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "category_edit")
async def category_edit_start(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    await callback.answer()

    try:
        await callback.message.edit_text(
            "✏️ اختر القسم الذي تريد تعديل اسمه:",
            reply_markup=category_selection_keyboard("ce"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("ce:"))
async def category_edit_selected(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    old_name = callback.data.split(":", 1)[1]

    refresh_data()

    if old_name not in categories:
        await callback.answer("❌ القسم غير موجود", show_alert=True)
        return

    admin_states[callback.from_user.id] = {
        "action": "rename_category",
        "old_name": old_name
    }

    await callback.answer()

    try:
        await callback.message.edit_text(
            f"✏️ القسم الحالي: <b>{old_name}</b>\n\n"
            "أرسل الاسم الجديد.\n"
            "أو اضغط /cancel للإلغاء.",
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "category_delete")
async def category_delete_start(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    await callback.answer()

    try:
        await callback.message.edit_text(
            "🗑 اختر القسم الذي تريد حذفه:",
            reply_markup=category_selection_keyboard("cd"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("cd:"))
async def category_delete_selected(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    category = callback.data.split(":", 1)[1]

    refresh_data()

    if category not in categories:
        await callback.answer("❌ القسم غير موجود", show_alert=True)
        return

    product_count = len(products.get(category, {}))

    # لا نحذف قسم يحتوي منتجات مباشرة حتى لا تختفي المنتجات بالخطأ.
    if product_count > 0:
        await callback.answer(
            f"❌ لا يمكن حذف القسم لأنه يحتوي على {product_count} منتج. "
            "انقل/احذف المنتجات أولاً.",
            show_alert=True
        )
        return

    categories.remove(category)

    if category in products:
        del products[category]

    save_json(CATEGORIES_FILE, categories)
    save_json(PRODUCTS_FILE, products)

    await callback.answer(
        "🗑 تم حذف القسم",
        show_alert=True
    )

    try:
        await callback.message.edit_text(
            f"🗑 تم حذف القسم: <b>{category}</b>",
            reply_markup=category_admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


# =========================================================
# استقبال رسائل الإدارة الخاصة بالإضافة/التعديل
# =========================================================

@dp.message(Command("cancel"))
async def cancel_admin_action(message: types.Message):

    if not is_admin(message.from_user.id):
        return

    if message.from_user.id not in admin_states:
        await message.answer("لا توجد عملية قيد التنفيذ.")
        return

    admin_states.pop(message.from_user.id, None)

    await message.answer(
        "❌ تم إلغاء العملية.",
        reply_markup=main_menu()
    )

    await message.answer(
        "⚙️ لوحة الإدارة:",
        reply_markup=admin_keyboard()
    )


@dp.message(lambda m: is_admin(m.from_user.id) and m.from_user.id in admin_states)
async def admin_text_input(message: types.Message):

    uid = message.from_user.id
    state = admin_states.get(uid)

    if not state:
        return

    text = (message.text or "").strip()

    if not text:
        await message.answer("❌ أرسل نصاً صحيحاً.")
        return

    action = state.get("action")

    # -----------------------------------------------------
    # تعيين مدير مطعم
    # -----------------------------------------------------

    if action == "assign_restaurant_manager":
        if not text.isdigit():
            await message.answer("❌ Telegram ID يجب أن يكون أرقاماً فقط.")
            return

        rid = state.get("restaurant_id")
        refresh_restaurants()
        restaurant = restaurant_by_id(rid)
        if not restaurant:
            admin_states.pop(uid, None)
            await message.answer("❌ المطعم غير موجود.")
            return

        manager_id = text
        for r in restaurants:
            if str(r.get("id")) != str(rid) and str(r.get("manager_id")) == manager_id:
                await message.answer("❌ هذا الحساب مرتبط مسبقاً بمطعم آخر.")
                return

        restaurant["manager_id"] = manager_id
        restaurant["manager_name"] = None
        save_json(RESTAURANTS_FILE, restaurants)
        admin_states.pop(uid, None)

        await message.answer(
            f"✅ تم تعيين المدير للمطعم <b>{restaurant.get('name')}</b>.\n\n"
            f"👤 Telegram ID: <code>{manager_id}</code>\n\n"
            "يمكن للمدير استخدام /restaurant.",
            parse_mode="HTML"
        )
        await message.answer("🍽️ إدارة المطاعم:", reply_markup=restaurant_admin_keyboard())
        return

    # -----------------------------------------------------
    # إضافة مطعم
    # -----------------------------------------------------

    if action == "add_restaurant":
        refresh_restaurants()

        if any(r.get("name", "").strip().casefold() == text.casefold() for r in restaurants):
            await message.answer(
                "❌ هذا المطعم موجود مسبقاً.\n"
                "أرسل اسماً مختلفاً."
            )
            return

        new_restaurant = {
            "id": next_restaurant_id(),
            "name": text,
            "available": True,
            "manager_id": None,
            "manager_name": None,
        }
        restaurants.append(new_restaurant)
        save_json(RESTAURANTS_FILE, restaurants)
        refresh_restaurants()
        saved = restaurant_by_id(new_restaurant["id"])
        if not saved:
            await message.answer("❌ حصل خطأ أثناء حفظ المطعم. تأكد أن البوت يملك صلاحية الكتابة في ملفات المشروع.")
            return
        admin_states.pop(uid, None)

        await message.answer(
            f"✅ تم إضافة المطعم <b>{text}</b>.\n\n"
            f"🆔 رقم المطعم: <code>{new_restaurant['id']}</code>\n"
            "🟢 الحالة: متاح",
            parse_mode="HTML"
        )
        await message.answer(
            "🍽️ إدارة المطاعم:",
            reply_markup=restaurant_admin_keyboard()
        )
        return

    # -----------------------------------------------------
    # تعديل اسم مطعم
    # -----------------------------------------------------

    if action == "rename_restaurant":
        rid = state.get("restaurant_id")
        refresh_restaurants()
        restaurant = restaurant_by_id(rid)

        if not restaurant:
            admin_states.pop(uid, None)
            await message.answer("❌ المطعم غير موجود.")
            return

        if any(
            str(r.get("id")) != str(rid)
            and r.get("name", "").strip().casefold() == text.casefold()
            for r in restaurants
        ):
            await message.answer(
                "❌ هذا الاسم مستخدم لمطعم آخر.\n"
                "أرسل اسماً مختلفاً."
            )
            return

        old_name = restaurant.get("name")
        restaurant["name"] = text
        save_json(RESTAURANTS_FILE, restaurants)
        admin_states.pop(uid, None)

        await message.answer(
            f"✅ تم تغيير اسم المطعم من <b>{old_name}</b> إلى <b>{text}</b>.",
            parse_mode="HTML"
        )
        await message.answer(
            "🍽️ إدارة المطاعم:",
            reply_markup=restaurant_admin_keyboard()
        )
        return

    # -----------------------------------------------------
    # إضافة منتج - الاسم
    # -----------------------------------------------------

    if action == "add_product_name":

        refresh_data()

        if product_exists(text):
            await message.answer(
                "❌ هذا المنتج موجود مسبقاً.\n"
                "أرسل اسماً مختلفاً."
            )
            return

        admin_states[uid] = {
            "action": "add_product_price",
            "name": text
        }

        await message.answer(
            f"🍔 المنتج: <b>{text}</b>\n\n"
            "أرسل السعر بالأرقام فقط.\n"
            "مثال: 10000",
            parse_mode="HTML"
        )
        return

    # -----------------------------------------------------
    # إضافة منتج - السعر
    # -----------------------------------------------------

    if action == "add_product_price":

        if not text.isdigit():
            await message.answer(
                "❌ السعر يجب أن يكون أرقاماً فقط.\n"
                "مثال: 10000"
            )
            return

        price = int(text)

        if price <= 0:
            await message.answer("❌ السعر يجب أن يكون أكبر من صفر.")
            return

        admin_states[uid] = {
            "action": "add_product_category",
            "name": state["name"],
            "price": price
        }

        refresh_data()

        kb = []

        for category in categories:
            kb.append(
                [
                    InlineKeyboardButton(
                        text=category,
                        callback_data=f"addprodcat:{category}"
                    )
                ]
            )

        kb.append(
            [
                InlineKeyboardButton(
                    text="❌ إلغاء",
                    callback_data="admin_products"
                )
            ]
        )

        await message.answer(
            "📂 اختر القسم الذي تريد إضافة المنتج إليه:",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=kb
            )
        )
        return

    # -----------------------------------------------------
    # تعديل اسم منتج
    # -----------------------------------------------------

    if action == "rename_product":

        old_name = state.get("old_name")

        refresh_data()

        if not product_exists(old_name):
            admin_states.pop(uid, None)
            await message.answer("❌ المنتج القديم غير موجود.")
            return

        if product_exists(text):
            await message.answer(
                "❌ هذا الاسم مستخدم لمنتج آخر.\n"
                "أرسل اسماً مختلفاً."
            )
            return

        for category, items in products.items():
            if old_name in items:
                items[text] = items.pop(old_name)
                break

        save_json(PRODUCTS_FILE, products)
        admin_states.pop(uid, None)

        await message.answer(
            f"✅ تم تغيير اسم المنتج من "
            f"<b>{old_name}</b> إلى <b>{text}</b>.",
            parse_mode="HTML"
        )

        await message.answer(
            "🍔 إدارة المنتجات:",
            reply_markup=product_admin_keyboard()
        )
        return

    # -----------------------------------------------------
    # تغيير السعر
    # -----------------------------------------------------

    if action == "change_price":

        if not text.isdigit():
            await message.answer(
                "❌ السعر يجب أن يكون أرقاماً فقط."
            )
            return

        price = int(text)

        if price <= 0:
            await message.answer(
                "❌ السعر يجب أن يكون أكبر من صفر."
            )
            return

        name = state.get("name")

        refresh_data()

        category, old_price, available = find_product(name)

        if category is None:
            admin_states.pop(uid, None)
            await message.answer("❌ المنتج غير موجود.")
            return

        products[category][name]["price"] = price

        save_json(PRODUCTS_FILE, products)

        admin_states.pop(uid, None)

        await message.answer(
            f"✅ تم تغيير سعر <b>{name}</b>\n\n"
            f"السعر السابق: {old_price:,} د.ع\n"
            f"السعر الجديد: {price:,} د.ع",
            parse_mode="HTML"
        )

        await message.answer(
            "🍔 إدارة المنتجات:",
            reply_markup=product_admin_keyboard()
        )
        return

    # -----------------------------------------------------
    # إضافة قسم
    # -----------------------------------------------------

    if action == "add_category":

        refresh_data()

        if text in categories:
            await message.answer(
                "❌ هذا القسم موجود مسبقاً.\n"
                "أرسل اسماً مختلفاً."
            )
            return

        categories.append(text)
        products[text] = {}

        save_json(CATEGORIES_FILE, categories)
        save_json(PRODUCTS_FILE, products)

        admin_states.pop(uid, None)

        await message.answer(
            f"✅ تم إضافة القسم <b>{text}</b>.",
            parse_mode="HTML"
        )

        await message.answer(
            "📂 إدارة الأقسام:",
            reply_markup=category_admin_keyboard()
        )
        return

    # -----------------------------------------------------
    # تعديل اسم قسم
    # -----------------------------------------------------

    if action == "rename_category":

        old_name = state.get("old_name")

        refresh_data()

        if old_name not in categories:
            admin_states.pop(uid, None)
            await message.answer("❌ القسم غير موجود.")
            return

        if text in categories:
            await message.answer(
                "❌ هذا الاسم مستخدم لقسم آخر.\n"
                "أرسل اسماً مختلفاً."
            )
            return

        index = categories.index(old_name)
        categories[index] = text

        products[text] = products.pop(old_name)

        save_json(CATEGORIES_FILE, categories)
        save_json(PRODUCTS_FILE, products)

        # تحديث سلات المستخدمين إذا كان المنتج نفسه لم يتغير
        # لا حاجة لتغيير أسماء المنتجات داخل السلة.

        admin_states.pop(uid, None)

        await message.answer(
            f"✅ تم تغيير اسم القسم من "
            f"<b>{old_name}</b> إلى <b>{text}</b>.",
            parse_mode="HTML"
        )

        await message.answer(
            "📂 إدارة الأقسام:",
            reply_markup=category_admin_keyboard()
        )
        return

    await message.answer(
        "❌ لم أفهم العملية.\n"
        "اضغط /cancel ثم ابدأ من جديد."
    )


@dp.callback_query(F.data.startswith("addprodcat:"))
async def add_product_category_selected(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer(
            "❌ غير مسموح",
            show_alert=True
        )
        return

    uid = callback.from_user.id
    category = callback.data.split(":", 1)[1]

    state = admin_states.get(uid)

    if not state or state.get("action") != "add_product_category":
        await callback.answer(
            "❌ انتهت عملية الإضافة.",
            show_alert=True
        )
        return

    refresh_data()

    if category not in categories:
        await callback.answer(
            "❌ القسم غير موجود.",
            show_alert=True
        )
        return

    name = state["name"]
    price = int(state["price"])

    products.setdefault(category, {})

    products[category][name] = {
        "price": price,
        "available": True
    }

    save_json(PRODUCTS_FILE, products)

    admin_states.pop(uid, None)

    await callback.answer(
        "✅ تم إضافة المنتج",
        show_alert=True
    )

    try:
        await callback.message.edit_text(
            f"✅ <b>تم إضافة المنتج</b>\n\n"
            f"🍔 الاسم: {name}\n"
            f"💰 السعر: {price:,} د.ع\n"
            f"📂 القسم: {category}\n"
            f"🟢 الحالة: متاح",
            reply_markup=product_admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


# =========================================================
# إدارة المطاعم
# =========================================================

@dp.callback_query(F.data == "admin_restaurants")
async def admin_restaurants(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    admin_states.pop(callback.from_user.id, None)
    refresh_restaurants()
    await callback.answer()

    try:
        await callback.message.edit_text(
            "🍽️ <b>إدارة المطاعم</b>\n\n"
            f"عدد المطاعم: <b>{len(restaurants)}</b>\n\n"
            "اختر العملية:",
            reply_markup=restaurant_admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "restaurant_manager")
async def restaurant_manager_start(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    refresh_restaurants()
    if not restaurants:
        await callback.answer("❌ لا توجد مطاعم", show_alert=True)
        return

    await callback.answer()
    try:
        await callback.message.edit_text(
            "👤 <b>تعيين مدير مطعم</b>\n\nاختر المطعم:",
            reply_markup=restaurant_selection_keyboard("rmassign"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("rmassign:"))
async def restaurant_manager_selected(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    rid = callback.data.split(":", 1)[1]
    restaurant = restaurant_by_id(rid)
    if not restaurant:
        await callback.answer("❌ المطعم غير موجود", show_alert=True)
        return

    admin_states[callback.from_user.id] = {
        "action": "assign_restaurant_manager",
        "restaurant_id": rid
    }
    await callback.answer()
    await callback.message.edit_text(
        f"👤 المطعم: <b>{restaurant.get('name')}</b>\n\n"
        "أرسل <b>Telegram ID</b> لحساب مدير المطعم.\n\n"
        "مثال: <code>123456789</code>\n\n"
        "أرسل /cancel للإلغاء.",
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "restaurant_list")
async def restaurant_list(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    refresh_restaurants()
    lines = ["📋 <b>قائمة المطاعم</b>", ""]

    if not restaurants:
        lines.append("لا توجد مطاعم حالياً.")
    else:
        for index, restaurant in enumerate(restaurants, 1):
            status = "🟢 متاح" if restaurant.get("available", True) else "🔴 مخفي"
            manager_id = restaurant.get("manager_id")
            manager = restaurant.get("manager_name") or (f"ID: {manager_id}" if manager_id else "غير معيّن")
            lines.append(
                f"{index}. <b>{restaurant.get('name')}</b> — {status}\n"
                f"   👤 المدير: {manager}"
            )

    await callback.answer()
    try:
        await callback.message.edit_text(
            "\n".join(lines),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[
                    InlineKeyboardButton(
                        text="🔙 إدارة المطاعم",
                        callback_data="admin_restaurants"
                    )
                ]]
            ),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "restaurant_add")
async def restaurant_add_start(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    admin_states[callback.from_user.id] = {
        "action": "add_restaurant"
    }
    await callback.answer()

    try:
        await callback.message.edit_text(
            "➕ <b>إضافة مطعم جديد</b>\n\n"
            "أرسل اسم المطعم.\n\n"
            "مثال:\n"
            "مطعم النجوم\n\n"
            "أو اضغط /cancel للإلغاء.",
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "restaurant_edit")
async def restaurant_edit_start(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    refresh_restaurants()
    if not restaurants:
        await callback.answer("❌ لا توجد مطاعم للتعديل", show_alert=True)
        return

    await callback.answer()
    try:
        await callback.message.edit_text(
            "✏️ <b>اختر المطعم الذي تريد تعديل اسمه:</b>",
            reply_markup=restaurant_selection_keyboard("re"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("re:"))
async def restaurant_edit_selected(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    rid = callback.data.split(":", 1)[1]
    restaurant = restaurant_by_id(rid)
    if not restaurant:
        await callback.answer("❌ المطعم غير موجود", show_alert=True)
        return

    admin_states[callback.from_user.id] = {
        "action": "rename_restaurant",
        "restaurant_id": rid
    }
    await callback.answer()

    try:
        await callback.message.edit_text(
            f"✏️ المطعم الحالي: <b>{restaurant.get('name')}</b>\n\n"
            "أرسل الاسم الجديد.\n\n"
            "أو اضغط /cancel للإلغاء.",
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "restaurant_toggle")
async def restaurant_toggle_start(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    refresh_restaurants()
    if not restaurants:
        await callback.answer("❌ لا توجد مطاعم", show_alert=True)
        return

    await callback.answer()
    try:
        await callback.message.edit_text(
            "🟢🔴 <b>اختر المطعم لإخفائه أو إظهاره:</b>",
            reply_markup=restaurant_selection_keyboard("rt"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("rt:"))
async def restaurant_toggle_selected(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    rid = callback.data.split(":", 1)[1]
    refresh_restaurants()
    restaurant = restaurant_by_id(rid)
    if not restaurant:
        await callback.answer("❌ المطعم غير موجود", show_alert=True)
        return

    restaurant["available"] = not bool(restaurant.get("available", True))
    save_json(RESTAURANTS_FILE, restaurants)

    status = "🟢 أصبح متاحاً" if restaurant["available"] else "🔴 تم إخفاؤه"
    await callback.answer(f"✅ {status}", show_alert=True)

    try:
        await callback.message.edit_text(
            f"🍽️ <b>{restaurant.get('name')}</b>\n\n"
            f"الحالة: {status}",
            reply_markup=restaurant_admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data == "restaurant_delete")
async def restaurant_delete_start(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    refresh_restaurants()
    if not restaurants:
        await callback.answer("❌ لا توجد مطاعم للحذف", show_alert=True)
        return

    await callback.answer()
    try:
        await callback.message.edit_text(
            "🗑 <b>اختر المطعم الذي تريد حذفه:</b>",
            reply_markup=restaurant_selection_keyboard("rd"),
            parse_mode="HTML"
        )
    except Exception:
        pass


@dp.callback_query(F.data.startswith("rd:"))
async def restaurant_delete_selected(callback: types.CallbackQuery):
    if not is_admin(callback.from_user.id):
        await callback.answer("❌ غير مسموح", show_alert=True)
        return

    rid = callback.data.split(":", 1)[1]
    refresh_restaurants()
    restaurant = restaurant_by_id(rid)
    if not restaurant:
        await callback.answer("❌ المطعم غير موجود", show_alert=True)
        return

    name = restaurant.get("name", "المطعم")
    restaurants[:] = [r for r in restaurants if str(r.get("id")) != str(rid)]
    save_json(RESTAURANTS_FILE, restaurants)

    await callback.answer("🗑 تم حذف المطعم", show_alert=True)
    try:
        await callback.message.edit_text(
            f"🗑 تم حذف المطعم: <b>{name}</b>",
            reply_markup=restaurant_admin_keyboard(),
            parse_mode="HTML"
        )
    except Exception:
        pass


# =========================================================
# لوحة مدير المطعم - الأساس والصلاحيات
# =========================================================

async def manager_guard(callback, rid):
    if is_admin(callback.from_user.id):
        return True
    restaurant = restaurant_for_manager(callback.from_user.id)
    if not restaurant or str(restaurant.get("id")) != str(rid):
        await callback.answer("❌ غير مسموح لهذا المطعم", show_alert=True)
        return False
    return True


# =========================================================
# أدوات مدير المطعم: منيو وطلبات وإحصائيات
# =========================================================

def manager_categories_keyboard(rid, prefix="mcat"):
    menu = restaurant_menu(rid)
    rows = [[InlineKeyboardButton(text=f"📂 {c}", callback_data=f"{prefix}:{rid}:{i}")]
            for i, c in enumerate(menu.keys())]
    return InlineKeyboardMarkup(inline_keyboard=rows or [[InlineKeyboardButton(text="لا توجد أقسام", callback_data="noop")]])


def manager_products_keyboard(rid, category):
    menu = restaurant_menu(rid)
    rows = []
    for name in menu.get(category, {}):
        rows.append([InlineKeyboardButton(text=f"🍔 {name}", callback_data=f"mprodview:{rid}:{category}:{name}")])
    rows.append([InlineKeyboardButton(text="➕ إضافة وجبة", callback_data=f"mprodadd:{rid}:{category}")])
    rows.append([InlineKeyboardButton(text="🔙 لوحة المطعم", callback_data=f"rm_products:{rid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def manager_orders_keyboard(rid):
    orders = [o for o in load_orders() if str(o.get("restaurant_id")) == str(rid)]
    rows=[]
    for o in reversed(orders):
        rows.append([InlineKeyboardButton(text=f"📦 #{o.get('id')} — {STATUS_LABELS.get(o.get('status','new'))}", callback_data=f"morder:{o.get('id')}")])
    rows.append([InlineKeyboardButton(text="🔙 لوحة المطعم", callback_data=f"rm_home:{rid}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


@dp.callback_query(F.data.startswith("rm_home:"))
async def manager_home_callback(callback: types.CallbackQuery):
    rid=callback.data.split(":",1)[1]
    if not await manager_guard(callback,rid): return
    r=restaurant_by_id(rid)
    await callback.answer()
    await callback.message.edit_text(f"🍽️ <b>لوحة {r.get('name')}</b>\n\nاختر العملية:", reply_markup=restaurant_manager_keyboard(r), parse_mode="HTML")


@dp.callback_query(F.data.startswith("rm_orders:"))
async def manager_orders(callback: types.CallbackQuery):
    rid=callback.data.split(":",1)[1]
    if not await manager_guard(callback,rid): return
    orders=[o for o in load_orders() if str(o.get("restaurant_id"))==str(rid)]
    await callback.answer()
    await callback.message.edit_text(f"📦 <b>طلبات المطعم</b>\n\nعدد الطلبات: <b>{len(orders)}</b>", reply_markup=manager_orders_keyboard(rid), parse_mode="HTML")


@dp.callback_query(F.data.startswith("morder:"))
async def manager_view_order(
    callback: types.CallbackQuery, acknowledge=True, order_id=None
):
    oid = (
        str(order_id)
        if order_id is not None
        else callback.data.split(":", 1)[1]
    )
    order=find_order(oid)
    if not order or not await manager_guard(callback, order.get("restaurant_id")): return
    rid=str(order.get("restaurant_id"))
    kb=manager_web_order_keyboard(
        oid,
        order.get("status", "new"),
        restaurant_id=rid,
        include_view=False,
    )
    if acknowledge:
        await callback.answer()
    await callback.message.edit_text(format_order(order),reply_markup=kb,parse_mode="HTML")


@dp.callback_query(F.data.startswith("mstatus:"))
async def manager_change_status(callback: types.CallbackQuery):
    _,oid,status=callback.data.split(":",2)
    order=find_order(oid)
    if not order or not await manager_guard(callback,order.get("restaurant_id")): return
    if status not in STATUS_LABELS:
        await callback.answer("❌ حالة الطلب غير مدعومة", show_alert=True)
        return
    try:
        order = update_order_status(
            oid,
            status,
            restaurant_id=order.get("restaurant_id"),
            queue_notification=False,
        )
    except InvalidOrderStatusTransition as exc:
        await callback.answer(
            order_status_transition_message(exc), show_alert=True
        )
        current = find_order(oid)
        if current:
            await callback.message.edit_text(
                format_order(current),
                reply_markup=manager_web_order_keyboard(
                    oid,
                    current.get("status", "new"),
                    restaurant_id=current.get("restaurant_id"),
                    include_view=False,
                ),
                parse_mode="HTML",
            )
        return
    if not order:
        await callback.answer("❌ الطلب غير موجود", show_alert=True)
        return
    await notify_customer(order,status)
    await callback.answer("✅ تم تحديث حالة الطلب")
    await manager_view_order(callback, acknowledge=False, order_id=oid)


@dp.callback_query(F.data.startswith("rm_stats:"))
async def manager_stats(callback: types.CallbackQuery):
    rid=callback.data.split(":",1)[1]
    if not await manager_guard(callback,rid): return
    orders=[o for o in load_orders() if str(o.get("restaurant_id"))==str(rid)]
    completed=[o for o in orders if o.get("status")=="completed"]
    sales=sum(calculate_order_total(o) for o in completed)
    menu=restaurant_menu(rid)
    products_count=sum(len(x) for x in menu.values())
    await callback.answer()
    await callback.message.edit_text(f"📊 <b>إحصائيات المطعم</b>\n\n📦 الطلبات: <b>{len(orders)}</b>\n✅ المكتملة: <b>{len(completed)}</b>\n💰 المبيعات المكتملة: <b>{sales:,} د.ع</b>\n📂 الأقسام: <b>{len(menu)}</b>\n🍔 الوجبات: <b>{products_count}</b>",reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 لوحة المطعم",callback_data=f"rm_home:{rid}")]]),parse_mode="HTML")


@dp.callback_query(F.data.startswith("rm_products:"))
async def manager_products(callback: types.CallbackQuery):
    rid=callback.data.split(":",1)[1]
    if not await manager_guard(callback,rid): return
    menu=restaurant_menu(rid)
    rows=[[InlineKeyboardButton(text=f"📂 {c}",callback_data=f"mcat:{rid}:{i}")] for i,c in enumerate(menu)]
    rows.append([InlineKeyboardButton(text="➕ إضافة قسم",callback_data=f"mcatadd:{rid}")])
    rows.append([InlineKeyboardButton(text="🔙 لوحة المطعم",callback_data=f"rm_home:{rid}")])
    await callback.answer()
    await callback.message.edit_text("🍔 <b>إدارة وجبات المطعم</b>\n\nاختر القسم:",reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),parse_mode="HTML")


@dp.callback_query(F.data.startswith("mcat:"))
async def manager_category_products(callback: types.CallbackQuery):
    _,rid,idx=callback.data.split(":",2)
    if not await manager_guard(callback,rid): return
    menu=restaurant_menu(rid)
    cats=list(menu.keys())
    if not idx.isdigit() or int(idx)>=len(cats): await callback.answer("❌ القسم غير موجود",show_alert=True); return
    cat=cats[int(idx)]
    await callback.answer()
    await callback.message.edit_text(f"📂 <b>{cat}</b>\n\nاختر الوجبة:",reply_markup=manager_products_keyboard(rid,cat),parse_mode="HTML")


@dp.callback_query(F.data.startswith("mprodview:"))
async def manager_product_view(callback: types.CallbackQuery):
    _,rid,cat,name=callback.data.split(":",3)
    if not await manager_guard(callback,rid): return
    menu=restaurant_menu(rid)
    info=menu.get(cat,{}).get(name)
    if info is None: await callback.answer("❌ الوجبة غير موجودة",show_alert=True); return
    price=int(info.get("price",0)) if isinstance(info,dict) else int(info)
    available=bool(info.get("available",True)) if isinstance(info,dict) else True
    kb=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="✏️ تغيير السعر",callback_data=f"mprice:{rid}:{cat}:{name}")],
        [InlineKeyboardButton(text="🟢 إخفاء/إظهار",callback_data=f"mtoggle:{rid}:{cat}:{name}")],
        [InlineKeyboardButton(text="🗑 حذف",callback_data=f"mdelete:{rid}:{cat}:{name}")],
        [InlineKeyboardButton(text="🔙 رجوع",callback_data=f"mcat:{rid}:{list(menu).index(cat)}")],
    ])
    await callback.answer()
    await callback.message.edit_text(f"🍔 <b>{name}</b>\n\n💰 السعر: <b>{price:,} د.ع</b>\n📌 الحالة: {'🟢 متاح' if available else '🔴 مخفي'}",reply_markup=kb,parse_mode="HTML")


@dp.callback_query(F.data.startswith("mprice:"))
async def manager_price_start(callback: types.CallbackQuery):
    _,rid,cat,name=callback.data.split(":",3)
    if not await manager_guard(callback,rid): return
    admin_states[callback.from_user.id]={"action":"manager_price","restaurant_id":rid,"category":cat,"name":name}
    await callback.answer()
    await callback.message.edit_text("💰 أرسل السعر الجديد بالأرقام فقط.\n/cancel للإلغاء")


@dp.callback_query(F.data.startswith("mtoggle:"))
async def manager_toggle(callback: types.CallbackQuery):
    _,rid,cat,name=callback.data.split(":",3)
    if not await manager_guard(callback,rid): return
    menu=restaurant_menu(rid); info=menu.get(cat,{}).get(name)
    if info is None: await callback.answer("❌ غير موجود",show_alert=True); return
    if not isinstance(info,dict): info={"price":int(info),"available":True}; menu[cat][name]=info
    info["available"]=not bool(info.get("available",True)); save_restaurant_menus()
    await callback.answer("✅ تم التحديث")
    await manager_product_view(callback)


@dp.callback_query(F.data.startswith("mdelete:"))
async def manager_delete(callback: types.CallbackQuery):
    _,rid,cat,name=callback.data.split(":",3)
    if not await manager_guard(callback,rid): return
    menu=restaurant_menu(rid)
    if name not in menu.get(cat,{}): await callback.answer("❌ غير موجود",show_alert=True); return
    del menu[cat][name]; save_restaurant_menus()
    await callback.answer("🗑 تم حذف الوجبة")
    await callback.message.edit_text(
        "🗑 تم حذف الوجبة.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(text="🔙 إدارة الوجبات", callback_data=f"rm_products:{rid}")
        ]])
    )


@dp.callback_query(F.data.startswith("mcatadd:"))
async def manager_category_add_start(callback: types.CallbackQuery):
    rid=callback.data.split(":",1)[1]
    if not await manager_guard(callback,rid): return
    admin_states[callback.from_user.id]={"action":"manager_add_category","restaurant_id":rid}
    await callback.answer(); await callback.message.edit_text("📂 أرسل اسم القسم الجديد:\n/cancel للإلغاء")


@dp.callback_query(F.data.startswith("mprodadd:"))
async def manager_product_add_start(callback: types.CallbackQuery):
    _,rid,cat=callback.data.split(":",2)
    if not await manager_guard(callback,rid): return
    admin_states[callback.from_user.id]={"action":"manager_add_product_name","restaurant_id":rid,"category":cat}
    await callback.answer(); await callback.message.edit_text("🍔 أرسل اسم الوجبة الجديدة:")


@dp.message(lambda m: m.from_user.id in admin_states and admin_states[m.from_user.id].get("action","").startswith("manager_"))
async def manager_text_input(message: types.Message):
    uid=message.from_user.id; state=admin_states.get(uid); text=(message.text or "").strip()
    if not text: return
    if text=="/cancel":
        admin_states.pop(uid,None); await message.answer("❌ تم الإلغاء."); return
    rid=state.get("restaurant_id")
    restaurant=restaurant_for_manager(uid)
    if not restaurant or str(restaurant.get("id"))!=str(rid):
        admin_states.pop(uid,None); await message.answer("❌ غير مسموح."); return
    menu=restaurant_menu(rid); action=state.get("action")
    if action=="manager_price":
        if not text.isdigit() or int(text)<=0: await message.answer("❌ أرسل سعراً صحيحاً."); return
        menu[state["category"]][state["name"]]={"price":int(text),"available":True}; save_restaurant_menus(); admin_states.pop(uid,None)
        await message.answer("✅ تم تغيير السعر.",reply_markup=restaurant_manager_keyboard(restaurant)); return
    if action=="manager_add_category":
        if text in menu: await message.answer("❌ القسم موجود."); return
        menu[text]={}; save_restaurant_menus(); admin_states.pop(uid,None); await message.answer("✅ تم إضافة القسم.",reply_markup=restaurant_manager_keyboard(restaurant)); return
    if action=="manager_add_product_name":
        cat=state["category"]
        if text in menu.get(cat,{}): await message.answer("❌ الوجبة موجودة."); return
        state["name"]=text; state["action"]="manager_add_product_price"; admin_states[uid]=state
        await message.answer("💰 أرسل سعر الوجبة بالأرقام فقط:"); return
    if action=="manager_add_product_price":
        if not text.isdigit() or int(text)<=0: await message.answer("❌ أرسل سعراً صحيحاً."); return
        cat=state["category"]; name=state["name"]; menu.setdefault(cat,{})[name]={"price":int(text),"available":True}; save_restaurant_menus(); admin_states.pop(uid,None); await message.answer("✅ تم إضافة الوجبة.",reply_markup=restaurant_manager_keyboard(restaurant)); return


# =========================================================
# الإحصائيات
# =========================================================

@dp.callback_query(F.data == "admin_stats")
async def admin_stats(callback: types.CallbackQuery):

    if not is_admin(callback.from_user.id):
        await callback.answer(
            "❌ غير مسموح",
            show_alert=True
        )
        return

    orders = load_orders()

    total_orders = len(orders)

    new_count = 0
    preparing_count = 0
    ready_count = 0
    completed_count = 0
    cancelled_count = 0

    total_sales = 0

    for order in orders:

        status = order.get(
            "status",
            "new"
        )

        if status == "new":
            new_count += 1

        elif status == "preparing":
            preparing_count += 1

        elif status == "ready":
            ready_count += 1

        elif status == "completed":
            completed_count += 1
            total_sales += calculate_order_total(order)

        elif status == "cancelled":
            cancelled_count += 1

    refresh_data()

    total_products = sum(
        len(items)
        for items in products.values()
    )

    available_products = 0

    for items in products.values():
        for info in items.values():
            if isinstance(info, dict):
                if info.get("available", True):
                    available_products += 1
            else:
                available_products += 1

    text = (
        "📊 <b>إحصائيات FoodoralQ</b>\n\n"
        f"📦 إجمالي الطلبات: <b>{total_orders}</b>\n\n"
        f"🆕 الجديدة: <b>{new_count}</b>\n"
        f"🍳 قيد التحضير: <b>{preparing_count}</b>\n"
        f"🚚 الجاهزة: <b>{ready_count}</b>\n"
        f"✅ المكتملة: <b>{completed_count}</b>\n"
        f"❌ المرفوضة: <b>{cancelled_count}</b>\n\n"
        f"💰 المبيعات المكتملة:\n"
        f"<b>{total_sales:,} د.ع</b>\n\n"
        f"📂 عدد الأقسام: <b>{len(categories)}</b>\n"
        f"🍔 عدد المنتجات: <b>{total_products}</b>\n"
        f"🟢 المنتجات المتاحة: <b>{available_products}</b>"
    )

    await callback.answer()

    try:
        await callback.message.edit_text(
            text,
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text="🔙 لوحة الإدارة",
                            callback_data="admin_home"
                        )
                    ]
                ]
            ),
            parse_mode="HTML"
        )
    except Exception:
        pass


# =========================================================
# منيو الزبون
# =========================================================

@dp.message(lambda m: m.text == "🍽️ اختيار المطعم")
async def choose_restaurant_menu(message: types.Message):
    init(message.from_user.id)
    await message.answer(
        "🍽️ <b>اختر المطعم أولاً:</b>",
        reply_markup=customer_restaurants_keyboard(),
        parse_mode="HTML"
    )


@dp.message(lambda m: m.text == "📖 المنيو")
async def menu(message: types.Message):
    init(message.from_user.id)
    rid = users[message.from_user.id].get("current_restaurant_id")
    if not rid:
        await message.answer(
            "⚠️ يجب اختيار المطعم أولاً.",
            reply_markup=customer_restaurants_keyboard()
        )
        return
    restaurant = restaurant_by_id(rid)
    if not restaurant or not restaurant.get("available", True):
        users[message.from_user.id]["current_restaurant_id"] = None
        await message.answer("⚠️ المطعم غير متاح حالياً. اختر مطعماً آخر.", reply_markup=customer_restaurants_keyboard())
        return
    await message.answer(
        f"🍽️ <b>{restaurant.get('name')}</b>\n\n📂 اختر القسم:",
        reply_markup=restaurant_categories_keyboard(rid),
        parse_mode="HTML"
    )


@dp.callback_query(F.data.startswith("choose_restaurant:"))
async def choose_restaurant(callback: types.CallbackQuery):
    uid = callback.from_user.id
    init(uid)
    rid = callback.data.split(":", 1)[1]
    restaurant = restaurant_by_id(rid)
    if not restaurant or not restaurant.get("available", True):
        await callback.answer("❌ المطعم غير متاح", show_alert=True)
        return

    # لا نسمح بتغيير المطعم أثناء وجود سلة لطلب مطعم آخر.
    current = users[uid].get("current_restaurant_id")
    if users[uid].get("cart") and current and str(current) != str(rid):
        await callback.answer("❌ أفرغ السلة أولاً قبل اختيار مطعم آخر", show_alert=True)
        return

    users[uid]["current_restaurant_id"] = str(rid)
    users[uid]["page"] = "restaurant_selected"
    users[uid]["current_category"] = None
    await callback.answer("✅ تم اختيار المطعم")
    await callback.message.answer(
        f"🍽️ تم اختيار <b>{restaurant.get('name')}</b>\n\n📖 اضغط (المنيو) لعرض منيو هذا المطعم.",
        reply_markup=main_menu(),
        parse_mode="HTML"
    )


@dp.message(lambda m: m.text == "🔙 رجوع للمطاعم")
async def back_to_restaurants(message: types.Message):
    init(message.from_user.id)
    await message.answer("🍽️ اختر المطعم:", reply_markup=customer_restaurants_keyboard())


@dp.message(lambda m: m.text and m.from_user.id in users and users[m.from_user.id].get("current_restaurant_id") and m.text in restaurant_menu(users[m.from_user.id].get("current_restaurant_id")))
async def show_restaurant_products(message: types.Message):
    uid = message.from_user.id
    init(uid)
    rid = users[uid].get("current_restaurant_id")
    menu_data = restaurant_menu(rid)
    cat = message.text
    if cat not in menu_data:
        await message.answer("❌ هذا القسم غير متوفر.")
        return

    users[uid]["page"] = "products"
    users[uid]["current_category"] = cat
    kb = []
    visible = 0
    for item, info in menu_data[cat].items():
        available = bool(info.get("available", True)) if isinstance(info, dict) else True
        if not available:
            continue
        # إظهار اسم الوجبة مع سعرها في منيو الزبون
        if isinstance(info, dict):
            try:
                price = int(info.get("price", 0))
            except Exception:
                price = 0
        else:
            try:
                price = int(info)
            except Exception:
                price = 0

        kb.append([KeyboardButton(text=f"➕ {item} — {price:,} د.ع")])
        visible += 1
    if not visible:
        kb.append([KeyboardButton(text="لا توجد منتجات متاحة حالياً")])
    kb.append([KeyboardButton(text="🛒 السلة")])
    kb.append([KeyboardButton(text="🔙 رجوع")])
    await message.answer(f"📂 قسم {cat}", reply_markup=ReplyKeyboardMarkup(keyboard=kb, resize_keyboard=True))


# =========================================================
# إضافة منتج للسلة
# =========================================================

@dp.message(lambda m: m.text and m.text.startswith("➕ "))
async def add(message: types.Message):

    uid = message.from_user.id

    init(uid)

    item = message.text.replace(
        "➕ ",
        "",
        1
    ).strip()

    # إذا كان زر المنيو بالشكل: ➕ اسم الوجبة — 12,000 د.ع
    # نأخذ اسم الوجبة فقط حتى يبقى البحث والسلة متوافقين.
    if " — " in item:
        item = item.rsplit(" — ", 1)[0].strip()

    rid = users[uid].get("current_restaurant_id")
    category, price, available = find_restaurant_product(rid, item) if rid else find_product(item)

    if category is None:
        await message.answer("❌ هذا المنتج غير موجود.")
        return

    if not available:
        await message.answer(
            "❌ هذا المنتج غير متوفر حالياً."
        )
        return

    users[uid]["cart"][item] = (
        users[uid]["cart"].get(item, 0) + 1
    )

    qty = users[uid]["cart"][item]

    await message.answer(
        f"✅ تمت إضافة <b>{item}</b>\n"
        f"الكمية الحالية: <b>{qty}</b>",
        parse_mode="HTML"
    )


# =========================================================
# السلة
# =========================================================

@dp.message(lambda m: m.text == "🛒 السلة")
async def cart(message: types.Message):

    uid = message.from_user.id

    init(uid)

    users[uid]["page"] = "cart"

    cart_data = users[uid]["cart"]

    if not cart_data:

        await message.answer(
            "🛒 السلة فارغة"
        )

        return

    refresh_data()

    text = "🛒 <b>سلتك:</b>\n\n"

    total = 0

    for item, qty in cart_data.items():

        rid = users[uid].get("current_restaurant_id")
        category, price, available = find_restaurant_product(rid, item) if rid else find_product(item)

        if category is None:
            continue

        item_total = price * qty

        text += (
            f"• {item} × {qty} "
            f"= {item_total:,} د.ع\n"
        )

        total += item_total

    text += (
        f"\n💰 <b>المجموع: "
        f"{total:,} د.ع</b>"
    )

    kb = ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(
                    text="➕➖ تعديل"
                )
            ],
            [
                KeyboardButton(
                    text="🗑 حذف عنصر"
                )
            ],
            [
                KeyboardButton(
                    text="🗑 إفراغ السلة"
                )
            ],
            [
                KeyboardButton(
                    text="📦 تأكيد الطلب"
                )
            ],
            [
                KeyboardButton(
                    text="🔙 رجوع"
                )
            ],
        ],
        resize_keyboard=True
    )

    await message.answer(
        text,
        reply_markup=kb,
        parse_mode="HTML"
    )


# =========================================================
# إفراغ السلة
# =========================================================

@dp.message(lambda m: m.text == "🗑 إفراغ السلة")
async def clear_cart(message: types.Message):

    uid = message.from_user.id

    init(uid)

    users[uid]["cart"] = {}

    await message.answer(
        "✅ تم إفراغ السلة"
    )


# =========================================================
# تعديل الكمية
# =========================================================

@dp.message(lambda m: m.text == "➕➖ تعديل")
async def edit(message: types.Message):

    await message.answer(
        "✏️ اكتب التعديل بهذا الشكل:\n\n"
        "اسم المنتج +1\n"
        "أو\n"
        "اسم المنتج -1\n\n"
        "مثال:\n"
        "بيتزا لحم +1"
    )


@dp.message(
    lambda m:
    m.text
    and (
        "+" in m.text
        or "-" in m.text
    )
)
async def change(message: types.Message):

    uid = message.from_user.id

    init(uid)

    try:

        parts = message.text.split()

        name = " ".join(parts[:-1])

        change_amount = int(parts[-1])

        if name not in users[uid]["cart"]:
            await message.answer(
                "❌ هذا المنتج غير موجود في السلة."
            )
            return

        users[uid]["cart"][name] += change_amount

        if users[uid]["cart"][name] <= 0:
            del users[uid]["cart"][name]

        await message.answer(
            "✅ تم تعديل الكمية."
        )

    except Exception:

        await message.answer(
            "❌ الصيغة غير صحيحة.\n\n"
            "مثال:\n"
            "بيتزا لحم +1"
        )


# =========================================================
# حذف عنصر
# =========================================================

@dp.message(lambda m: m.text == "🗑 حذف عنصر")
async def delete_item(message: types.Message):

    await message.answer(
        "🗑 اكتب اسم المنتج الذي تريد حذفه."
    )


@dp.message(
    lambda m:
    m.text
    and (
        product_exists(m.text)
        or (m.from_user.id in users and users[m.from_user.id].get("current_restaurant_id") and find_restaurant_product(users[m.from_user.id].get("current_restaurant_id"), m.text)[0] is not None)
    )
)
async def remove(message: types.Message):

    uid = message.from_user.id

    init(uid)

    if message.text in users[uid]["cart"]:

        del users[uid]["cart"][message.text]

        await message.answer(
            f"🗑 تم حذف {message.text}"
        )

    else:

        await message.answer(
            "❌ هذا المنتج غير موجود في السلة."
        )


# =========================================================
# تأكيد الطلب
# =========================================================

@dp.message(lambda m: m.text == "📦 تأكيد الطلب")
async def ask_phone(message: types.Message):

    uid = message.from_user.id

    init(uid)

    if not users[uid]["cart"]:

        await message.answer(
            "🛒 السلة فارغة"
        )

        return

    # منع إرسال منتج أصبح مخفياً بعد إضافته للسلة
    unavailable_items = []
    rid = users[uid].get("current_restaurant_id")

    for item in users[uid]["cart"]:
        category, price, available = find_restaurant_product(rid, item) if rid else find_product(item)

        if category is None or not available:
            unavailable_items.append(item)

    if unavailable_items:
        text = (
            "❌ بعض المنتجات في سلتك لم تعد متوفرة:\n\n"
        )

        for item in unavailable_items:
            text += f"• {item}\n"

        text += (
            "\nاحذفها من السلة أو عدّل الطلب ثم حاول مرة أخرى."
        )

        await message.answer(text)
        return

    users[uid]["step"] = "phone"

    await message.answer(
        "📱 أرسل رقم الهاتف الآن:"
    )


# =========================================================
# استقبال رقم الهاتف
# =========================================================

@dp.message(lambda m: m.text and m.text.isdigit())
async def phone(message: types.Message):

    uid = message.from_user.id

    init(uid)

    if users[uid]["step"] != "phone":
        return

    users[uid]["phone"] = message.text

    users[uid]["step"] = "location"

    await message.answer(
        "📍 اضغط الزر أدناه لإرسال موقعك:",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[
                [
                    KeyboardButton(
                        text="📍 إرسال الموقع",
                        request_location=True
                    )
                ],
                [
                    KeyboardButton(
                        text="🔙 رجوع"
                    )
                ],
            ],
            resize_keyboard=True
        )
    )


def manager_web_order_keyboard(
    order_id, status="new", restaurant_id=None, include_view=True
):
    rows = order_status_action_rows(order_id, status, manager=True)
    rows.append(
        [
            InlineKeyboardButton(
                text="✏️ تعديل الطلب",
                callback_data=f"edit_order:{order_id}",
            )
        ]
    )
    if include_view:
        rows.append(
            [
                InlineKeyboardButton(
                    text="📦 عرض الطلب",
                    callback_data=f"morder:{order_id}",
                )
            ]
        )
    elif restaurant_id is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    text="🔙 الطلبات",
                    callback_data=f"rm_orders:{restaurant_id}",
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def load_orders_strict_for_web():
    try:
        return load_orders()
    except Exception as exc:
        raise RuntimeError("could not safely read stored orders") from exc


def find_web_order(submission_id):
    for order in load_orders_strict_for_web():
        if order.get("web_submission_id") == submission_id:
            return order
    return None


def verify_queued_order_quote(queued_payload):
    payload = {
        "restaurant_id": queued_payload.get("restaurant_id"),
        "customer_name": queued_payload.get("customer_name"),
        "phone": queued_payload.get("phone"),
        "location": queued_payload.get("location"),
        "address": queued_payload.get("address"),
        "delivery_method": queued_payload.get("delivery_method", "delivery"),
        "payment_method": queued_payload.get("payment_method", "cash"),
        "notes": queued_payload.get("notes"),
        "items": [
            {
                "category": item.get("category"),
                "name": item.get("name"),
                "qty": item.get("qty"),
            }
            for item in queued_payload.get("items", [])
        ],
        "consent": True,
    }
    current = validate_web_order(payload)
    expected_items = [
        (
            item.get("category"),
            item.get("name"),
            item.get("qty"),
            item.get("unit_price"),
        )
        for item in queued_payload.get("items", [])
    ]
    current_items = [
        (
            item["category"],
            item["name"],
            item["qty"],
            item["unit_price"],
        )
        for item in current["items"]
    ]
    if (
        current_items != expected_items
        or current["total"] != queued_payload.get("total")
    ):
        raise OrderRequestError("menu_changed", 409)
    return current


def create_web_order(submission_id, queued_payload):
    existing = find_web_order(submission_id)
    if existing:
        token = existing.get("web_tracking_token")
        if not token:
            raise RuntimeError("existing web order has no tracking token")
        return existing

    order_data = verify_queued_order_quote(queued_payload)
    orders = load_orders_strict_for_web()
    existing = next(
        (
            order
            for order in orders
            if order.get("web_submission_id") == submission_id
        ),
        None,
    )
    if existing:
        return existing

    order_id = next_order_id(orders)
    tracking_token = secrets.token_urlsafe(32)
    order = {
        "id": order_id,
        "user_id": None,
        "source": "web",
        "web_submission_id": submission_id,
        "web_tracking_token": tracking_token,
        "restaurant_id": order_data["restaurant_id"],
        "restaurant_name": order_data["restaurant_name"],
        "customer_name": order_data["customer_name"],
        "phone": order_data["phone"],
        "location": order_data["location"],
        "address": order_data["address"],
        "delivery_method": order_data["delivery_method"],
        "payment_method": order_data["payment_method"],
        "notes": order_data["notes"],
        "items": order_data["items"],
        "total": order_data["total"],
        "status": "new",
    }
    customer_id = queued_payload.get("web_customer_id")
    if customer_id:
        try:
            order["web_customer_id"] = str(uuid.UUID(str(customer_id)))
        except (TypeError, ValueError, AttributeError):
            raise OrderRequestError("invalid_customer_session")
    orders.append(order)
    save_orders(orders)
    return order


async def process_web_order_notifications():
    for submission in pending_order_notifications():
        try:
            order = find_web_order(submission["submission_id"])
            if not order:
                delay_order_notifications(submission["submission_id"])
                continue

            if not submission["admin_notified"]:
                await bot.send_message(
                    ADMIN_ID,
                    format_order(order),
                    parse_mode="HTML",
                    reply_markup=order_actions(
                        order["id"], order.get("status", "new")
                    ),
                )
                mark_order_notification_sent(
                    submission["submission_id"], "admin"
                )

            if not submission["manager_notified"]:
                restaurant = restaurant_by_id(order.get("restaurant_id"))
                manager_id = restaurant.get("manager_id") if restaurant else None
                if (
                    not manager_id
                    or str(manager_id) == str(ADMIN_ID)
                    or not str(manager_id).isdigit()
                ):
                    mark_order_notification_sent(
                        submission["submission_id"], "manager"
                    )
                    continue

                await bot.send_message(
                    int(manager_id),
                    format_order(order),
                    parse_mode="HTML",
                    reply_markup=manager_web_order_keyboard(
                        order["id"],
                        order.get("status", "new"),
                        restaurant_id=order.get("restaurant_id"),
                    ),
                )
                mark_order_notification_sent(
                    submission["submission_id"], "manager"
                )
        except Exception as exc:
            delay_order_notifications(submission["submission_id"])
            print(
                "⚠️ تعذر إرسال إشعار طلب ويب "
                f"#{submission.get('order_id')}: {type(exc).__name__}"
            )


async def process_web_status_notifications():
    for notification in claim_web_status_notifications():
        try:
            order = find_order(notification["order_id"])
            if not order:
                continue
            order["user_id"] = notification["telegram_user_id"]
            delivered = await notify_customer(order, notification["status"])
            if delivered:
                mark_web_status_notification_delivered(
                    notification["notification_id"]
                )
        except Exception as exc:
            print(
                "⚠️ تعذر إرسال إشعار حالة طلب الويب: "
                f"{type(exc).__name__}"
            )


async def process_web_order_queue():
    initialize_order_queue()
    try:
        status_notifications_enabled = web_status_notification_outbox_available()
    except Exception as exc:
        status_notifications_enabled = False
        print(
            "⚠️ تعذر فحص جدول إشعارات الحالات: "
            f"{type(exc).__name__}"
        )
    while True:
        try:
            submission = claim_next_order()
        except Exception as exc:
            print(f"⚠️ تعذر قراءة قائمة طلبات الويب: {type(exc).__name__}")
            await asyncio.sleep(2)
            continue

        if submission:
            submission_id = submission["submission_id"]
            try:
                order = create_web_order(
                    submission_id, submission["payload"]
                )
                accept_order_submission(
                    submission_id,
                    order["id"],
                    order["web_tracking_token"],
                )
            except OrderRequestError as exc:
                reject_order_submission(submission_id, exc.code)
            except CatalogReadError:
                retry_order_submission(submission_id)
            except Exception as exc:
                retry_order_submission(submission_id)
                print(
                    "⚠️ تعذر معالجة طلب ويب "
                    f"{submission_id}: {type(exc).__name__}"
                )

        try:
            await process_web_order_notifications()
        except Exception as exc:
            print(f"⚠️ تعذر متابعة إشعارات طلبات الويب: {type(exc).__name__}")
        if status_notifications_enabled:
            try:
                await process_web_status_notifications()
            except Exception as exc:
                print(
                    "⚠️ تعذر متابعة إشعارات حالات الطلبات: "
                    f"{type(exc).__name__}"
                )
        await asyncio.sleep(1)


# =========================================================
# استقبال الموقع
# =========================================================

@dp.message(lambda m: m.location is not None)
async def location(message: types.Message):

    uid = message.from_user.id

    init(uid)

    users[uid]["location"] = {
        "lat": message.location.latitude,
        "lon": message.location.longitude,
    }

    await finish(message)


# =========================================================
# إنشاء الطلب
# =========================================================

async def finish(message):

    uid = message.from_user.id

    u = users[uid]

    items = []

    total = 0
    rid = u.get("current_restaurant_id")

    for item, qty in u["cart"].items():

        category, price, available = find_restaurant_product(rid, item) if rid else find_product(item)

        if category is None or not available:
            continue

        item_total = price * qty

        items.append(
            {
                "name": item,
                "qty": qty,
                "unit_price": price,
                "price": item_total,
            }
        )

        total += item_total

    if not items:
        await message.answer(
            "❌ لم تعد هناك منتجات متاحة في السلة."
        )
        return

    orders = load_orders()

    order_id = next_order_id(orders)

    rid = u.get("current_restaurant_id")
    restaurant = restaurant_by_id(rid) if rid else None

    order = {
        "id": order_id,
        "user_id": uid,
        "restaurant_id": str(rid) if rid else None,
        "restaurant_name": restaurant.get("name") if restaurant else None,
        "phone": u["phone"],
        "location": u["location"],
        "items": items,
        "total": total,
        "status": "new",
    }

    orders.append(order)

    save_orders(orders)

    order_text = ""

    for item in items:

        order_text += (
            f"• {item['name']} "
            f"× {item['qty']}\n"
        )

    location = u["location"]

    location_text = ""

    if location:

        location_text = (
            f"\n📍 موقع الزبون:\n"
            f"https://maps.google.com/?q="
            f"{location['lat']},{location['lon']}\n"
        )

    admin_text = (
        f"🔥 <b>طلب جديد #{order_id}</b>\n"
        f"🍽️ المطعم: <b>{order.get('restaurant_name') or 'غير محدد'}</b>\n\n"
        f"📱 الهاتف: <code>{u['phone']}</code>\n\n"
        f"📦 <b>الطلب:</b>\n"
        f"{order_text}\n"
        f"💰 <b>المجموع: {total:,} د.ع</b>\n"
        f"{location_text}\n"
        f"📌 الحالة: 🆕 جديد"
    )

    # إرسال الطلب إلى السوبر أدمن
    try:
        await bot.send_message(
            ADMIN_ID,
            admin_text,
            parse_mode="HTML",
            reply_markup=order_actions(order_id, order.get("status", "new"))
        )
        print(f"✅ تم إرسال الطلب #{order_id} إلى السوبر أدمن {ADMIN_ID}")
    except Exception as e:
        print(f"⚠️ خطأ في إرسال الطلب #{order_id} للسوبر أدمن: {e}")

    # إرسال الطلب أيضاً إلى مدير المطعم المحدد
    manager_id = restaurant.get("manager_id") if restaurant else None
    if manager_id and str(manager_id) != str(ADMIN_ID):
        manager_text = (
            f"🔥 <b>طلب جديد لمطعمك #{order_id}</b>\n"
            f"🍽️ المطعم: <b>{order.get('restaurant_name') or 'غير محدد'}</b>\n\n"
            f"📱 الهاتف: <code>{u['phone']}</code>\n\n"
            f"📦 <b>الطلب:</b>\n"
            f"{order_text}\n"
            f"💰 <b>المجموع: {total:,} د.ع</b>\n"
            f"{location_text}\n"
            f"📌 الحالة: 🆕 جديد"
        )
        try:
            await bot.send_message(
                int(manager_id),
                manager_text,
                parse_mode="HTML",
                reply_markup=manager_web_order_keyboard(
                    order_id,
                    order.get("status", "new"),
                    restaurant_id=order.get("restaurant_id"),
                ),
            )
            print(f"✅ تم إرسال الطلب #{order_id} إلى مدير المطعم {manager_id}")
        except Exception as e:
            print(f"⚠️ تعذر إرسال الطلب #{order_id} إلى مدير المطعم {manager_id}: {e}")
    else:
        print(f"ℹ️ الطلب #{order_id}: لا يوجد مدير مطعم معيّن")

    # تنظيف بيانات المستخدم

    users[uid]["cart"] = {}

    users[uid]["step"] = None

    users[uid]["phone"] = None

    users[uid]["location"] = None

    users[uid]["current_category"] = None
    users[uid]["current_restaurant_id"] = None

    users[uid]["page"] = "main"

    await message.answer(
        f"✅ <b>تم إرسال طلبك بنجاح!</b>\n\n"
        f"📦 رقم الطلب: <b>#{order_id}</b>\n"
        f"💰 المجموع: <b>{total:,} د.ع</b>\n\n"
        f"يمكنك متابعة حالة الطلب من خلال إشعارات البوت ❤️",
        reply_markup=main_menu(),
        parse_mode="HTML"
    )


# =========================================================
# المساعدة
# =========================================================

@dp.message(lambda m: m.text == "📞 مساعدة")
async def help(message: types.Message):

    await message.answer(
        "📞 <b>مساعدة FoodoralQ</b>\n\n"
        "إذا واجهت مشكلة بالطلب، "
        "تواصل مع الإدارة.",
        parse_mode="HTML"
    )


# =========================================================
# الرجوع
# =========================================================

@dp.message(lambda m: m.text == "🔙 رجوع")
async def back(message: types.Message):

    uid = message.from_user.id

    init(uid)

    # إذا كان المستخدم بمرحلة إدخال الهاتف، الرجوع يلغي المرحلة
    if users[uid]["step"] in ("phone", "location"):
        users[uid]["step"] = None

        await message.answer(
            "🏠 تم الرجوع.",
            reply_markup=main_menu()
        )
        return

    page = users[uid].get(
        "page",
        "main"
    )

    # من المنتجات إلى الأقسام

    if page == "products":

        users[uid]["page"] = "categories"

        await message.answer(
            "📂 اختر القسم:",
            reply_markup=categories_keyboard()
        )

        return

    # من السلة إلى المنتجات

    if page == "cart":

        cat = users[uid].get(
            "current_category"
        )

        rid = users[uid].get("current_restaurant_id")
        menu_data = restaurant_menu(rid) if rid else products

        if cat and cat in menu_data:

            users[uid]["page"] = "products"

            kb = []

            for item, info in menu_data[cat].items():

                available = (
                    bool(info.get("available", True))
                    if isinstance(info, dict)
                    else True
                )

                if not available:
                    continue

                kb.append(
                    [
                        KeyboardButton(
                            text=f"➕ {item}"
                        )
                    ]
                )

            kb.append(
                [
                    KeyboardButton(
                        text="🛒 السلة"
                    )
                ]
            )

            kb.append(
                [
                    KeyboardButton(
                        text="🔙 رجوع"
                    )
                ]
            )

            await message.answer(
                f"📂 قسم {cat}",
                reply_markup=ReplyKeyboardMarkup(
                    keyboard=kb,
                    resize_keyboard=True
                )
            )

            return

    # العودة للرئيسية

    users[uid]["page"] = "main"

    users[uid]["step"] = None

    await message.answer(
        "🏠 القائمة الرئيسية",
        reply_markup=main_menu()
    )


# =========================================================
# تشغيل البوت
# =========================================================

async def main():

    print("🚀 FoodoralQ Admin V2 + Product Manager + Order Editor is running...")

    polling_lock = None
    order_worker = None
    web_server = None
    web_thread = None
    try:
        polling_enabled = os.environ.get(
            "FOODORALQ_ENABLE_TELEGRAM_POLLING", ""
        ).strip() == "1"

        if polling_enabled:
            initialize_order_queue()
            initialize_order_store()
            polling_lock = acquire_bot_polling_lock()
            if polling_lock is None:
                print(
                    "⚠️ يوجد عامل FoodoralQ آخر يملك قفل polling؛ "
                    "لن يبدأ هذا التشغيل Telegram polling."
                )
        else:
            print(
                "ℹ️ Telegram polling متوقف افتراضياً. "
                "لا تفعّله قبل إيقاف النسخة القديمة والتحقق من ذلك."
            )

        port = int(os.environ.get("PORT", os.environ.get("FOODORALQ_PORT", "5000")))
        web_server = ThreadingHTTPServer(("0.0.0.0", port), FoodoralQHandler)
        web_thread = threading.Thread(target=web_server.serve_forever, daemon=True)
        web_thread.start()
        print(f"🌐 FoodoralQ web checkout listening on 0.0.0.0:{port}")

        if polling_lock is not None:
            order_worker = asyncio.create_task(process_web_order_queue())

        if polling_lock is not None:
            await dp.start_polling(bot)
        else:
            await asyncio.Event().wait()
    finally:
        if order_worker is not None:
            order_worker.cancel()
            try:
                await order_worker
            except asyncio.CancelledError:
                pass
        if web_server is not None:
            if web_thread is not None and web_thread.is_alive():
                web_server.shutdown()
            web_server.server_close()
        release_bot_polling_lock(polling_lock)


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())