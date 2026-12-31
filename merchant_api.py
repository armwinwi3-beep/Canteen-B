"""Merchant-scoped menu and order management API."""
from decimal import Decimal
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from datetime import date, datetime, time, timedelta, timezone
from uuid import UUID, uuid4
from pydantic import BaseModel, Field

from admin_auth import current_staff, staff_db
from line_notifications import notify_order_status
from catalog import _rpc_failure, place_order
from parallel import run_parallel

router = APIRouter(prefix="/merchant", tags=["merchant"])
ORDER_STATUSES = {"pending", "cooking", "ready", "completed", "cancelled"}
PICKUP_SLOTS = 6  # numbered places on the counter; the merchant page shows the same number


class ProductCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    price: Decimal = Field(ge=0, decimal_places=2)
    cost: Decimal = Field(default=Decimal("0"), ge=0, decimal_places=2)
    stock: int = Field(default=0, ge=0)
    is_tracking: bool = False


class ProductUpdate(ProductCreate):
    pass


class OrderStatusUpdate(BaseModel):
    status: str
    # Only for "ready"; left out when the food is handed over at the counter.
    slot: int | None = Field(default=None, ge=1, le=PICKUP_SLOTS)


class OrderVoid(BaseModel):
    reason: str = Field(min_length=1, max_length=200)
    restock: bool = True


class StoreOpenUpdate(BaseModel):
    is_open: bool


class ExpenseCreate(BaseModel):
    description: str = Field(min_length=1, max_length=200)
    amount: Decimal = Field(gt=0, decimal_places=2)
    expense_date: date


class WalkInItem(BaseModel):
    product_id: str
    qty: int = Field(ge=1, le=99)


class WalkInOrderCreate(BaseModel):
    customer_name: str = Field(default="ลูกค้าหน้าร้าน", max_length=100)
    items: list[WalkInItem] = Field(min_length=1, max_length=50)


def merchant(staff: dict = Depends(current_staff)) -> dict:
    if staff.get("role") != "merchant" or not staff.get("store_id"):
        raise HTTPException(403, "Merchant access is required")
    return staff


