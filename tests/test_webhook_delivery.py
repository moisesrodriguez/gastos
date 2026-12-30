"""The real worker loop, sending to real HTTP servers."""

import asyncio
import hashlib
import hmac
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from helpers import INVOICED, finish, submit
from prometheus_client import CollectorRegistry
from pydantic import SecretStr
from sqlalchemy import text

from expense_intake.config import RETRY_DELAYS_SECONDS
from expense_intake.webhooks.queue import WebhookQueue
from expense_intake.webhooks.security import SecretCipher
from expense_intake.webhooks.sender import DeliveryResult, WebhookSender
from expense_intake.worker import WebhookWorker

SEND_TIMEOUT_SECONDS = 1.0
TEST_DEADLINE_SECONDS = 15


@pytest.fixture
def run_worker(worker_db, settings_values):
    """Run the worker until the condition is met, then stop it cleanly."""

    def run(until, retry_delays=RETRY_DELAYS_SECONDS) -> CollectorRegistry:
        registry = CollectorRegistry()

        async def main():
            sender = WebhookSender(allow_insecure=True, timeout=SEND_TIMEOUT_SECONDS)
            cipher = SecretCipher(SecretStr(settings_values["webhook_encryption_key"]))
            worker = WebhookWorker(WebhookQueue(worker_db, retry_delays), sender, cipher, registry)
            stop = asyncio.Event()
            running = asyncio.create_task(worker.run(stop))
            try:
                async with asyncio.timeout(TEST_DEADLINE_SECONDS):
                    while not await asyncio.to_thread(until):
                        await asyncio.sleep(0.02)
            finally:
                stop.set()
                await running
                await sender.close()

        asyncio.run(main())
        return registry

    return run


def configure(company, receiver) -> str:
    response = company.client.put("/v1/webhook", json={"url": receiver.url})
    assert response.status_code == 201, response.text
    return response.json()["secret"]


def announce(company, invoicing, count=1) -> None:
    for number in range(count):
        finish(invoicing, submit(company, external_id=f"GTO-{number}"), INVOICED)


def events(company) -> list[dict]:
    return company.client.get("/v1/webhook-events", params={"limit": 200}).json()["data"]


def statuses(company) -> list[str]:
    return [event["status"] for event in events(company)]


def execute(database, statement):
    with database.transaction() as session:
        session.execute(text(statement))


def test_delivers_a_signed_notice(acme, invoicing, make_receiver, run_worker):
    receiver = make_receiver()
    secret = configure(acme, receiver)
    announce(acme, invoicing)
    run_worker(until=lambda: statuses(acme) == ["delivered"])

    [(headers, body)] = receiver.requests
    timestamp, signature = (part.split("=")[1] for part in headers["Zumma-Signature"].split(","))
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    assert signature == expected.hexdigest()
    assert json.loads(body) == events(acme)[0]["payload"]


@pytest.mark.parametrize(
    ("behavior", "error"),
    [
        ({"status": 500}, "unexpected_status"),
        ({"status": 302}, "unexpected_status"),
        ({"delay": SEND_TIMEOUT_SECONDS * 1.5}, "timeout"),
    ],
)
def test_failure_is_scheduled_again(acme, invoicing, make_receiver, run_worker, behavior, error):
    receiver = make_receiver()
    configure(acme, receiver)
    announce(acme, invoicing)
    for name, value in behavior.items():
        setattr(receiver, name, value)
    run_worker(until=lambda: events(acme)[0]["last_error"] is not None)

    [event] = events(acme)
    assert (event["status"], event["attempts"], event["last_error"]) == ("pending", 1, error)
    assert len(receiver.requests) == 1


def test_server_that_is_down_is_a_failure(acme, invoicing, make_receiver, run_worker):
    receiver = make_receiver()
    receiver.url = "http://127.0.0.1:1/hook"
    configure(acme, receiver)
    announce(acme, invoicing)
    run_worker(until=lambda: events(acme)[0]["last_error"] == "connection_failed")


