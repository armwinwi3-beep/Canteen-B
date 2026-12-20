import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from admin_auth import current_staff
from customer_app import app
from test_orders import MERCHANT, db_with_store


class VoidBillTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[current_staff] = lambda: MERCHANT
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)

    def void(self, db, body):
        with patch("merchant_api.staff_db", return_value=db), patch("merchant_api.notify_order_status") as notify:
            response = self.client.post("/merchant/orders/o1/void", json=body)
        notify.assert_not_called()
        return response

    def test_void_is_scoped_to_own_store(self):
        db = db_with_store({"changed": True, "order": {"id": "o1", "status": "voided"}})
        response = self.void(db, {"reason": " ทดสอบระบบ ", "restock": False})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(db.rpc.call_args.args, ("void_order", {
            "p_order_id": "o1", "p_merchant_id": "store-a", "p_reason": "ทดสอบระบบ", "p_restock": False}))

    def test_reason_is_required(self):
        for body in ({}, {"reason": ""}, {"reason": "   "}):
            with self.subTest(body=body):
                db = db_with_store()
                self.assertEqual(self.void(db, body).status_code, 422)
                db.rpc.assert_not_called()

    def test_database_errors(self):
        for error, status in [(("order_not_found", "P0001"), 404), (("bad uuid", "22P02"), 404),
                              (("order_not_completed", "P0001"), 409), (("deadlock", "40P01"), 503)]:
            with self.subTest(error=error):
                self.assertEqual(self.void(db_with_store(rpc_error=error), {"reason": "กดผิด"}).status_code, status)

    def test_customers_cannot_void(self):
        app.dependency_overrides.clear()
        self.assertEqual(self.client.post("/merchant/orders/o1/void", json={"reason": "x"}).status_code, 401)


if __name__ == "__main__":
    unittest.main()
