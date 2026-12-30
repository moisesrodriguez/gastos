"""Prometheus metrics shared by every process.

They are served on their own port, which is never published: they reveal company
identifiers and volumes. Labels must never carry fiscal data.
"""

import logging
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager

from prometheus_client import CollectorRegistry, Counter, Histogram, start_http_server
from prometheus_client.metrics_core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from expense_intake.db import Database

logger = logging.getLogger(__name__)

UNMATCHED_ROUTE = "unmatched"
OTHER_METHOD = "OTHER"
KNOWN_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
SERVER_ERROR = 500


@contextmanager
def serve_metrics(registry: CollectorRegistry, port: int) -> Iterator[None]:
    server, thread = start_http_server(port, registry=registry)
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class DatabaseCollector(Collector):
    """Measure the database when Prometheus asks, so values are never stale."""

    def __init__(self, database: Database, measure: Callable[[Session], Iterable[Metric]]) -> None:
        self._database = database
        self._measure = measure

    def collect(self) -> Iterator[Metric]:
        try:
            with self._database.transaction() as session:
                metrics = list(self._measure(session))
        except SQLAlchemyError as error:
            logger.error("could not measure the database: %s", type(error).__name__)
            metrics = []
        yield GaugeMetricFamily(
            "intake_database_up", "1 if the process can query the database", value=bool(metrics)
        )
        yield from metrics


class HttpMetricsMiddleware:
    """Count and time requests by route template, so identifiers never become labels."""

    def __init__(self, app: ASGIApp, registry: CollectorRegistry) -> None:
        self._app = app
        self._requests = Counter(
            "intake_http_requests",
            "Requests answered",
            ["method", "route", "status"],
            registry=registry,
        )
        self._duration = Histogram(
            "intake_http_request_duration_seconds",
            "Time to answer a request",
            ["method", "route"],
            registry=registry,
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        status = SERVER_ERROR  # Kept if the application fails before answering.

        async def send_and_remember_status(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        started_at = time.perf_counter()
        try:
            await self._app(scope, receive, send_and_remember_status)
        finally:
            method = scope["method"] if scope["method"] in KNOWN_METHODS else OTHER_METHOD
            route = getattr(scope.get("route"), "path", UNMATCHED_ROUTE)
            self._requests.labels(method, route, status).inc()
            self._duration.labels(method, route).observe(time.perf_counter() - started_at)
