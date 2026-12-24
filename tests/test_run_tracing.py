"""Traces hold numbers and names, and never what a model or a visitor wrote."""

import io
import json
import logging
from collections.abc import Iterator

import pytest

from nightshift_runs import tracing
from nightshift_runs.logs import JsonFormatter, current_run_id

RUN = "run_" + "0123456789abcdef" * 2
SECRET = "do-not-print-me"  # noqa: S105  (a marker the tests search for)


@pytest.fixture
def log() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger("nightshift_runs")
    logger.addHandler(handler)
    level = logger.level
    logger.setLevel(logging.INFO)
    yield stream
    logger.removeHandler(handler)
    logger.setLevel(level)


def test_two_services_write_to_one_trace(log: io.StringIO) -> None:
    for service in ("nightshift-api", "nightshift-worker"):
        tracer = tracing.make_tracer(service)
        with tracer.start_as_current_span("x", tracing.run_context(RUN)) as span:
            span.set_attribute(tracing.MODEL, "fake-1")
    spans = [json.loads(line)["span"] for line in log.getvalue().splitlines()]
    assert {span["trace_id"] for span in spans} == {RUN.removeprefix("run_")}
    assert {span["parent_span_id"] for span in spans} == {"0123456789abcdef"}
    assert len({span["span_id"] for span in spans}) == 2
    assert [span["service"] for span in spans] == [
        "nightshift-api",
        "nightshift-worker",
    ]
    assert spans[0]["attributes"] == {"gen_ai.request.model": "fake-1"}


def test_only_listed_attributes_are_written(log: io.StringIO) -> None:
    tracer = tracing.make_tracer("test")
    with (
        pytest.raises(RuntimeError),
        tracer.start_as_current_span("x", tracing.run_context(RUN)) as span,
    ):
        span.set_attribute("gen_ai.input.messages", SECRET)
        span.add_event(SECRET, {"text": SECRET})
        raise RuntimeError(SECRET)
    assert log.getvalue()
    assert SECRET not in log.getvalue()


def test_each_line_names_the_run(log: io.StringIO) -> None:
    token = current_run_id.set(RUN)
    try:
        logging.getLogger("nightshift_runs").info("work", extra={"attempt": 2})
    finally:
        current_run_id.reset(token)
    line = json.loads(log.getvalue())
    assert (line["run_id"], line["attempt"]) == (RUN, 2)
