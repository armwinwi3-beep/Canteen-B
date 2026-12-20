import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from admin_auth import current_staff
from customer_app import app


class StoreOpenTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(app.dependency_overrides.clear)

    def patch_open(self, staff, body):
        if staff:
            app.dependency_overrides[current_staff] = lambda: staff
        with patch("merchant_api.staff_db") as database:
            table = database.return_value.table.return_value
            table.update.return_value.eq.return_value.execute.return_value.data = [
                {"id": "store-a", "name": "A", "is_open": False, "created_at": "x"}]
            return self.client.patch("/merchant/store", json=body), table

    def test_merchant_closes_only_their_own_store(self):
        response, table = self.patch_open({"role": "merchant", "store_id": "store-a"}, {"is_open": False, "store_id": "store-b"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"store": {"id": "store-a", "name": "A", "is_open": False}})
        table.update.assert_called_once_with({"is_open": False})
        table.update.return_value.eq.assert_called_once_with("id", "store-a")

    def test_anonymous_and_admin_are_refused(self):
        self.assertEqual(self.patch_open(None, {"is_open": False})[0].status_code, 401)
        self.assertEqual(self.patch_open({"role": "admin", "store_id": None}, {"is_open": False})[0].status_code, 403)


if __name__ == "__main__":
    unittest.main()
