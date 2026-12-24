import asyncio
from contextlib import closing, suppress

from app.config import settings
from app.db import connect, transaction
from app.services import available_riders, create_offer, expire_offer, now


class DispatchWorker:
    def __init__(self):
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.task: asyncio.Task | None = None
        self._stopping = False

    async def start(self) -> None:
        self._stopping = False
        self.queue = asyncio.Queue()
        with closing(connect()) as connection:
            pending = connection.execute(
                "SELECT order_id FROM dispatch_queue ORDER BY queued_at"
            ).fetchall()
        for row in pending:
            await self.queue.put(row["order_id"])
        self.task = asyncio.create_task(self.run())

    async def stop(self) -> None:
        self._stopping = True
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task

    async def enqueue(self, order_id: str) -> None:
        with transaction() as connection:
            connection.execute(
                "INSERT INTO dispatch_queue (order_id, queued_at) VALUES (?, ?) "
                "ON CONFLICT(order_id) DO UPDATE SET queued_at=excluded.queued_at",
                (order_id, now()),
            )
        await self.queue.put(order_id)

    async def run(self) -> None:
        while not self._stopping:
            order_id = await self.queue.get()
            try:
                await self._dispatch(order_id)
            finally:
                self.queue.task_done()

    async def _dispatch(self, order_id: str) -> None:
        with closing(connect()) as connection:
            order = connection.execute(
                "SELECT * FROM orders WHERE id = ?", (order_id,)
            ).fetchone()
        if order is None or order["status"] != "READY":
            with transaction() as connection:
                connection.execute(
                    "DELETE FROM dispatch_queue WHERE order_id=?", (order_id,)
                )
            return
        cutoff = now() - 60
        candidates = available_riders(
            order["delivery_lat"],
            order["delivery_lng"],
            settings.dispatch_radius_km,
            cutoff,
        )
        for rider in candidates:
            offer_id = create_offer(
                order_id,
                rider["id"],
                settings.offer_timeout_seconds,
            )
            if offer_id:
                asyncio.create_task(self._timeout(offer_id))
                with transaction() as connection:
                    connection.execute(
                        "DELETE FROM dispatch_queue WHERE order_id=?", (order_id,)
                    )
                return
        await asyncio.sleep(5)
        await self.enqueue(order_id)

    async def _timeout(self, offer_id: str) -> None:
        await asyncio.sleep(settings.offer_timeout_seconds)
        with closing(connect()) as connection:
            offer = connection.execute(
                "SELECT * FROM offers WHERE id = ?", (offer_id,)
            ).fetchone()
        if offer and offer["status"] == "pending" and now() >= offer["expires_at"]:
            if expire_offer(offer_id):
                await self.enqueue(offer["order_id"])


dispatch_worker = DispatchWorker()
