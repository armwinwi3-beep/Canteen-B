import unittest
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

from admin_auth import current_staff
from customer_app import app
from test_orders import MERCHANT

ID = "11111111-1111-1111-1111-111111111111"
BODY = {"description": " ค่าแก๊ส ", "amount": 120.5, "expense_date": "2026-12-05"}


class ExpenseTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[current_staff] = lambda: MERCHANT
        self.addCleanup(app.dependency_overrides.clear)
        self.client = TestClient(app)

    def call(self, method, rows, expense_id=ID, **kwargs):
        """Returns the response, the table mock and the filters that were applied."""
        query, filters = MagicMock(), []
        query.update.return_value = query.delete.return_value = query
        def eq(*args):
            filters.append(args)
            return query
        query.eq.side_effect = eq
        query.execute.return_value.data = rows
        db = MagicMock()
        db.table.return_value = query
        with patch("merchant_api.staff_db", return_value=db):
            response = self.client.request(method, f"/merchant/expenses/{expense_id}", **kwargs)
        return response, query, filters

    def test_update_only_touches_own_expense(self):
        response, query, filters = self.call("PUT", [{"id": ID}], json=BODY)
        self.assertEqual(response.status_code, 200)
        query.update.assert_called_once_with({"description": "ค่าแก๊ส", "amount": 120.5, "expense_date": "2026-12-05"})
        self.assertEqual(filters, [("id", ID), ("merchant_id", "store-a")])

    def test_delete_only_touches_own_expense(self):
        response, query, filters = self.call("DELETE", [{"id": ID}])
        self.assertEqual(response.status_code, 204)
        query.delete.assert_called_once_with()
        self.assertEqual(filters, [("id", ID), ("merchant_id", "store-a")])

    def test_missing_or_other_store_expense_is_not_found(self):
        self.assertEqual(self.call("PUT", [], json=BODY)[0].status_code, 404)
        self.assertEqual(self.call("DELETE", [])[0].status_code, 404)

    def test_bad_input_never_reaches_database(self):
        for change in ({"description": "  "}, {"amount": 0}, {"expense_date": "x"}):
            with self.subTest(change=change):
                response, query, _ = self.call("PUT", [], json={**BODY, **change})
                self.assertEqual(response.status_code, 422)
                query.update.assert_not_called()
        self.assertEqual(self.call("DELETE", [], expense_id="not-a-uuid")[0].status_code, 422)

    def test_login_is_required(self):
        app.dependency_overrides.clear()
        self.assertEqual(self.client.delete(f"/merchant/expenses/{ID}").status_code, 401)

    def test_browser_may_send_delete(self):
        response = self.client.options(f"/merchant/expenses/{ID}", headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "DELETE"})
        self.assertIn("DELETE", response.headers["access-control-allow-methods"])


if __name__ == "__main__":
    unittest.main()
