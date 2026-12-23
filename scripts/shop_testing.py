"""Helpers for the shop's tests."""

import asyncio
import io
import json
from collections.abc import Coroutine
from types import TracebackType
from typing import Any, Self

import httpx
from fakeredis import FakeAsyncRedis, FakeServer
from fastapi import FastAPI
from opentelemetry.sdk.metrics.export import (
    HistogramDataPoint,
    InMemoryMetricReader,
    NumberDataPoint,
)
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from nightshift_shop.runtime import Parts
from nightshift_shop.telemetry import Telemetry

type Labels = dict[str, object]


def points(reader: InMemoryMetricReader, name: str) -> list[tuple[Labels, float]]:
    """Return the labels and value of a metric. A histogram's value is its count."""
    data = reader.get_metrics_data()
    found: list[tuple[Labels, float]] = []
    for resource in data.resource_metrics if data else ():
        for scope in resource.scope_metrics:
            for metric in scope.metrics:
                if metric.name != name:
                    continue
                for point in metric.data.data_points:
                    if isinstance(point, HistogramDataPoint):
                        found.append((dict(point.attributes or {}), point.count))
                    elif isinstance(point, NumberDataPoint):
                        found.append((dict(point.attributes or {}), point.value))
    return found


class ShopTest:
    """Everything a service writes, kept in memory, and a Redis of its own."""

    def __init__(self) -> None:
        self.log = io.StringIO()
        self.spans = InMemorySpanExporter()
        self.reader = InMemoryMetricReader()
        self.redis_server = FakeServer()
        self.telemetry = Telemetry(
            "test", "0", span_exporter=self.spans, log_exporter=None, reader=self.reader
        )
        self.parts = Parts(redis=self.redis, telemetry=self.telemetry, stream=self.log)

    def redis(self) -> FakeAsyncRedis:
        return FakeAsyncRedis(server=self.redis_server, decode_responses=True)

    def events(self, name: str) -> list[dict[str, Any]]:
        lines = [json.loads(line) for line in self.log.getvalue().splitlines()]
        return [line for line in lines if line["event"] == name]

    def finished_spans(self) -> tuple[ReadableSpan, ...]:
        if isinstance(self.telemetry.tracer_provider, TracerProvider):
            self.telemetry.tracer_provider.force_flush()
        return self.spans.get_finished_spans()

    def close(self) -> None:
        self.telemetry.shutdown()


class ServiceClient:
    """Run one service in this process, and send it requests without a network."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self.runner = asyncio.Runner()
        self.lifespan = app.router.lifespan_context(app)

    def __enter__(self) -> Self:
        transport = httpx.ASGITransport(self.app, raise_app_exceptions=False)
        self.http = httpx.AsyncClient(transport=transport, base_url="http://service")
        self.run(self.lifespan.__aenter__())
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        try:
            self.run(self.lifespan.__aexit__(None, None, None))
            self.run(self.http.aclose())
        finally:
            self.runner.close()

    def run[T](self, work: Coroutine[Any, Any, T]) -> T:
        return self.runner.run(work)

    def request(self, method: str, path: str, **options: Any) -> httpx.Response:  # noqa: ANN401
        return self.run(self.http.request(method, path, **options))

    def get(self, path: str, **options: Any) -> httpx.Response:  # noqa: ANN401
        return self.request("GET", path, **options)

    def together(self, *requests: tuple[str, str, Any]) -> list[httpx.Response]:
        """Send several requests at the same time, each with a JSON body."""

        async def send() -> list[httpx.Response]:
            return await asyncio.gather(
                *(self.http.request(m, path, json=body) for m, path, body in requests)
            )

        return self.run(send())
