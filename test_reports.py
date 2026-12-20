import unittest
from datetime import date
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient

import merchant_api
from admin_auth import current_staff
from customer_app import app
from test_orders import MERCHANT


def order(order_id, total, created_at, status="completed", qty=1, cost=20):
    return {"id": order_id, "total_price": total, "status": status, "created_at": created_at,
            "order_items": [{"product_id": "p", "name": "ข้าว", "qty": qty, "price": total / qty, "cost": cost}]}


class FakeDb:
    """Serves rows page by page and remembers the filters used."""
    def __init__(self, **rows):
        self.rows, self.filters = rows, []

    def table(self, name):
        query, rows = MagicMock(), self.rows.get(name, [])
        for method in ("select", "in_", "order"):
            getattr(query, method).return_value = query
        for method in ("eq", "gte", "lt", "lte"):
            def record(*args, method=method):
                self.filters.append((name, method, *args))
                return query
            getattr(query, method).side_effect = record
        query.execute.return_value.data = rows
        def page(first, last):
            result = MagicMock()
            result.execute.return_value.data = rows[first:last + 1]
            return result
        query.range.side_effect = page
        return query


class ReportTests(unittest.TestCase):
    def setUp(self):
        app.dependency_overrides[current_staff] = lambda: MERCHANT
        self.addCleanup(app.dependency_overrides.clear)

    def report(self, db, query):
        with patch("merchant_api.staff_db", return_value=db):
            response = TestClient(app).get(f"/merchant/reports/daily?{query}")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_period_ranges(self):
        for period, day, expected in [
            ("day", date(2026, 12, 20), (date(2026, 12, 20), date(2026, 12, 20))),
            ("week", date(2026, 12, 20), (date(2026, 12, 14), date(2026, 12, 20))),  # a Sunday
            ("week", date(2026, 12, 21), (date(2026, 12, 21), date(2026, 12, 27))),  # a Monday
            ("week", date(2027, 1, 1), (date(2026, 12, 28), date(2027, 1, 3))),
            ("month", date(2026, 12, 31), (date(2026, 12, 1), date(2026, 12, 31))),
            ("month", date(2028, 2, 10), (date(2028, 2, 1), date(2028, 2, 29))),
        ]:
            with self.subTest(period=period, day=day):
                self.assertEqual(merchant_api._period_range(day, period), expected)

    def test_day_is_default_and_lists_voided_bills_without_counting_them(self):
        db = FakeDb(orders=[order("a", 50, "2026-12-20T05:00:00+00:00"), order("b", 999, "2026-12-20T04:00:00+00:00", "voided", qty=9)])
        report = self.report(db, "day=2026-12-20")
        self.assertEqual((report["revenue"], report["cost"], report["completed_orders"], report["voided_orders"]), (50, 20, 1, 1))
        self.assertEqual(report["product_sales"][0]["quantity"], 1)
        self.assertEqual([bill["id"] for bill in report["bills"]], ["a", "b"])
        self.assertEqual(report["bills"][1]["items"], [{"name": "ข้าว", "qty": 9, "price": 111}])
        self.assertNotIn("days", report)

    def test_month_totals_and_bangkok_days(self):
        db = FakeDb(
            # 17:30 UTC is already the next day in Bangkok.
            orders=[order("a", 100, "2026-12-09T17:30:00.12345+00:00"), order("b", 40, "2026-12-09T16:59:00+00:00"), order("c", 70, "2026-12-09T03:00:00+00:00", "voided")],
            expenses=[{"id": "e", "amount": 15, "expense_date": "2026-12-05", "description": "แก๊ส"}])
        report = self.report(db, "day=2026-12-20&period=month")
        self.assertEqual((report["start"], report["end"]), ("2026-12-01", "2026-12-31"))
        self.assertEqual((report["revenue"], report["cost"], report["expenses_total"], report["net_income"]), (140, 40, 15, 85))
        self.assertEqual([(d["day"], d["revenue"], d["net_income"]) for d in report["days"]],
                         [("2026-12-10", 100, 80), ("2026-12-09", 40, 20), ("2026-12-05", 0, -15)])
        self.assertNotIn("bills", report)
        self.assertIn(("orders", "eq", "merchant_id", "store-a"), db.filters)
        self.assertIn(("expenses", "eq", "merchant_id", "store-a"), db.filters)
        self.assertIn(("orders", "gte", "created_at", "2026-11-30T17:00:00+00:00"), db.filters)
        self.assertIn(("orders", "lt", "created_at", "2026-12-31T17:00:00+00:00"), db.filters)

    def test_more_than_one_page_of_orders_is_counted(self):
        db = FakeDb(orders=[order(str(n), 10, "2026-12-10T05:00:00+00:00") for n in range(2500)])
        self.assertEqual(self.report(db, "day=2026-12-10&period=month")["completed_orders"], 2500)

    def test_unknown_period_is_rejected(self):
        self.assertEqual(TestClient(app).get("/merchant/reports/daily?day=2026-12-20&period=year").status_code, 422)


if __name__ == "__main__":
    unittest.main()
