import os
import unittest
from unittest.mock import MagicMock, patch

import line_notifications


class LineNotificationTests(unittest.TestCase):
    def test_missing_token_skips_notification(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(line_notifications, "staff_db") as db:
            self.assertFalse(line_notifications.notify_order_status({"customer_id": "c", "status": "cooking"}, "Fah"))
            db.assert_not_called()

    def test_pushes_status_to_order_customer(self):
        query = MagicMock()
        query.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [{"line_user_id": "U123"}]
        response = MagicMock()
        order = {"id": "o1", "customer_id": "c1", "order_code": "FAH-001", "status": "ready", "pickup_slot": 3}
        with patch.dict(os.environ, {"LINE_MESSAGING_CHANNEL_ACCESS_TOKEN": "token"}), patch.object(line_notifications, "staff_db", return_value=query), patch.object(line_notifications.httpx, "post", return_value=response) as post:
            self.assertTrue(line_notifications.notify_order_status(order, "Fah"))
        response.raise_for_status.assert_called_once()
        self.assertEqual(post.call_args.kwargs["json"]["to"], "U123")
        message = post.call_args.kwargs["json"]["messages"][0]
        self.assertEqual(message["type"], "flex")
        self.assertIn("FAH-001", message["altText"])
        self.assertIn("รับได้ที่ช่อง 3", message["altText"])

    def test_ready_without_slot_asks_to_collect_at_the_store(self):
        message = line_notifications.build_order_message({"order_code": "A1", "status": "ready", "pickup_slot": None}, "Fah", [])
        self.assertIn("มารับได้เลย", message["altText"])
        self.assertNotIn("ช่อง", message["altText"])

    def test_cooking_and_collected_send_nothing(self):
        for status in ("cooking", "completed"):
            with self.subTest(status=status), patch.dict(os.environ, {"LINE_MESSAGING_CHANNEL_ACCESS_TOKEN": "token"}), patch.object(line_notifications, "staff_db") as db:
                self.assertFalse(line_notifications.notify_order_status({"id": "o1", "customer_id": "c", "status": status}, "Fah"))
                db.assert_not_called()

    def test_button_opens_the_live_page_until_cancelled(self):
        def action(status):
            card = line_notifications.build_order_card({"id": "o1", "order_code": "A1", "status": status}, "Fah", [], "https://orders")
            return card["footer"]["contents"][0]["action"]
        with patch.dict(os.environ, {}, clear=True):
            for status in ("pending", "ready"):
                self.assertEqual((action(status)["label"], action(status)["uri"]), ("ดูสถานะสด", "https://canteen-f.vercel.app/track/o1"))
            self.assertEqual(action("cancelled")["uri"], "https://orders")

    def test_card_for_every_status(self):
        import json
        items = [{"name": f"เมนู {i}", "qty": 2, "price": 40} for i in range(8)]
        order = {"order_code": "LUN-007", "total_price": 640}
        for status in line_notifications.STATUS_TEXT:
            with self.subTest(status=status):
                message = line_notifications.build_order_message({**order, "status": status}, "ก๋วยเตี๋ยวลุง", items)
                text = json.dumps(message, ensure_ascii=False)
                self.assertIn("LUN-007", text)
                self.assertIn("ก๋วยเตี๋ยวลุง", text)
                self.assertIn("฿640", text)
                self.assertIn("฿80", text)
                self.assertIn("และอีก 2 รายการ", text)
                self.assertEqual(("ออเดอร์นี้ถูกยกเลิกแล้ว" in text), status == "cancelled")
                self.assertLess(len(text.encode()), 30000)

    def test_database_or_line_failure_never_breaks_the_order(self):
        order = {"id": "o1", "customer_id": "c", "status": "ready", "order_code": "A1", "total_price": 1}
        with patch.dict(os.environ, {"LINE_MESSAGING_CHANNEL_ACCESS_TOKEN": "token"}), patch.object(line_notifications, "staff_db", side_effect=RuntimeError("db down")), self.assertLogs("line_notifications", "ERROR"):
            self.assertFalse(line_notifications.notify_order_status(order, "Fah"))


if __name__ == "__main__":
    unittest.main()
