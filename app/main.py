import asyncio
import hashlib
import hmac
import json
import time
import uuid
from contextlib import asynccontextmanager, closing

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.auth import create_token, get_actor, require_role
from app.config import settings
from app.db import connect, init_db, transaction
from app.dispatch import dispatch_worker
from app.errors import http_handler, validation_handler
from app.schemas import EvalActors, Location, OrderCreate, StatusUpdate, SupportAsk
from app.services import (
    available_riders,
    haversine_km,
    make_id,
    now,
    order_dict,
)
from app.support_tools import run_support_tool


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    await dispatch_worker.start()
    yield
    await dispatch_worker.stop()


app = FastAPI(
    title="Tomato Live",
    version="1.0.0",
    description="Order dispatch and live tracking backend",
    lifespan=lifespan,
)
app.add_exception_handler(RequestValidationError, validation_handler)
app.add_exception_handler(StarletteHTTPException, http_handler)


def _order_response(order_row) -> dict:
    order = order_dict(order_row)
    order["items"] = json.loads(order["items"])
    order["delivery_location"] = {
        "lat": order.pop("delivery_lat"),
        "lng": order.pop("delivery_lng"),
    }
    return order


def _actor_or_404(actor_id: str, role: str | None = None) -> dict:
    with closing(connect()) as connection:
        actor = connection.execute(
            "SELECT id, role, capacity FROM actors WHERE id = ?", (actor_id,)
        ).fetchone()
    if actor is None or (role and actor["role"] != role):
        raise HTTPException(status_code=404, detail="Actor not found")
    return dict(actor)


@app.get("/health")
async def health():
    return {"ok": True}


@app.get("/")
async def root():
    return {
        "name": "Tomato Live",
        "status": "ok",
        "docs": "/docs",
        "health": "/health",
    }


@app.post("/api/eval/actors")
async def eval_actors(payload: EvalActors):
    if not settings.eval_enabled:
        raise HTTPException(status_code=404, detail="Eval actors disabled")
    result = {"riders": [], "restaurants": [], "customers": []}
    with transaction() as connection:
        for role, count in (
            ("rider", payload.riders),
            ("restaurant", payload.restaurants),
            ("customer", payload.customers),
        ):
            for _ in range(count):
                actor_id = make_id(role)
                capacity = payload.rider_capacity if role == "rider" else 0
                token = create_token(actor_id, role)
                connection.execute(
                    "INSERT INTO actors (id, role, capacity, token, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (actor_id, role, capacity, token, now()),
                )
                item = {"id": actor_id, "token": token}
                if role == "rider":
                    item["capacity"] = capacity
                    connection.execute(
                        "INSERT INTO locations (rider_id, lat, lng, updated_at) "
                        "VALUES (?, ?, ?, ?)",
                        (actor_id, payload.near.lat, payload.near.lng, now()),
                    )
                result[role + "s"].append(item)
    return result


