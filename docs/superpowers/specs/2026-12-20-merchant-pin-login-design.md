# Merchant profile + PIN login (approved 2026-12-20)

**Intent:** merchants tap their store, then enter a 4-digit PIN, instead of typing a username and password.

**Approaches**
- A. PIN only on every device. Simplest; strangers can guess or trigger a temporary lock. **Chosen by the owner.**
- B. Old password once per new device, then PIN. Blocks outside guessing, but stores must still remember a password.

**Behaviour**
- `/merchant` lists every store (closed ones too) as a tile: colour + first letter of the name.
- Four digits submit automatically. Wrong PIN shakes and clears. Physical keyboard works.
- 5 wrong PINs lock that store for 15 minutes; each further 5 doubles the lock, up to 24 hours. Existing sessions keep working.
- Admin sets the PIN when creating a store, can reset it, and can unlock a store. Admin keeps username + password.
- A store without a PIN is told to ask the admin. Merchant passwords no longer log in.

**Builder's calls**
- Attempts are counted in Postgres under a row lock *before* the PIN is checked, so parallel guesses cannot skip the limit.
- PINs are stored as salted scrypt hashes, readable by the service role only.
- A correct PIN is exchanged for a normal Supabase session (admin magic-link token verified on the server), so tokens, refresh and dashboards are unchanged.

**Non-goals:** several staff per store, store photos, remembering a device.
