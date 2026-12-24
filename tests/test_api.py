import hashlib
import hmac
import json
import os
import time
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

os.environ.setdefault("DATABASE_URL", "sqlite:///./test_tomato.db")
os.environ.setdefault("ENABLE_EVAL_ACTORS", "true")

from app.main import app
from app.db import connect


def auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def signed_webhook(order_id: str, event_id: str, amount: float) -> tuple[bytes, str]:
    body = json.dumps(
        {
            "id": event_id,
            "type": "payment.succeeded",
            "data": {"order_id": order_id, "amount": amount},
        },
        separators=(",", ":"),
    ).encode()
    timestamp = str(int(time.time()))
    signature = hmac.new(
        b"whsec_aiopen_r2_test",
        f"{timestamp}.{body.decode()}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return body, f"t={timestamp},v1={signature}"


def test_order_lifecycle_and_idempotency():
    Path("test_tomato.db").unlink(missing_ok=True)
    with TestClient(app) as client:
        actors = client.post(
            "/api/eval/actors",
            json={
                "riders": 1,
                "restaurants": 1,
                "customers": 1,
                "near": {"lat": 12.97, "lng": 77.59},
                "rider_capacity": 2,
            },
        ).json()
        customer = actors["customers"][0]
        restaurant = actors["restaurants"][0]
        rider = actors["riders"][0]
        order_body = {
            "restaurant_id": restaurant["id"],
            "total": 250,
            "items": [{"sku": "pizza", "quantity": 1}],
            "delivery_location": {"lat": 12.971, "lng": 77.594},
        }
        headers = {
            **auth(customer["token"]),
            "Idempotency-Key": "test-key",
        }
        first = client.post("/api/orders", json=order_body, headers=headers)
        second = client.post("/api/orders", json=order_body, headers=headers)
        assert first.status_code == 200
        assert second.status_code == 200
        assert first.json()["id"] == second.json()["id"]

        order_id = first.json()["id"]
        body, signature = signed_webhook(order_id, "evt_1", 250)
        webhook = client.post(
            "/api/payments/webhook",
            content=body,
            headers={"X-Signature": signature, "Content-Type": "application/json"},
        )
        assert webhook.status_code == 200

        accepted = client.post(
            f"/api/orders/{order_id}/status",
            json={"status": "ACCEPTED"},
            headers=auth(restaurant["token"]),
        )
        assert accepted.status_code == 200
        assert accepted.json()["status"] == "ACCEPTED"

        ready = client.post(
            f"/api/orders/{order_id}/status",
            json={"status": "READY"},
            headers=auth(restaurant["token"]),
        )
        assert ready.status_code == 200

        offers = client.get(
            f"/api/riders/{rider['id']}/offers",
            headers=auth(rider["token"]),
        )
        assert offers.status_code == 200
        assert offers.json()["offers"][0]["order_id"] == order_id

        offer_id = offers.json()["offers"][0]["offer_id"]
        accepted_offer = client.post(
            f"/api/riders/{rider['id']}/offers/{offer_id}/accept",
            headers=auth(rider["token"]),
        )
        assert accepted_offer.status_code == 200

        illegal = client.post(
            f"/api/orders/{order_id}/status",
            json={"status": "DELIVERED"},
            headers=auth(rider["token"]),
        )
        assert illegal.status_code == 409

        picked_up = client.post(
            f"/api/orders/{order_id}/status",
            json={"status": "PICKED_UP"},
            headers=auth(rider["token"]),
        )
        assert picked_up.status_code == 200
        delivered = client.post(
            f"/api/orders/{order_id}/status",
            json={"status": "DELIVERED"},
            headers=auth(rider["token"]),
        )
        assert delivered.status_code == 200

        with closing(connect()) as connection:
            active_assignments = connection.execute(
                "SELECT COUNT(*) AS count FROM rider_assignments "
                "WHERE rider_id=? AND active=1",
                (rider["id"],),
            ).fetchone()["count"]
        assert active_assignments == 0

        support = client.post(
            "/api/support/ask",
            json={"order_id": order_id, "question": "why is it late?"},
            headers=auth(customer["token"]),
        )
        assert support.status_code == 200
        assert support.json()["status"] == "DELIVERED"
        assert support.json()["delay_reason"] == "not_late"


def test_forged_webhook_rejected():
    with TestClient(app) as client:
        body = json.dumps(
            {
                "id": "evt_forged",
                "type": "payment.succeeded",
                "data": {"order_id": "missing", "amount": 10},
            }
        ).encode()
        timestamp = str(int(time.time()))
        response = client.post(
            "/api/payments/webhook",
            content=body,
            headers={
                "X-Signature": f"t={timestamp},v1={'0' * 64}",
                "Content-Type": "application/json",
            },
        )
        assert response.status_code == 401
