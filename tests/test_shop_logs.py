"""The shop's log lines (LAB-01)."""

import io
import json
import logging

from nightshift_shop.logs import MAX_TEXT, ShopLog, capture_library_logs


def lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def test_a_line_has_fixed_keys_and_separate_fields() -> None:
    stream = io.StringIO()
    log = ShopLog("cart", "1.2.3", stream)
    log.info("stock_released", "Stock released.", order_id="abc", attempt=2)
    [line] = lines(stream)
    assert str(line.pop("time")).endswith("+00:00")
    assert line == {
        "severity": "INFO",
        "service": "cart",
        "version": "1.2.3",
        "trace_id": None,
        "span_id": None,
        "request_id": None,
        "event": "stock_released",
        "message": "Stock released.",
        "fields": {"order_id": "abc", "attempt": 2},
    }


def test_text_from_a_client_stays_on_one_short_line() -> None:
    stream = io.StringIO()
    text = 'a\nb"}\u2028\x1b[31m' + "x" * 1000
    ShopLog("cart", "1", stream).info("e", "M.", search_text=text)
    assert stream.getvalue().count("\n") == 1
    assert stream.getvalue().isascii()
    [line] = lines(stream)
    assert line["fields"] == {"search_text": text[:MAX_TEXT]}


def test_library_text_is_never_copied() -> None:
    stream = io.StringIO()
    capture_library_logs(ShopLog("cart", "1", stream))
    try:
        library = logging.getLogger("some.library")
        library.info("too quiet to matter")
        library.warning("cannot connect to postgresql://user:hunter2@host")
        try:
            raise ValueError("hunter2")
        except ValueError:
            library.exception("hunter2 %s", "hunter2")
    finally:
        logging.basicConfig(force=True)
    first, second = lines(stream)
    assert "hunter2" not in stream.getvalue()
    assert (first["event"], first["severity"]) == ("library_warning", "WARNING")
    assert first["fields"] == {"logger": "some.library", "error_type": None}
    assert (second["event"], second["severity"]) == ("library_error", "ERROR")
    assert second["fields"] == {"logger": "some.library", "error_type": "ValueError"}