def no_cache(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/dashboard")
def dashboard(response: Response, account=Depends(merchant)):
    no_cache(response)
    store_id = account["store_id"]
    db = staff_db()
    stores, products, orders = run_parallel(
        lambda: db.table("stores").select("id,name,is_open").eq("id", store_id).limit(1).execute().data or [],
        lambda: db.table("products").select("id,name,price,cost,stock,is_tracking,image_url,created_at").eq("merchant_id", store_id).order("created_at").execute().data or [],
        lambda: db.table("orders").select("id,order_code,customer_name,order_type,total_price,status,pickup_slot,created_at").eq("merchant_id", store_id).order("created_at", desc=True).limit(100).execute().data or [],
    )
    if not stores:
        raise HTTPException(404, "Store not found")
    order_ids = [row["id"] for row in orders]
    items = []
    if order_ids:
        items = staff_db().table("order_items").select("id,order_id,product_id,name,qty,price,cost").in_("order_id", order_ids).execute().data or []
    by_order: dict[str, list] = {}
    for item in items:
        by_order.setdefault(str(item.get("order_id")), []).append(item)
    return {
        "account": account,
        "store": stores[0],
        "products": products,
        "orders": [{**order, "items": by_order.get(str(order["id"]), [])} for order in orders],
    }


@router.patch("/store")
def update_store_open(body: StoreOpenUpdate, account=Depends(merchant)):
    """Open or close the merchant's own store for online orders. Walk-in orders always work."""
    rows = staff_db().table("stores").update({"is_open": body.is_open}).eq("id", account["store_id"]).execute().data or []
    if not rows:
        raise HTTPException(404, "Store not found")
    return {"store": {key: rows[0][key] for key in ("id", "name", "is_open")}}


@router.post("/products", status_code=201)
def create_product(body: ProductCreate, account=Depends(merchant)):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Product name is required")
    row = {
        "name": name,
        "price": float(body.price),
        "cost": float(body.cost),
        "stock": body.stock,
        "is_tracking": body.is_tracking,
        "merchant_id": account["store_id"],
    }
    created = staff_db().table("products").insert(row).execute().data or []
    if not created:
        raise HTTPException(503, "Unable to create product")
    return {"product": created[0]}


@router.put("/products/{product_id}")
def update_product(product_id: str, body: ProductUpdate, account=Depends(merchant)):
    name = body.name.strip()
    if not name:
        raise HTTPException(422, "Product name is required")
    changes = {"name": name, "price": float(body.price), "cost": float(body.cost), "stock": body.stock, "is_tracking": body.is_tracking}
    rows = staff_db().table("products").update(changes).eq("id", product_id).eq("merchant_id", account["store_id"]).execute().data or []
    if not rows:
        raise HTTPException(404, "Product not found")
    return {"product": rows[0]}


@router.patch("/orders/{order_id}")
def update_order_status(order_id: str, body: OrderStatusUpdate, account=Depends(merchant)):
    if body.status not in ORDER_STATUSES:
        raise HTTPException(422, "Invalid order status")
    if body.slot is not None and body.status != "ready":
        raise HTTPException(422, "Only a ready order has a pickup slot")
    try:
        # Locks the order; cancelling returns tracked stock in the same transaction.
        result = staff_db().rpc("set_order_status", {
            "p_order_id": order_id, "p_merchant_id": account["store_id"], "p_status": body.status,
            "p_slot": body.slot,
        }).execute().data
    except Exception as exc:
        message, code = _rpc_failure(exc)
        if message == "order_not_found" or code == "22P02":
            raise HTTPException(404, "Order not found") from None
        if message == "slot_taken":
            raise HTTPException(409, "ช่องนี้มีจานรออยู่แล้ว กรุณาเลือกช่องอื่น") from None
        if message == "order_cancelled":
            raise HTTPException(409, "This order was already cancelled") from None
        if message == "order_failed":
            raise HTTPException(409, "ออเดอร์นี้ค้างเกิน 24 ชั่วโมงและถูกปิดเป็นล้มเหลวแล้ว") from None
        if message == "order_voided":
            raise HTTPException(409, "บิลนี้ถูกวอยด์แล้ว") from None
        raise HTTPException(503, "Unable to update order") from None
    if not isinstance(result, dict) or not isinstance(result.get("order"), dict):
        raise HTTPException(503, "Unable to update order")
    order = result["order"]
    if result.get("changed"):
        # Sent before replying: Vercel can freeze the function once the response is out.
        _notify_with_store_name(order, account["store_id"])
    return {"order": order}


@router.post("/orders/{order_id}/void")
def void_order(order_id: str, body: OrderVoid, account=Depends(merchant)):
    """Take a finished bill out of sales but keep it, with its reason, on record."""
    reason = body.reason.strip()
    if not reason:
        raise HTTPException(422, "กรุณาระบุเหตุผลที่วอยด์บิล")
    try:
        result = staff_db().rpc("void_order", {
            "p_order_id": order_id, "p_merchant_id": account["store_id"],
            "p_reason": reason, "p_restock": body.restock,
        }).execute().data
    except Exception as exc:
        message, code = _rpc_failure(exc)
        if message == "order_not_found" or code == "22P02":
            raise HTTPException(404, "ไม่พบบิลนี้") from None
        if message == "order_not_completed":
            raise HTTPException(409, "วอยด์ได้เฉพาะบิลที่ลูกค้ารับแล้ว") from None
        raise HTTPException(503, "วอยด์บิลไม่สำเร็จ กรุณาลองใหม่") from None
    if not isinstance(result, dict) or not isinstance(result.get("order"), dict):
        raise HTTPException(503, "วอยด์บิลไม่สำเร็จ กรุณาลองใหม่")
    return {"order": result["order"]}


def _notify_with_store_name(order: dict, store_id: str) -> None:
    try:
        stores = staff_db().table("stores").select("name").eq("id", store_id).limit(1).execute().data or []
    except Exception:
        stores = []  # the status is already saved; a missing name must not fail the request
    notify_order_status(order, stores[0]["name"] if stores else "ร้านอาหาร")


@router.post("/walk-in-orders", status_code=201)
def create_walk_in_order(body: WalkInOrderCreate, account=Depends(merchant)):
    db = staff_db()
    stores = db.table("stores").select("id,name").eq("id", account["store_id"]).limit(1).execute().data or []
    if not stores:
        raise HTTPException(404, "Store not found")
    customer_name = body.customer_name.strip() or "ลูกค้าหน้าร้าน"
    created = place_order(db, stores[0], "walk_in", body.items, None, customer_name)
    order_id = created["id"]
    return {"order":{"id":order_id,"order_code":created["order_code"],"customer_name":customer_name,"total_price":float(created["total_price"]),"status":created["status"],"tracking_path":f"/track/{order_id}"}}

@router.post("/products/{product_id}/image")
async def upload_product_image(product_id: str, image: UploadFile = File(...), account=Depends(merchant)):
    allowed={"image/jpeg":"jpg","image/png":"png","image/webp":"webp"}
    if image.content_type not in allowed: raise HTTPException(422,"Use JPG, PNG or WebP")
    data=await image.read(5*1024*1024+1)
    if len(data)>5*1024*1024: raise HTTPException(413,"Image must be 5 MB or smaller")
    rows=staff_db().table("products").select("id").eq("id",product_id).eq("merchant_id",account["store_id"]).limit(1).execute().data or []
    if not rows: raise HTTPException(404,"Product not found")
    path=f"{account['store_id']}/{product_id}/{uuid4().hex}.{allowed[image.content_type]}"
    staff_db().storage.from_("product-images").upload(path,data,{"content-type":image.content_type,"upsert":"false"})
    url=staff_db().storage.from_("product-images").get_public_url(path)
    staff_db().table("products").update({"image_url":url}).eq("id",product_id).eq("merchant_id",account["store_id"]).execute()
    return {"image_url":url}

@router.post("/expenses", status_code=201)
def create_expense(body: ExpenseCreate, account=Depends(merchant)):
    row={"merchant_id":account["store_id"],"description":body.description.strip(),"amount":float(body.amount),"expense_date":body.expense_date.isoformat()}
    if not row["description"]: raise HTTPException(422,"Description is required")
    return {"expense":(staff_db().table("expenses").insert(row).execute().data or [row])[0]}


@router.put("/expenses/{expense_id}")
def update_expense(expense_id: UUID, body: ExpenseCreate, account=Depends(merchant)):
    description = body.description.strip()
    if not description:
        raise HTTPException(422, "กรุณาระบุรายการ")
    changes = {"description": description, "amount": float(body.amount), "expense_date": body.expense_date.isoformat()}
    rows = staff_db().table("expenses").update(changes).eq("id", str(expense_id)).eq("merchant_id", account["store_id"]).execute().data or []
    if not rows:
        raise HTTPException(404, "ไม่พบรายจ่ายนี้ อาจถูกลบไปแล้ว")
    return {"expense": rows[0]}


@router.delete("/expenses/{expense_id}", status_code=204)
def delete_expense(expense_id: UUID, account=Depends(merchant)):
    rows = staff_db().table("expenses").delete().eq("id", str(expense_id)).eq("merchant_id", account["store_id"]).execute().data or []
    if not rows:
        raise HTTPException(404, "ไม่พบรายจ่ายนี้ อาจถูกลบไปแล้ว")

PAGE_SIZE = 1000
BANGKOK = timezone(timedelta(hours=7))


def _fetch_all(build_query) -> list[dict]:
    """Supabase returns at most 1000 rows per request; a busy month can have more."""
    rows: list[dict] = []
    while True:
        page = build_query().range(len(rows), len(rows) + PAGE_SIZE - 1).execute().data or []
        rows += page
        if len(page) < PAGE_SIZE:
            return rows


def _period_range(day: date, period: str) -> tuple[date, date]:
    """First and last day of the day, Monday-Sunday week or calendar month holding `day`."""
    if period == "week":
        first = day - timedelta(days=day.weekday())
        return first, first + timedelta(days=6)
    if period == "month":
        first = day.replace(day=1)
        return first, (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)
    return day, day


def _totals(orders: list[dict], expenses: list[dict]) -> dict:
    revenue = sum(float(order["total_price"]) for order in orders)
    cost = sum(int(item["qty"]) * float(item.get("cost") or 0) for order in orders for item in order["order_items"])
    expense = sum(float(row["amount"]) for row in expenses)
    return {"revenue": revenue, "cost": cost, "expenses_total": expense,
            "net_income": revenue - cost - expense, "completed_orders": len(orders)}


@router.get("/reports/daily")
def sales_report(day: date, response: Response, period: Literal["day", "week", "month"] = "day", account=Depends(merchant)):
    no_cache(response)
    first, last = _period_range(day, period)
    start = datetime.combine(first, time.min, BANGKOK).astimezone(timezone.utc)
    end = datetime.combine(last, time.min, BANGKOK).astimezone(timezone.utc) + timedelta(days=1)
    db = staff_db()
    store_id = account["store_id"]
    bills, products, expenses = run_parallel(
        lambda: _fetch_all(lambda: db.table("orders")
            .select("id,order_code,customer_name,order_type,total_price,status,created_at,void_reason,voided_at,order_items(product_id,name,qty,price,cost)")
            .eq("merchant_id", store_id).in_("status", ["completed", "voided"])
            .gte("created_at", start.isoformat()).lt("created_at", end.isoformat())
            .order("created_at", desc=True).order("id")),
        lambda: db.table("products").select("id,name,stock,is_tracking").eq("merchant_id", store_id).execute().data or [],
        lambda: _fetch_all(lambda: db.table("expenses").select("id,description,amount,expense_date,created_at")
            .eq("merchant_id", store_id).gte("expense_date", first.isoformat()).lte("expense_date", last.isoformat())
            .order("expense_date", desc=True).order("created_at", desc=True).order("id")),
    )
    # Voided bills are listed but never counted as sales.
    orders = [bill for bill in bills if bill["status"] == "completed"]

    stock = {str(product["id"]): product for product in products}
    sales: dict[str, dict] = {}
    for item in (item for order in orders for item in order["order_items"]):
        product_id = str(item.get("product_id") or "")
        sale = sales.setdefault(product_id, {"product_id": product_id, "name": item["name"], "quantity": 0, "sales": 0.0})
        sale["quantity"] += int(item["qty"])
        sale["sales"] += int(item["qty"]) * float(item["price"])
    product_sales = []
    for product_id, sale in sales.items():
        tracked = bool(stock.get(product_id, {}).get("is_tracking"))
        product_sales.append({**sale, "stock": stock[product_id].get("stock") if tracked else None, "is_tracking": tracked})
    product_sales.sort(key=lambda sale: (-sale["quantity"], sale["name"]))

    report = {"day": day, "period": period, "start": first, "end": last, **_totals(orders, expenses),
              "voided_orders": len(bills) - len(orders), "product_sales": product_sales, "expenses": expenses}
    if period == "day":
        report["bills"] = [{**{key: value for key, value in bill.items() if key != "order_items"},
                            "items": [{key: item[key] for key in ("name", "qty", "price")} for item in bill["order_items"]]}
                           for bill in bills]
    else:
        # Long periods show one line per active day; the bills are on the day view.
        orders_by_day: dict[str, list] = {}
        expenses_by_day: dict[str, list] = {}
        for order in orders:
            local = datetime.fromisoformat(order["created_at"]).astimezone(BANGKOK).date()
            orders_by_day.setdefault(local.isoformat(), []).append(order)
        for row in expenses:
            expenses_by_day.setdefault(str(row["expense_date"]), []).append(row)
        report["days"] = [{"day": key, **_totals(orders_by_day.get(key, []), expenses_by_day.get(key, []))}
                          for key in sorted(orders_by_day.keys() | expenses_by_day.keys(), reverse=True)]
    return report
