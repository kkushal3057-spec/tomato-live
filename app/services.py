import math
import time
import uuid
from contextlib import closing

from app.db import connect, transaction


def now() -> float:
    return time.time()


def make_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def haversine_km(a_lat: float, a_lng: float, b_lat: float, b_lng: float) -> float:
    lat1, lng1, lat2, lng2 = map(
        math.radians, (a_lat, a_lng, b_lat, b_lng)
    )
    dlat, dlng = lat2 - lat1, lng2 - lng1
    value = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    )
    return 6371 * 2 * math.atan2(math.sqrt(value), math.sqrt(1 - value))


def order_dict(row) -> dict:
    if row is None:
        return {}
    data = dict(row)
    data["total"] = round(data["total"], 2)
    return data


def available_riders(
    lat: float,
    lng: float,
    radius_km: float,
    cutoff: float,
) -> list[dict]:
    with closing(connect()) as connection:
        riders = connection.execute(
            """
            SELECT a.id, l.lat, l.lng, a.capacity,
                   COUNT(CASE WHEN ra.active = 1 THEN 1 END) AS active_count
            FROM actors a
            JOIN locations l ON l.rider_id = a.id
            LEFT JOIN rider_assignments ra ON ra.rider_id = a.id
            WHERE a.role = 'rider' AND l.updated_at >= ?
            GROUP BY a.id
            HAVING active_count < a.capacity
            """,
            (cutoff,),
        ).fetchall()
    candidates = []
    for rider in riders:
        distance = haversine_km(lat, lng, rider["lat"], rider["lng"])
        if distance <= radius_km:
            candidates.append(
                {
                    "id": rider["id"],
                    "distance_km": distance,
                    "capacity": rider["capacity"],
                }
            )
    return sorted(candidates, key=lambda item: item["distance_km"])


def create_offer(order_id: str, rider_id: str, timeout_seconds: float) -> str:
    offer_id = make_id("offer")
    timestamp = now()
    with transaction() as connection:
        existing = connection.execute(
            "SELECT id FROM offers WHERE order_id = ? AND status = 'pending'",
            (order_id,),
        ).fetchone()
        if existing:
            return existing["id"]
        connection.execute(
            """
            INSERT INTO offers (id, order_id, rider_id, status, expires_at, created_at)
            VALUES (?, ?, ?, 'pending', ?, ?)
            """,
            (offer_id, order_id, rider_id, timestamp + timeout_seconds, timestamp),
        )
    return offer_id


def expire_offer(offer_id: str) -> bool:
    with transaction() as connection:
        offer = connection.execute(
            "SELECT * FROM offers WHERE id = ?", (offer_id,)
        ).fetchone()
        if offer is None or offer["status"] != "pending":
            return False
        connection.execute(
            "UPDATE offers SET status = 'expired' WHERE id = ?", (offer_id,)
        )
        connection.execute(
            "INSERT INTO dispatch_queue (order_id, queued_at) VALUES (?, ?) "
            "ON CONFLICT(order_id) DO UPDATE SET queued_at = excluded.queued_at",
            (offer["order_id"], now()),
        )
    return True
