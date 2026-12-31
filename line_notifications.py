"""Send order status updates through the LINE Messaging API as a Flex Message card."""
import logging
import os

import httpx

from admin_auth import staff_db
from parallel import run_parallel

logger = logging.getLogger(__name__)
# "completed" is left out: the customer is holding the food, so no message is sent.
STATUS_TEXT = {
    "pending": "ร้านได้รับคำสั่งซื้อแล้ว",
    "cooking": "ร้านกำลังทำอาหาร",
    "ready": "อาหารเสร็จแล้ว มารับได้เลย",
    "cancelled": "คำสั่งซื้อถูกยกเลิก",
}
# Accent colour, soft background and short hint for each status.
STATUS_STYLE = {
    "pending": ("#B7791F", "#FBF3E2", "รอร้านเริ่มทำอาหารสักครู่"),
    "cooking": ("#23569B", "#E6EEFC", "ใกล้เสร็จแล้ว เราจะแจ้งอีกครั้งเมื่อพร้อมรับ"),
    "ready": ("#087D46", "#E5F2E8", "แสดงเลขออเดอร์นี้ที่ร้านเพื่อรับอาหาร"),
    "cancelled": ("#A03224", "#FEE9E6", "หากมีข้อสงสัย กรุณาติดต่อร้าน"),
}
STEPS = [("pending", "รับออเดอร์"), ("cooking", "กำลังทำ"), ("ready", "พร้อมรับ")]
BRAND = "#173E32"
MUTED = "#78847D"
LINE_DIVIDER = "#E5E9E3"
DEFAULT_ORDERS_URL = "https://liff.line.me/2010896662-9IK1fj4R"


def _headline(order: dict) -> str:
    status = str(order.get("status") or "")
    slot = order.get("pickup_slot")
    return f"อาหารเสร็จแล้ว รับได้ที่ช่อง {slot}" if status == "ready" and slot else STATUS_TEXT[status]


def _baht(value) -> str:
    try:
        return f"฿{float(value):,.0f}"
    except (TypeError, ValueError):
        return "-"


def _progress(status: str, accent: str) -> dict:
    """Three dots joined by lines; reached steps use the status colour."""
    reached = [key for key, _ in STEPS].index(status) if status in dict(STEPS) else -1
    dots, labels = [], []
    for index, (_, label) in enumerate(STEPS):
        done = index <= reached
        if index:
            dots.append({"type": "box", "layout": "vertical", "flex": 1, "height": "3px",
                         "backgroundColor": accent if done else LINE_DIVIDER, "contents": []})
        dots.append({"type": "box", "layout": "vertical", "width": "14px", "height": "14px",
                     "cornerRadius": "7px", "backgroundColor": accent if done else LINE_DIVIDER, "contents": []})
        labels.append({"type": "text", "text": label, "size": "xs", "flex": 1,
                       "align": ["start", "center", "end"][index],
                       "color": accent if done else MUTED, "weight": "bold" if index == reached else "regular"})
    return {"type": "box", "layout": "vertical", "spacing": "sm", "margin": "lg", "contents": [
        {"type": "box", "layout": "horizontal", "alignItems": "center", "contents": dots},
        {"type": "box", "layout": "horizontal", "contents": labels},
    ]}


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
        _cancelled_notice(accent, soft) if status == "cancelled" else _progress(status, accent),
    ]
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
            {"type": "button", "style": "primary", "color": BRAND, "height": "sm",
             "action": {"type": "uri", "label": "ดูคำสั่งซื้อของฉัน", "uri": orders_url}},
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
