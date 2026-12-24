import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from app.config import settings


def _database_path() -> Path:
    url = settings.database_url
    if not url.startswith("sqlite:///"):
        raise RuntimeError("Only sqlite:/// DATABASE_URL is supported")
    path = url.removeprefix("sqlite:///")
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    return Path(path)


DATABASE_PATH = _database_path()


def connect() -> sqlite3.Connection:
    connection = sqlite3.connect(
        str(DATABASE_PATH), timeout=30, isolation_level=None
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA busy_timeout=30000")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


@contextmanager
def transaction():
    connection = connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def init_db() -> None:
    with closing(connect()) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS actors (
                id TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                capacity INTEGER NOT NULL DEFAULT 0,
                token TEXT NOT NULL UNIQUE,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS orders (
                id TEXT PRIMARY KEY,
                customer_id TEXT NOT NULL,
                restaurant_id TEXT NOT NULL,
                status TEXT NOT NULL,
                payment_status TEXT NOT NULL DEFAULT 'pending',
                total REAL NOT NULL,
                items TEXT NOT NULL,
                delivery_lat REAL NOT NULL,
                delivery_lng REAL NOT NULL,
                assigned_rider_id TEXT,
                idempotency_key TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                UNIQUE(customer_id, idempotency_key)
            );
            CREATE TABLE IF NOT EXISTS order_status_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_id TEXT NOT NULL,
                status TEXT NOT NULL,
                actor_id TEXT,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS locations (
                rider_id TEXT PRIMARY KEY,
                lat REAL NOT NULL,
                lng REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_locations_updated
                ON locations(updated_at);
            CREATE TABLE IF NOT EXISTS offers (
                id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                rider_id TEXT NOT NULL,
                status TEXT NOT NULL,
                expires_at REAL NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_offers_active_order
                ON offers(order_id) WHERE status = 'pending';
            CREATE TABLE IF NOT EXISTS rider_assignments (
                order_id TEXT PRIMARY KEY,
                rider_id TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_rider_active_order
                ON rider_assignments(rider_id, order_id) WHERE active = 1;
            CREATE TABLE IF NOT EXISTS webhook_events (
                event_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                processed_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS dispatch_queue (
                order_id TEXT PRIMARY KEY,
                queued_at REAL NOT NULL
            );
            """
        )
