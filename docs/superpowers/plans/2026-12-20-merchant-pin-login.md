# Merchant PIN login plan

**Spec:** ../specs/2026-12-20-merchant-pin-login-design.md

- [x] `sql/merchant_pin.sql`: PIN columns on `staff_accounts`, `begin_pin_attempt(p_store_id text) returns jsonb`. Test in a throwaway Postgres.
- [x] `store_pin.py`: `hash_pin(pin) -> str`, `verify_pin(pin, stored) -> bool`.
- [x] `admin_api.py`: `GET /staff/profiles`, `POST /staff/pin-login`, `PUT /staff/stores/{id}/pin`, `POST /staff/stores/{id}/unlock`; create store takes `pin`; `/staff/login` refuses merchants. Tests in `test_store_pin.py`.
- [x] Frontend `components/MerchantLogin.vue` (emits `session`), used by `MerchantApp.vue`; PIN controls in `AdminApp.vue`.
- [x] Browser check against a fake database: success, wrong PIN, lock, no PIN, load failure, phone width.

**Release order:** SQL, backend, frontend, then the admin sets every store's PIN. Old frontend cannot create stores or log merchants in once the new backend is live.

**Review focus:** parallel guesses; correct PIN while locked; unknown store id; non-ASCII digits; double tap on the last digit.
