"""Send order status updates through the LINE Messaging API as a Flex Message card."""
import logging
import os

import httpx

from admin_auth import staff_db
from parallel import run_parallel

logger = logging.getLogger(__name__)
# Only these are sent: LINE cannot edit a sent message and each one uses quota.
# "cooking" and "completed" are shown on the live status page behind the button.
STATUS_TEXT = {
    "pending": "ส่งออเดอร์ให้ร้านแล้ว",
    "ready": "อาหารเสร็จแล้ว มารับได้เลย",
    "cancelled": "คำสั่งซื้อถูกยกเลิก",
}
# Accent colour, soft background and short hint for each status.
STATUS_STYLE = {
    "pending": ("#B7791F", "#FBF3E2", "กดดูสถานะสดได้ตลอด เราจะแจ้งอีกครั้งเมื่ออาหารเสร็จ"),
    "ready": ("#087D46", "#E5F2E8", "แสดงเลขออเดอร์นี้ที่ร้านเพื่อรับอาหาร"),
    "cancelled": ("#A03224", "#FEE9E6", "หากมีข้อสงสัย กรุณาติดต่อร้าน"),
}
BRAND = "#173E32"
MUTED = "#78847D"
LINE_DIVIDER = "#E5E9E3"
DEFAULT_ORDERS_URL = "https://liff.line.me/2010896662-9IK1fj4R"
DEFAULT_TRACK_URL = "https://canteen-f.vercel.app/track"


def _headline(order: dict) -> str:
    status = str(order.get("status") or "")
    slot = order.get("pickup_slot")
    return f"อาหารเสร็จแล้ว รับได้ที่ช่อง {slot}" if status == "ready" and slot else STATUS_TEXT[status]


def _button(order: dict, orders_url: str) -> dict:
    """Live status while the order is under way; the order list once it is cancelled."""
    label, uri = "ดูคำสั่งซื้อของฉัน", orders_url
    if order.get("id") and order.get("status") != "cancelled":
        label = "ดูสถานะสด"
        uri = f"{(os.getenv('LINE_TRACK_URL') or DEFAULT_TRACK_URL).rstrip('/')}/{order['id']}"
    return {"type": "button", "style": "primary", "color": BRAND, "height": "sm",
            "action": {"type": "uri", "label": label, "uri": uri}}


def _baht(value) -> str:
    try:
        return f"฿{float(value):,.0f}"
    except (TypeError, ValueError):
        return "-"


def _cancelled_notice(accent: str, soft: str) -> dict:
    return {"type": "box", "layout": "vertical", "margin": "lg", "paddingAll": "md", "cornerRadius": "md",
            "backgroundColor": soft, "contents": [
                {"type": "text", "text": "ออเดอร์นี้ถูกยกเลิกแล้ว", "size": "sm", "weight": "bold", "color": accent, "align": "center"}]}


def build_order_card(order: dict, store_name: str, items: list[dict], orders_url: str) -> dict:
    status = str(order.get("status") or "")
    accent, soft, hint = STATUS_STYLE[status]
    if status == "ready" and order.get("pickup_slot"):
        hint = "เช็กเลขออเดอร์และเมนูให้ตรงก่อนหยิบ"
    code = str(order.get("order_code") or "-")
    item_rows = [
        {"type": "box", "layout": "horizontal", "contents": [
            {"type": "text", "text": f"{item.get('qty', 1)} × {item.get('name', '')}", "size": "sm", "color": "#3D4F47", "flex": 4, "wrap": True},
            {"type": "text", "text": _baht(float(item.get("price") or 0) * int(item.get("qty") or 1)), "size": "sm", "color": "#3D4F47", "align": "end", "flex": 2},
        ]}
        for item in items[:6]
    ]
    if len(items) > 6:
        item_rows.append({"type": "text", "text": f"และอีก {len(items) - 6} รายการ", "size": "xs", "color": MUTED})
    body = [
        {"type": "text", "text": "เลขออเดอร์", "size": "xs", "color": MUTED},
        {"type": "text", "text": code, "size": "3xl", "weight": "bold", "color": BRAND},
    ]
    if status == "cancelled":
        body.append(_cancelled_notice(accent, soft))
    if item_rows:
        body += [{"type": "separator", "margin": "lg", "color": LINE_DIVIDER},
                 {"type": "box", "layout": "vertical", "margin": "lg", "spacing": "sm", "contents": item_rows}]
    body += [
        {"type": "separator", "margin": "lg", "color": LINE_DIVIDER},
        {"type": "box", "layout": "horizontal", "margin": "lg", "contents": [
            {"type": "text", "text": "ยอดรวม", "size": "md", "weight": "bold", "color": BRAND},
            {"type": "text", "text": _baht(order.get("total_price")), "size": "md", "weight": "bold", "color": BRAND, "align": "end"},
        ]},
    ]
    return {
        "type": "bubble",
        "size": "kilo",
        "header": {"type": "box", "layout": "vertical", "backgroundColor": BRAND, "paddingAll": "lg", "contents": [
            {"type": "text", "text": "CANTEEN", "size": "xxs", "color": "#A9C4B7", "weight": "bold"},
            {"type": "text", "text": store_name or "ร้านอาหาร", "size": "lg", "color": "#FFFFFF", "weight": "bold", "wrap": True, "margin": "xs"},
        ]},
        "hero": {"type": "box", "layout": "vertical", "backgroundColor": soft, "paddingAll": "lg", "contents": [
            {"type": "text", "text": _headline(order), "size": "lg", "weight": "bold", "color": accent, "wrap": True},
            {"type": "text", "text": hint, "size": "xs", "color": "#55645C", "wrap": True, "margin": "sm"},
        ]},
        "body": {"type": "box", "layout": "vertical", "paddingAll": "lg", "contents": body},
        "footer": {"type": "box", "layout": "vertical", "paddingAll": "md", "contents": [
            _button(order, orders_url),
        ]},
    }


def build_order_message(order: dict, store_name: str, items: list[dict], orders_url: str = DEFAULT_ORDERS_URL) -> dict:
    return {
        "type": "flex",
        # Shown in the chat list and on phones that cannot render Flex cards.
        "altText": f"ออเดอร์ {order.get('order_code', '')} · {_headline(order)}",
        "contents": build_order_card(order, store_name, items, orders_url),
    }


def notify_order_status(order: dict, store_name: str) -> bool:
    """Never raises: the order is already saved, so a failed message must not fail the request."""
    try:
        return _send_order_status(order, store_name)
    except Exception:
        logger.exception("LINE order notification failed", extra={"order_id": order.get("id"), "status": order.get("status")})
        return False


def _send_order_status(order: dict, store_name: str) -> bool:
    token = os.getenv("LINE_MESSAGING_CHANNEL_ACCESS_TOKEN")
    customer_id = order.get("customer_id")
    status = str(order.get("status") or "")
    if not token or not customer_id or status not in STATUS_TEXT:
        return False
    db = staff_db()
    customers, items = run_parallel(
        lambda: db.table("line_customers").select("line_user_id").eq("id", customer_id).limit(1).execute().data or [],
        lambda: (db.table("order_items").select("name,qty,price").eq("order_id", order["id"]).execute().data or []) if order.get("id") else [],
    )
    if not customers:
        return False
    message = build_order_message(order, store_name, items, os.getenv("LINE_ORDERS_URL") or DEFAULT_ORDERS_URL)
    httpx.post(
        "https://api.line.me/v2/bot/message/push",
        headers={"Authorization": f"Bearer {token}"},
        json={"to": customers[0]["line_user_id"], "messages": [message]},
        timeout=5,
    ).raise_for_status()
    return True
