from contextlib import closing

from app.db import connect


def get_order_status(order_id: str) -> dict:
    with closing(connect()) as connection:
        order = connection.execute(
            "SELECT id, customer_id, status, payment_status, assigned_rider_id "
            "FROM orders WHERE id = ?",
            (order_id,),
        ).fetchone()
    if order is None:
        raise LookupError("Order not found")
    return dict(order)


def classify_delay_reason(status: str) -> str:
    return {
        "PLACED": "awaiting_payment_or_restaurant_acceptance",
        "ACCEPTED": "restaurant_preparation",
        "READY": "rider_dispatch",
        "PICKED_UP": "rider_en_route",
        "DELIVERED": "not_late",
        "CANCELLED": "cancelled",
    }.get(status, "unknown_status")


def run_support_tool(name: str, arguments: dict) -> dict:
    if name == "get_order_status":
        return get_order_status(arguments["order_id"])
    if name == "classify_delay_reason":
        return {"delay_reason": classify_delay_reason(arguments["status"])}
    raise ValueError(f"Unknown support tool: {name}")
