"""Process that delivers webhook events."""

import asyncio
import logging
import signal

from prometheus_client import CollectorRegistry, Counter
from sqlalchemy.exc import SQLAlchemyError

from expense_intake.config import WorkerSettings
from expense_intake.db import Database
from expense_intake.metrics import DatabaseCollector, serve_metrics
from expense_intake.webhooks.metrics import measure_webhooks
from expense_intake.webhooks.models import EventStatus
from expense_intake.webhooks.queue import Claim, WebhookQueue
from expense_intake.webhooks.security import SecretCipher
from expense_intake.webhooks.sender import WebhookSender

logger = logging.getLogger(__name__)

MAX_CONCURRENT_DELIVERIES = 50
POLL_SECONDS = 1.0
LEASE_LOST = "lease_lost"


class WebhookWorker:
    def __init__(
        self,
        queue: WebhookQueue,
        sender: WebhookSender,
        cipher: SecretCipher,
        registry: CollectorRegistry,
    ) -> None:
        self._queue = queue
        self._sender = sender
        self._cipher = cipher
        self._deliveries: set[asyncio.Task[None]] = set()
        self._attempts = Counter(
            "intake_webhook_attempts",
            "Delivery attempts, by the status they left the event in",
            ["company_id", "status"],
            registry=registry,
        )

    async def run(self, stop: asyncio.Event) -> None:
        """Deliver until asked to stop, then wait for what is already being sent."""
        while not stop.is_set():
            if not await self._start_due_deliveries():
                await self._wait_for_work(stop)
        if self._deliveries:
            await asyncio.wait(self._deliveries)

    async def _start_due_deliveries(self) -> int:
        free_slots = MAX_CONCURRENT_DELIVERIES - len(self._deliveries)
        if free_slots == 0:
            return 0
        try:
            claims = await asyncio.to_thread(self._queue.claim, free_slots)
        except SQLAlchemyError as error:
            logger.error("could not read pending events: %s", type(error).__name__)
            return 0
        for claim in claims:
            delivery = asyncio.create_task(self._deliver(claim))
            self._deliveries.add(delivery)
            delivery.add_done_callback(self._deliveries.discard)
        return len(claims)

    async def _wait_for_work(self, stop: asyncio.Event) -> None:
        """Wake up when a delivery ends and frees a slot, or to poll again."""
        stopping = asyncio.create_task(stop.wait())
        await asyncio.wait(
            {stopping, *self._deliveries},
            timeout=POLL_SECONDS,
            return_when=asyncio.FIRST_COMPLETED,
        )
        stopping.cancel()

    async def _deliver(self, claim: Claim) -> None:
        try:
            secret = self._cipher.decrypt(claim.secret_encrypted)
            result = await self._sender.send(claim.url, secret, claim.payload)
            status = await asyncio.to_thread(self._queue.record, claim, result)
        except Exception:
            # The lease expires and the event is tried again.
            logger.exception("could not finish event %s", claim.event_id)
            return
        outcome = status or LEASE_LOST
        self._attempts.labels(str(claim.company_id), outcome).inc()
        logger.log(
            logging.ERROR if status == EventStatus.FAILED else logging.INFO,
            "event=%s company=%s attempt=%s status=%s http=%s error=%s",
            claim.event_id,
            claim.company_id,
            claim.attempt,
            outcome,
            result.status_code,
            result.error,
        )


async def _run(settings: WorkerSettings) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signal_number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signal_number, stop.set)

    database = Database(settings.url)
    sender = WebhookSender(allow_insecure=settings.allow_insecure_webhook_urls)
    registry = CollectorRegistry()
    registry.register(DatabaseCollector(database, measure_webhooks))
    worker = WebhookWorker(
        WebhookQueue(database, settings.webhook_retry_delays_seconds),
        sender,
        SecretCipher(settings.webhook_encryption_key),
        registry,
    )
    logger.info("worker started")
    try:
        with serve_metrics(registry, settings.metrics_port):
            await worker.run(stop)
    finally:
        await sender.close()
        database.dispose()
    logger.info("worker stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # httpx logs full URLs, which may carry a client's credentials.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    asyncio.run(_run(WorkerSettings()))


if __name__ == "__main__":
    main()
