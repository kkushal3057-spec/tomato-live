# Tomato Live

Tomato Live is a one-process FastAPI backend for order dispatch and live tracking.
It uses SQLite with WAL for durable state, an async dispatch queue, and SSE for
live tracking.

## Run locally

```powershell
venv\Scripts\python.exe -m pip install -r requirements.txt
venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000/docs` for OpenAPI.

## Environment

- `DATABASE_URL`: currently `sqlite:///./tomato.db`
- `JWT_SECRET`: JWT signing secret
- `WEBHOOK_SECRET`: payment webhook secret
- `ENABLE_EVAL_ACTORS`: set `true` to enable test actor creation
- `DISPATCH_RADIUS_KM`: nearest-rider search radius (default `8`)
- `OFFER_TIMEOUT_SECONDS`: offer timeout (default `30`)

For the evaluation deployment, set `WEBHOOK_SECRET=whsec_aiopen_r2_test`.

## API

All authenticated endpoints use `Authorization: Bearer <token>`.

- `POST /api/orders` — create an order; requires `Idempotency-Key`
- `POST /api/orders/:id/status` — legal status transition
- `POST /api/riders/:id/location` — rider ping
- `POST /api/riders/:id/offers/:offerId/accept` — accept an offer
- `GET /api/riders/:id/offers` — pending offers
- `GET /api/orders/:id` — order details
- `GET /api/orders/:id/track?token=<jwt>` — SSE tracking stream
- `POST /api/payments/webhook` — signed payment event
- `POST /api/support/ask` — grounded order support
- `POST /api/eval/actors` — enabled by `ENABLE_EVAL_ACTORS`

The SSE stream emits `data:` events containing status, rider location,
distance, and ETA. Browser `EventSource` cannot set an Authorization header,
so the documented `?token=` query parameter is supported.

## Test

```powershell
venv\Scripts\python.exe -m pytest -q
```