@app.post("/api/orders")
async def create_order(
    payload: OrderCreate,
    idempotency_key: str = Header(..., alias="Idempotency-Key"),
    actor: dict = Depends(get_actor),
):
    require_role(actor, "customer", "admin")
    if not idempotency_key.strip():
        raise HTTPException(status_code=422, detail="Idempotency-Key is required")
    customer_id = actor["id"] if actor["role"] == "customer" else payload.restaurant_id
    with transaction() as connection:
        existing = connection.execute(
            "SELECT * FROM orders WHERE customer_id = ? AND idempotency_key = ?",
            (customer_id, idempotency_key),
        ).fetchone()
        if existing:
            return _order_response(existing)
        restaurant = connection.execute(
            "SELECT id FROM actors WHERE id = ? AND role = 'restaurant'",
            (payload.restaurant_id,),
        ).fetchone()
        if restaurant is None:
            raise HTTPException(status_code=404, detail="Restaurant not found")
        order_id = make_id("order")
        timestamp = now()
        connection.execute(
            """
            INSERT INTO orders (
                id, customer_id, restaurant_id, status, payment_status, total,
                items, delivery_lat, delivery_lng, idempotency_key,
                created_at, updated_at
            ) VALUES (?, ?, ?, 'PLACED', 'pending', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order_id,
                customer_id,
                payload.restaurant_id,
                payload.total,
                json.dumps(payload.items),
                payload.delivery_location.lat,
                payload.delivery_location.lng,
                idempotency_key,
                timestamp,
                timestamp,
            ),
        )
        connection.execute(
            "INSERT INTO order_status_events "
            "(order_id, status, actor_id, created_at) VALUES (?, 'PLACED', ?, ?)",
            (order_id, actor["id"], timestamp),
        )
        row = connection.execute(
            "SELECT * FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
    return _order_response(row)


@app.post("/api/orders/{order_id}/status")
async def update_order_status(
    order_id: str,
    payload: StatusUpdate,
    actor: dict = Depends(get_actor),
):
    with transaction() as connection:
        order = connection.execute(
            "SELECT * FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        target = payload.status.upper()
        current = order["status"]
        allowed = {
            "PLACED": {"ACCEPTED", "CANCELLED"},
            "ACCEPTED": {"READY", "CANCELLED"},
            "READY": {"PICKED_UP", "CANCELLED"},
            "PICKED_UP": {"DELIVERED", "CANCELLED"},
            "DELIVERED": set(),
            "CANCELLED": set(),
        }
        if target not in allowed.get(current, set()):
            raise HTTPException(
                status_code=409,
                detail=f"Cannot transition from {current} to {target}",
            )
        if target == "ACCEPTED":
            require_role(actor, "restaurant", "admin")
            if actor["role"] == "restaurant" and actor["id"] != order["restaurant_id"]:
                raise HTTPException(status_code=403, detail="Not your restaurant")
            if order["payment_status"] != "succeeded":
                raise HTTPException(
                    status_code=409, detail="Payment has not succeeded"
                )
        elif target == "READY":
            require_role(actor, "restaurant", "admin")
        elif target in {"PICKED_UP", "DELIVERED"}:
            require_role(actor, "rider", "admin")
            if actor["role"] == "rider" and actor["id"] != order["assigned_rider_id"]:
                raise HTTPException(status_code=403, detail="Not assigned rider")
        elif target == "CANCELLED":
            require_role(actor, "customer", "restaurant", "admin")
        timestamp = now()
        connection.execute(
            "UPDATE orders SET status = ?, updated_at = ? WHERE id = ?",
            (target, timestamp, order_id),
        )
        connection.execute(
            "INSERT INTO order_status_events "
            "(order_id, status, actor_id, created_at) VALUES (?, ?, ?, ?)",
            (order_id, target, actor["id"], timestamp),
        )
        if target in {"DELIVERED", "CANCELLED"}:
            connection.execute(
                "UPDATE rider_assignments SET active=0 "
                "WHERE order_id=? AND active=1",
                (order_id,),
            )
        row = connection.execute(
            "SELECT * FROM orders WHERE id = ?", (order_id,)
        ).fetchone()
    if target == "READY":
        await dispatch_worker.enqueue(order_id)
    return _order_response(row)


@app.post("/api/riders/{rider_id}/location")
async def update_location(
    rider_id: str,
    payload: Location,
    actor: dict = Depends(get_actor),
):
    require_role(actor, "rider", "admin")
    if actor["role"] == "rider" and actor["id"] != rider_id:
        raise HTTPException(status_code=403, detail="Not your rider account")
    _actor_or_404(rider_id, "rider")
    with transaction() as connection:
        connection.execute(
            """
            INSERT INTO locations (rider_id, lat, lng, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(rider_id) DO UPDATE SET
                lat=excluded.lat, lng=excluded.lng, updated_at=excluded.updated_at
            """,
            (rider_id, payload.lat, payload.lng, now()),
        )
    return {"ok": True}


@app.post("/api/riders/{rider_id}/offers/{offer_id}/accept")
async def accept_offer(
    rider_id: str,
    offer_id: str,
    actor: dict = Depends(get_actor),
):
    require_role(actor, "rider", "admin")
    if actor["role"] == "rider" and actor["id"] != rider_id:
        raise HTTPException(status_code=403, detail="Not your rider account")
    with transaction() as connection:
        offer = connection.execute(
            "SELECT * FROM offers WHERE id = ?", (offer_id,)
        ).fetchone()
        if offer is None or offer["rider_id"] != rider_id:
            raise HTTPException(status_code=404, detail="Offer not found")
        if offer["status"] != "pending":
            raise HTTPException(status_code=409, detail="Offer is no longer pending")
        if now() >= offer["expires_at"]:
            connection.execute(
                "UPDATE offers SET status='expired' WHERE id=?", (offer_id,)
            )
            raise HTTPException(status_code=409, detail="Offer expired")
        order = connection.execute(
            "SELECT * FROM orders WHERE id = ?", (offer["order_id"],)
        ).fetchone()
        if order is None or order["status"] != "READY":
            raise HTTPException(status_code=409, detail="Order is no longer dispatchable")
        rider = connection.execute(
            "SELECT capacity FROM actors WHERE id = ?", (rider_id,)
        ).fetchone()
        active = connection.execute(
            "SELECT COUNT(*) AS count FROM rider_assignments "
            "WHERE rider_id = ? AND active = 1",
            (rider_id,),
        ).fetchone()["count"]
        if active >= rider["capacity"]:
            raise HTTPException(status_code=409, detail="Rider capacity reached")
        connection.execute(
            "UPDATE offers SET status='accepted' WHERE id=?", (offer_id,)
        )
        connection.execute(
            "INSERT INTO rider_assignments (order_id, rider_id, active) "
            "VALUES (?, ?, 1)",
            (offer["order_id"], rider_id),
        )
        connection.execute(
            "UPDATE orders SET assigned_rider_id=?, updated_at=? WHERE id=?",
            (rider_id, now(), offer["order_id"]),
        )
    return {"accepted": True, "offer_id": offer_id, "order_id": offer["order_id"]}


@app.get("/api/riders/{rider_id}/offers")
async def get_offers(rider_id: str, actor: dict = Depends(get_actor)):
    require_role(actor, "rider", "admin")
    if actor["role"] == "rider" and actor["id"] != rider_id:
        raise HTTPException(status_code=403, detail="Not your rider account")
    with closing(connect()) as connection:
        rows = connection.execute(
            "SELECT id, order_id FROM offers "
            "WHERE rider_id=? AND status='pending' AND expires_at > ? "
            "ORDER BY created_at",
            (rider_id, now()),
        ).fetchall()
    return {
        "offers": [
            {"offer_id": row["id"], "order_id": row["order_id"]} for row in rows
        ]
    }


@app.get("/api/orders/{order_id}")
async def get_order(order_id: str, actor: dict = Depends(get_actor)):
    with closing(connect()) as connection:
        row = connection.execute(
            "SELECT * FROM orders WHERE id=?", (order_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Order not found")
    if actor["role"] == "customer" and row["customer_id"] != actor["id"]:
        raise HTTPException(status_code=403, detail="Not your order")
    if actor["role"] == "restaurant" and row["restaurant_id"] != actor["id"]:
        raise HTTPException(status_code=403, detail="Not your order")
    if actor["role"] == "rider" and row["assigned_rider_id"] != actor["id"]:
        raise HTTPException(status_code=403, detail="Not your order")
    return _order_response(row)


@app.get("/api/orders/{order_id}/track")
async def track_order(
    order_id: str,
    token: str | None = Query(default=None),
    authorization: str | None = Header(default=None),
):
    if token:
        authorization = f"Bearer {token}"
    actor = get_actor(authorization)
    order = await get_order(order_id, actor)

    async def stream():
        while True:
            with closing(connect()) as connection:
                current = connection.execute(
                    "SELECT * FROM orders WHERE id=?", (order_id,)
                ).fetchone()
                location = connection.execute(
                    "SELECT lat, lng, updated_at FROM locations "
                    "WHERE rider_id=?",
                    (current["assigned_rider_id"],),
                ).fetchone()
            distance = 0.0
            eta_seconds = 0
            if location:
                distance = haversine_km(
                    location["lat"],
                    location["lng"],
                    current["delivery_lat"],
                    current["delivery_lng"],
                )
                eta_seconds = round(distance / 30 * 3600)
            event = {
                "status": current["status"],
                "rider_location": dict(location) if location else None,
                "distance_km": round(distance, 3),
                "eta_seconds": eta_seconds,
            }
            yield f"data: {json.dumps(event)}\n\n"
            await asyncio.sleep(2)

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/api/payments/webhook")
async def payment_webhook(
    request: Request,
    x_signature: str = Header(..., alias="X-Signature"),
):
    raw = await request.body()
    parts = dict(item.split("=", 1) for item in x_signature.split(","))
    timestamp = parts.get("t")
    signature = parts.get("v1")
    if not timestamp or not signature:
        raise HTTPException(status_code=400, detail="Invalid signature header")
    if abs(time.time() - int(timestamp)) > 300:
        raise HTTPException(status_code=400, detail="Signature timestamp expired")
    expected = hmac.new(
        settings.webhook_secret.encode(),
        f"{timestamp}.{raw.decode()}".encode(),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="Invalid signature")
    payload = json.loads(raw)
    if payload.get("type") != "payment.succeeded":
        return {"ok": True}
    event_id = payload.get("id")
    data = payload.get("data", {})
    order_id = data.get("order_id")
    if not event_id or not order_id:
        raise HTTPException(status_code=422, detail="Invalid webhook payload")
    with transaction() as connection:
        existing = connection.execute(
            "SELECT event_id FROM webhook_events WHERE event_id=?", (event_id,)
        ).fetchone()
        if existing:
            return {"ok": True, "duplicate": True}
        order = connection.execute(
            "SELECT id, total FROM orders WHERE id=?", (order_id,)
        ).fetchone()
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        if data.get("amount") is None or abs(float(data["amount"]) - order["total"]) > 0.001:
            raise HTTPException(status_code=400, detail="Payment amount mismatch")
        connection.execute(
            "UPDATE orders SET payment_status='succeeded', updated_at=? "
            "WHERE id=?",
            (now(), order_id),
        )
        connection.execute(
            "INSERT INTO webhook_events (event_id, order_id, processed_at) "
            "VALUES (?, ?, ?)",
            (event_id, order_id, now()),
        )
    return {"ok": True}


@app.post("/api/support/ask")
async def support_ask(payload: SupportAsk, actor: dict = Depends(get_actor)):
    require_role(actor, "customer", "admin")
    try:
        order = run_support_tool(
            "get_order_status", {"order_id": payload.order_id}
        )
    except LookupError:
        raise HTTPException(status_code=404, detail="Order not found")
    if actor["role"] == "customer" and order["customer_id"] != actor["id"]:
        raise HTTPException(status_code=403, detail="Not your order")
    question = payload.question.lower()
    delay_classification = run_support_tool(
        "classify_delay_reason", {"status": order["status"]}
    )
    if "late" in question or "why" in question:
        answer_by_reason = {
            "awaiting_payment_or_restaurant_acceptance": (
                "Your order is waiting for payment or restaurant acceptance."
            ),
            "restaurant_preparation": (
                "Your order is with the restaurant and is being prepared."
            ),
            "rider_dispatch": (
                "Your order is ready and waiting for rider dispatch."
            ),
            "rider_en_route": "Your rider is en route to the delivery location.",
            "not_late": "Your order has been delivered.",
            "cancelled": "Your order was cancelled.",
        }
        answer = answer_by_reason.get(
            delay_classification["delay_reason"],
            f"Your order is currently {order['status'].lower()}.",
        )
    else:
        answer = f"Your order is currently {order['status'].lower()}."
    return {
        "answer": answer,
        "order_id": order["id"],
        "status": order["status"],
        "delay_reason": delay_classification["delay_reason"],
    }
