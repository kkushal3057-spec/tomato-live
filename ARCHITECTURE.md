# Architecture

## Modules

- `app/main.py`: HTTP API and SSE
- `app/auth.py`: HS256 JWT verification and role checks
- `app/db.py`: SQLite WAL schema and immediate transactions
- `app/dispatch.py`: async queue worker and offer timeout tasks
- `app/services.py`: geospatial distance and candidate selection
- `app/errors.py`: one consistent error envelope

## Dispatch safety

`POST /api/orders/:id/status` queues READY orders but does not dispatch inline.
The worker selects candidates from an indexed location table and creates a
pending offer. SQLite `BEGIN IMMEDIATE` serializes acceptance. A unique active
offer index prevents two pending offers for one order, while the rider
assignment table and capacity check prevent overbooking. An accepted offer
must be accepted before its 30-second deadline.

If an offer times out, the worker marks it expired and requeues the order.
An accept that arrives after timeout is rejected. If acceptance and timeout
race, the immediate transaction determines one winner; the losing operation
gets a conflict.

## Location writes

Rider pings use an indexed `locations` table with one UPSERT per rider. The
write is O(1) and the query filters by `updated_at >= now - 60s`, so silent
riders are offline. Candidate selection then applies a Haversine radius.
SQLite WAL permits concurrent reader/writer activity. For a multi-process
production deployment, the location table should be replaced by Redis GEO or
PostGIS without changing the API.

## Payments

The webhook verifies the exact raw body with HMAC-SHA256, a five-minute
timestamp window, and constant-time comparison. Event IDs are unique and
persisted for replay protection. The order total is checked against the
payment amount. Only a succeeded payment permits RESTAURANT acceptance.

## State machine

`PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED`.
Cancellation is allowed before delivery. Status endpoints enforce role and
legal transition checks.
