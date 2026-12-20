import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from admin_auth import current_staff
from customer_app import app
from store_pin import hash_pin, verify_pin

STORE = "11111111-1111-1111-1111-111111111111"


class StorePinTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(app.dependency_overrides.clear)

    def pin_login(self, pin, attempt):
        with patch("admin_api.staff_db") as database, patch("admin_api.staff_auth_client") as auth:
            db = database.return_value
            db.rpc.return_value.execute.return_value.data = attempt
            db.auth.admin.generate_link.return_value.properties.hashed_token = "one-time"
            auth.return_value.auth.verify_otp.return_value = SimpleNamespace(
                session=SimpleNamespace(access_token="access", refresh_token="refresh", expires_in=3600))
            response = self.client.post("/staff/pin-login", json={"store_id": STORE, "pin": pin})
        return response, db, auth.return_value

    def attempt(self, **extra):
        return {"status": "check", "user_id": STORE, "email": "lung@accounts.canteen.local",
                "pin_hash": hash_pin("0427"), "remaining": 4, "retry_after": 0, **extra}

    def test_hash_is_salted_and_verifies(self):
        self.assertNotEqual(hash_pin("0427"), hash_pin("0427"))
        self.assertTrue(verify_pin("0427", hash_pin("0427")))
        self.assertFalse(verify_pin("0428", hash_pin("0427")))
        self.assertFalse(verify_pin("0427", "broken"))

    def test_correct_pin_returns_session_and_clears_failures(self):
        response, db, auth = self.pin_login("0427", self.attempt())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["access_token"], "access")
        auth.auth.verify_otp.assert_called_once_with({"token_hash": "one-time", "type": "magiclink"})
        db.table.return_value.update.assert_called_once_with({"pin_failed_attempts": 0, "pin_locked_until": None})
        db.auth.verify_otp.assert_not_called()

    def test_wrong_pin_says_how_many_tries_remain(self):
        response, db, _ = self.pin_login("9999", self.attempt())
        self.assertEqual(response.status_code, 401)
        self.assertIn("4 ครั้ง", response.json()["detail"])
        db.auth.admin.generate_link.assert_not_called()
        db.table.return_value.update.assert_not_called()

    def test_fifth_wrong_pin_reports_lock(self):
        response, _, _ = self.pin_login("9999", self.attempt(remaining=0, retry_after=900))
        self.assertEqual(response.status_code, 423)
        self.assertIn("15 นาที", response.json()["detail"])

    def test_locked_store_never_checks_the_pin(self):
        response, db, _ = self.pin_login("0427", {"status": "locked", "retry_after": 61})
        self.assertEqual(response.status_code, 423)
        self.assertIn("2 นาที", response.json()["detail"])
        db.auth.admin.generate_link.assert_not_called()

    def test_store_without_pin_or_unknown_store(self):
        self.assertEqual(self.pin_login("0427", {"status": "no_pin"})[0].status_code, 409)
        self.assertEqual(self.pin_login("0427", {"status": "not_found"})[0].status_code, 404)

    def test_pin_must_be_four_ascii_digits(self):
        for pin in ("123", "12345", "12a4", "๑๒๓๔", "1234\n"):
            with self.subTest(pin=pin):
                response, db, _ = self.pin_login(pin, self.attempt())
                self.assertEqual(response.status_code, 422)
                db.rpc.assert_not_called()

    def test_profiles_are_public_but_expose_no_secrets(self):
        with patch("admin_api.staff_db") as database:
            table = database.return_value.table.return_value
            table.select.return_value.order.return_value.execute.return_value.data = [
                {"id": STORE, "name": "ร้านลุง", "is_open": False}, {"id": "no-account", "name": "x", "is_open": True}]
            table.select.return_value.eq.return_value.execute.return_value.data = [
                {"store_id": STORE, "pin_hash": "secret"}]
            response = self.client.get("/staff/profiles")
        self.assertEqual(response.json(), {"stores": [
            {"id": STORE, "name": "ร้านลุง", "is_open": False, "has_pin": True}]})

    def test_merchant_password_login_is_refused(self):
        with patch("admin_api.staff_auth_client") as auth, patch("admin_api.staff_db") as database:
            auth.return_value.auth.sign_in_with_password.return_value = SimpleNamespace(
                user=SimpleNamespace(id=STORE),
                session=SimpleNamespace(access_token="access", refresh_token="refresh", expires_in=3600))
            database.return_value.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.side_effect = [
                SimpleNamespace(data=[{"email": "lung@accounts.canteen.local"}]),
                SimpleNamespace(data=[{"role": "merchant"}])]
            response = self.client.post("/staff/login", json={"username": "lung", "password": "old-password"})
        self.assertEqual(response.status_code, 403)
        self.assertNotIn("access_token", response.json())

    def test_refresh_accepts_short_supabase_tokens(self):
        # Real Supabase refresh tokens are 12 characters long.
        with patch("admin_api.staff_auth_client") as auth:
            auth.return_value.auth.refresh_session.return_value = SimpleNamespace(
                session=SimpleNamespace(access_token="access", refresh_token="abcdefghijkl", expires_in=3600))
            response = self.client.post("/staff/refresh", json={"refresh_token": "abcdefghijkl"})
        self.assertEqual(response.status_code, 200)

    def test_only_admin_sets_pin_or_unlocks(self):
        calls = (lambda: self.client.put(f"/staff/stores/{STORE}/pin", json={"pin": "0427"}),
                 lambda: self.client.post(f"/staff/stores/{STORE}/unlock"))
        for call in calls:
            self.assertEqual(call().status_code, 401)
        app.dependency_overrides[current_staff] = lambda: {"role": "merchant", "store_id": STORE}
        for call in calls:
            self.assertEqual(call().status_code, 403)

    def test_admin_sets_hashed_pin_and_clears_lock(self):
        app.dependency_overrides[current_staff] = lambda: {"role": "admin"}
        with patch("admin_api.staff_db") as database:
            table = database.return_value.table.return_value
            table.update.return_value.eq.return_value.eq.return_value.execute.return_value.data = [{"store_id": STORE}]
            response = self.client.put(f"/staff/stores/{STORE}/pin", json={"pin": "0427"})
        self.assertEqual(response.status_code, 200)
        values = table.update.call_args.args[0]
        self.assertTrue(verify_pin("0427", values["pin_hash"]))
        self.assertEqual((values["pin_failed_attempts"], values["pin_locked_until"]), (0, None))


if __name__ == "__main__":
    unittest.main()
