"""Admin API for creating and managing merchant stores."""
import re
import secrets

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from admin_auth import current_admin, current_staff, staff_db, staff_auth_client
from parallel import run_parallel
from store_pin import hash_pin, verify_pin

router = APIRouter(prefix="/staff", tags=["staff"])
USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
PIN_PATTERN = r"^[0-9]{4}$"
CLEAR_PIN_LOCK = {"pin_failed_attempts": 0, "pin_locked_until": None}


class LoginRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=8, max_length=128)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=1, max_length=4096)


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(min_length=8, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


class CreateStoreRequest(BaseModel):
    store_name: str = Field(min_length=1, max_length=100)
    username: str = Field(min_length=3, max_length=32)
    pin: str = Field(pattern=PIN_PATTERN)


class PinLoginRequest(BaseModel):
    store_id: str = Field(min_length=1, max_length=64)
    pin: str = Field(pattern=PIN_PATTERN)


class SetPinRequest(BaseModel):
    pin: str = Field(pattern=PIN_PATTERN)


class StoreStatusRequest(BaseModel):
    is_open: bool


def _session_payload(auth_response) -> dict:
    session = auth_response.session
    if not session:
        raise HTTPException(401, "Incorrect email or password")
    return {
        "access_token": session.access_token,
        "refresh_token": session.refresh_token,
        "expires_in": session.expires_in,
    }


@router.post("/login")
def login(body: LoginRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    username = body.username.strip().lower()
    try:
        account = staff_db().table("staff_accounts").select("email").eq("username", username).limit(1).execute().data or []
        email = account[0]["email"] if account else f"{username}@accounts.canteen.local"
        result = staff_auth_client().auth.sign_in_with_password({
            "email": email, "password": body.password,
        })
    except Exception:
        raise HTTPException(401, "Incorrect email or password") from None
    payload = _session_payload(result)
    # Authorization is checked immediately, before a token is returned to the web app.
    try:
        user_id = str(result.user.id)
        rows = staff_db().table("staff_accounts").select("role").eq("user_id", user_id).limit(1).execute().data or []
        allowed = bool(rows)
        if not allowed:
            raise HTTPException(403, "This account has no staff access")
        if rows[0]["role"] == "merchant":
            raise HTTPException(403, "ร้านค้าเข้าสู่ระบบด้วย PIN ที่หน้าร้านค้า")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "Unable to check staff access") from None
    return payload


@router.get("/profiles")
def profiles(response: Response):
    """Public store picker for the merchant login page."""
    response.headers["Cache-Control"] = "no-store"
    try:
        db = staff_db()
        rows, accounts = run_parallel(
            lambda: db.table("stores").select("id,name,is_open").order("name").execute().data or [],
            lambda: db.table("staff_accounts").select("store_id,pin_hash").eq("role", "merchant").execute().data or [],
        )
    except Exception:
        raise HTTPException(503, "โหลดรายชื่อร้านไม่สำเร็จ") from None
    has_pin = {row["store_id"]: bool(row["pin_hash"]) for row in accounts}
    return {"stores": [{**store, "has_pin": has_pin[store["id"]]} for store in rows if store["id"] in has_pin]}


def _locked(seconds: int) -> HTTPException:
    minutes = max(1, -(-seconds // 60))
    wait = f"{minutes} นาที" if minutes < 60 else f"{-(-minutes // 60)} ชั่วโมง"
    return HTTPException(423, f"ใส่ PIN ผิดหลายครั้ง ลองใหม่ได้ในอีก {wait}\nหรือให้แอดมินปลดล็อก")


@router.post("/pin-login")
def pin_login(body: PinLoginRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        # Counts this attempt first, so parallel guesses cannot pass the limit.
        attempt = staff_db().rpc("begin_pin_attempt", {"p_store_id": body.store_id}).execute().data
    except Exception:
        raise HTTPException(503, "เข้าสู่ระบบไม่สำเร็จ ลองใหม่อีกครั้ง") from None
    if attempt["status"] == "not_found":
        raise HTTPException(404, "ไม่พบร้านนี้")
    if attempt["status"] == "no_pin":
        raise HTTPException(409, "ร้านนี้ยังไม่มี PIN ให้แอดมินตั้ง PIN ก่อน")
    if attempt["status"] == "locked":
        raise _locked(attempt["retry_after"])
    if not verify_pin(body.pin, attempt["pin_hash"]):
        if attempt["remaining"] == 0:
            raise _locked(attempt["retry_after"])
        raise HTTPException(401, f"PIN ไม่ถูกต้อง ลองได้อีก {attempt['remaining']} ครั้ง")
    try:
        staff_db().table("staff_accounts").update(CLEAR_PIN_LOCK).eq("user_id", attempt["user_id"]).execute()
        # Trade the verified PIN for a normal Supabase session; no email is sent.
        link = staff_db().auth.admin.generate_link({"type": "magiclink", "email": attempt["email"]})
        return _session_payload(staff_auth_client().auth.verify_otp({
            "token_hash": link.properties.hashed_token, "type": "magiclink",
        }))
    except Exception:
        raise HTTPException(503, "เข้าสู่ระบบไม่สำเร็จ ลองใหม่อีกครั้ง") from None


@router.post("/refresh")
def refresh(body: RefreshRequest, response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return _session_payload(staff_auth_client().auth.refresh_session(body.refresh_token))
    except Exception:
        raise HTTPException(401, "Staff session has expired") from None


@router.get("/me")
def me(response: Response, staff=Depends(current_staff)):
    response.headers["Cache-Control"] = "no-store"
    return {"staff": staff}


@router.post("/password")
def change_password(body: ChangePasswordRequest, staff=Depends(current_staff)):
    if body.current_password == body.new_password:
        raise HTTPException(422, "New password must be different from the current password")
    try:
        staff_auth_client().auth.sign_in_with_password({
            "email": staff["email"], "password": body.current_password,
        })
    except Exception:
        raise HTTPException(401, "Current password is incorrect") from None
    try:
        staff_db().auth.admin.update_user_by_id(
            staff["user_id"], {"password": body.new_password},
        )
    except Exception:
        raise HTTPException(503, "Unable to change password") from None
    return {"message": "Password changed"}


@router.get("/stores")
def stores(response: Response, _admin=Depends(current_admin)):
    response.headers["Cache-Control"] = "no-store"
    rows = staff_db().table("stores").select("id,name,is_open,created_at").order("created_at").execute().data or []
    accounts = staff_db().table("staff_accounts").select("email,store_id,pin_hash,pin_locked_until").eq("role", "merchant").execute().data or []
    by_store = {row["store_id"]: row for row in accounts}
    return {"stores": [{
        **store,
        "email": by_store.get(store["id"], {}).get("email"),
        "has_pin": bool(by_store.get(store["id"], {}).get("pin_hash")),
        "pin_locked_until": by_store.get(store["id"], {}).get("pin_locked_until"),
    } for store in rows]}


@router.post("/stores", status_code=201)
def create_store(body: CreateStoreRequest, _admin=Depends(current_admin)):
    name = body.store_name.strip()
    username = body.username.strip().lower()
    if not name:
        raise HTTPException(422, "Store name is required")
    if not USERNAME_RE.fullmatch(username):
        raise HTTPException(422, "Username must be 3-32 lowercase letters, numbers, dot, dash or underscore")
    if username == "admin":
        raise HTTPException(422, "This username is reserved")
    email = f"{username}@accounts.canteen.local"
    try:
        created = staff_db().auth.admin.create_user({
            "email": email, "password": secrets.token_urlsafe(32), "email_confirm": True,
        }).user
    except Exception:
        raise HTTPException(409, "This username is already in use") from None
    store_id = str(created.id)
    try:
        store = staff_db().table("stores").insert({"id": store_id, "name": name, "is_open": True}).execute().data[0]
        staff_db().table("staff_accounts").insert({
            "user_id": store_id, "username": username, "email": email, "role": "merchant", "store_id": store_id,
            "pin_hash": hash_pin(body.pin),
        }).execute()
    except Exception:
        try:
            staff_db().auth.admin.delete_user(store_id)
        finally:
            staff_db().table("stores").delete().eq("id", store_id).execute()
        raise HTTPException(503, "Unable to create store account") from None
    return {"store": {**store, "email": email}}


@router.patch("/stores/{store_id}")
def update_store_status(store_id: str, body: StoreStatusRequest, _admin=Depends(current_admin)):
    rows = staff_db().table("stores").update({"is_open": body.is_open}).eq("id", store_id).execute().data or []
    if not rows:
        raise HTTPException(404, "Store not found")
    return {"store": rows[0]}


def _update_pin_fields(store_id: str, values: dict) -> None:
    rows = (staff_db().table("staff_accounts").update(values)
            .eq("store_id", store_id).eq("role", "merchant").execute().data or [])
    if not rows:
        raise HTTPException(404, "Store not found")


@router.put("/stores/{store_id}/pin")
def set_store_pin(store_id: str, body: SetPinRequest, _admin=Depends(current_admin)):
    _update_pin_fields(store_id, {"pin_hash": hash_pin(body.pin), **CLEAR_PIN_LOCK})
    return {"message": "PIN updated"}


@router.post("/stores/{store_id}/unlock")
def unlock_store(store_id: str, _admin=Depends(current_admin)):
    _update_pin_fields(store_id, CLEAR_PIN_LOCK)
    return {"message": "Store unlocked"}