def test_gives_up_after_the_last_attempt_and_can_be_resent(
    acme, invoicing, make_receiver, run_worker
):
    receiver = make_receiver()
    receiver.status = 500
    configure(acme, receiver)
    announce(acme, invoicing)
    metrics = run_worker(until=lambda: statuses(acme) == ["failed"], retry_delays=[0] * 8)
    assert len(receiver.requests) == 9
    attempts = {
        status: metrics.get_sample_value(
            "intake_webhook_attempts_total", {"company_id": str(acme.id), "status": status}
        )
        for status in ("pending", "failed")
    }
    assert attempts == {"pending": 8, "failed": 1}

    receiver.status = 200
    event_id = events(acme)[0]["id"]
    resent = acme.client.post(f"/v1/webhook-events/{event_id}/resend")
    assert (resent.status_code, resent.json()["attempts"]) == (202, 0)
    run_worker(until=lambda: statuses(acme) == ["delivered"])


def test_retry_schedule_lasts_almost_three_days():
    assert len(RETRY_DELAYS_SECONDS) == 8
    assert 2.8 < sum(RETRY_DELAYS_SECONDS) / 86_400 < 3


@pytest.mark.parametrize(("failures", "delivered"), [(10, 3), (9, 1)])
def test_pending_notices_are_brought_forward_when_the_server_recovers(
    acme, invoicing, make_receiver, run_worker, owner_db, failures, delivered
):
    receiver = make_receiver()
    configure(acme, receiver)
    announce(acme, invoicing, count=3)
    execute(
        owner_db,
        """UPDATE webhook_events SET next_attempt_at = now() + interval '1 day'
           WHERE payload ->> 'external_id' <> 'GTO-0'""",
    )
    execute(owner_db, f"UPDATE webhook_endpoints SET consecutive_failures = {failures}")
    run_worker(until=lambda: statuses(acme).count("delivered") == delivered)
    assert statuses(acme).count("delivered") == delivered


def test_slow_company_does_not_delay_the_others(acme, globex, invoicing, make_receiver, run_worker):
    slow, fast = make_receiver(), make_receiver()
    slow.delay = SEND_TIMEOUT_SECONDS * 0.6
    configure(acme, slow)
    configure(globex, fast)
    announce(acme, invoicing, count=12)
    announce(globex, invoicing, count=12)
    run_worker(until=lambda: statuses(globex) == ["delivered"] * 12)
    # The slow company was still busy when the other one had finished.
    assert len(slow.requests) < 12
    assert slow.max_active == 5


def test_without_webhook_the_event_is_skipped_and_can_be_sent_later(
    acme, invoicing, make_receiver, run_worker
):
    announce(acme, invoicing)
    run_worker(until=lambda: statuses(acme) == ["skipped"])
    configure(acme, make_receiver())
    acme.client.post(f"/v1/webhook-events/{events(acme)[0]['id']}/resend")
    run_worker(until=lambda: statuses(acme) == ["delivered"])


def test_stopping_waits_for_the_notice_in_progress(acme, invoicing, make_receiver, run_worker):
    receiver = make_receiver()
    receiver.delay = SEND_TIMEOUT_SECONDS * 0.4
    configure(acme, receiver)
    announce(acme, invoicing)
    run_worker(until=lambda: receiver.active == 1)
    assert statuses(acme) == ["delivered"]


class TestLease:
    @pytest.fixture
    def queue(self, worker_db) -> WebhookQueue:
        return WebhookQueue(worker_db, RETRY_DELAYS_SECONDS)

    def test_event_is_recovered_if_the_worker_dies(
        self, acme, invoicing, make_receiver, queue, owner_db
    ):
        configure(acme, make_receiver())
        announce(acme, invoicing)
        [lost] = queue.claim(10)
        assert queue.claim(10) == []

        execute(owner_db, "UPDATE webhook_events SET locked_until = now() - interval '1 second'")
        [recovered] = queue.claim(10)
        assert (recovered.event_id, recovered.attempt) == (lost.event_id, 2)
        # The first worker comes back late: its result no longer counts.
        assert queue.record(lost, DeliveryResult(status_code=200)) is None
        assert queue.record(recovered, DeliveryResult(status_code=200)) == "delivered"

    def test_simultaneous_workers_never_claim_the_same_event(
        self, acme, globex, invoicing, make_receiver, queue
    ):
        for company in (acme, globex):
            configure(company, make_receiver())
            announce(company, invoicing, count=5)
        barrier = threading.Barrier(4)

        def claim(_):
            barrier.wait()
            return queue.claim(4)

        with ThreadPoolExecutor(max_workers=4) as pool:
            claimed = [item.event_id for batch in pool.map(claim, range(4)) for item in batch]
        assert len(claimed) == len(set(claimed))
        claimed += [item.event_id for item in queue.claim(10)]
        assert len(set(claimed)) == 10
