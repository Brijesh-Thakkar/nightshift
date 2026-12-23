"""One made-up incident that every tool has something to say about.

Inventory's pool shrinks at 10:04:50, and its calls get slow and fail from 10:05:00.
The numbers are invented to test the code. They are never results.
"""

from bundle_builder import (
    ALERT_SECOND,
    END_SECOND,
    FAULT_SECOND,
    BundleBuilder,
    Row,
    at,
    series,
    steady,
    step,
)

SERVICES = ("gateway", "catalog", "cart", "checkout", "inventory", "payment")
WINDOW = {"start": "2026-12-21T10:05:00Z", "end": "2026-12-21T10:12:00Z"}
BEFORE = {"start": "2026-12-21T10:00:00Z", "end": "2026-12-21T10:04:30Z"}
WHOLE = {"start": "2026-12-21T10:00:00Z", "end": "2026-12-21T10:12:00Z"}


def trace_id(second: int) -> str:
    return f"{second:032x}"


def span(number: int) -> str:
    return f"{number:016x}"


def order(second: int) -> list[Row]:
    """Gateway calls checkout, which calls inventory, which asks Postgres."""
    bad = second >= FAULT_SECOND
    slow, status = (900.0, "error") if bad else (10.0, "ok")
    trace = trace_id(second)
    return [
        (trace, span(1), None, "gateway", "POST /api/orders", at(second),
         slow + 40, status),
        (trace, span(2), span(1), "checkout", "POST /orders", at(second + 0.005),
         slow + 20, status),
        (trace, span(3), span(2), "inventory", "PUT /reservations/{reservation_id}",
         at(second + 0.01), slow, status),
        (trace, span(4), span(3), "inventory", "UPDATE", at(second + 0.011),
         slow - 5, "ok"),
        (trace, span(5), span(2), "checkout", "XADD", at(second + 0.006), 1.0, "ok"),
    ]  # fmt: skip


def incident() -> BundleBuilder:
    logs: list[Row] = []
    for second in range(0, END_SECOND, 5):
        for service in ("gateway", "inventory", "checkout"):
            fields = {
                "route": "/api/orders" if service == "gateway" else "/orders",
                "status": "201",
                "user_agent": "curl/8.1",
            }
            logs.append(
                (at(second), service, "INFO", "request_handled", fields,
                 trace_id(second))
            )  # fmt: skip
        if second >= FAULT_SECOND:
            error = {"error_type": "PoolTimeout"}
            logs.append(
                (at(second + 1), "inventory", "ERROR", "database_failed", error, None)
            )
    logs.append(
        (at(400), "inventory", "ERROR", "brand_new", {"error_type": "KeyError"}, None)
    )
    pool = "db.client.connection.count"
    metrics = [
        *series("inventory", "latency_p95_ms", step(steady(20), steady(900))),
        *series("checkout", "latency_p95_ms", step(steady(60, 3), steady(950))),
        *series("gateway", "latency_p95_ms", step(steady(100, 10), steady(990))),
        *series("catalog", "latency_p95_ms", steady(30)),
        *series("gateway", "error_rate", step(steady(1, 0.5), steady(30))),
        *series("cart", "cpu_percent", lambda s: 5.0 + s % 2 if s < 200 else None),
        *series("payment", "cpu_percent", steady(12)),
    ]
    for state, before, after in (("used", 2, 4), ("idle", 8, 0)):
        metrics += [
            (time, service, metric, {"state": state}, value)
            for time, service, metric, _, value in series(
                "inventory", pool, step(steady(before, 0.5), steady(after, 0))
            )
        ]
    return BundleBuilder(
        services=SERVICES,
        metrics=metrics,
        logs=logs,
        traces=[row for second in range(0, END_SECOND, 10) for row in order(second)],
        changes=[
            (at(100), "deploy", "catalog", "ci", "version: 1.4.0 -> 1.4.1", "chg_a1"),
            (
                at(290),
                "config",
                "inventory",
                "operator",
                "pool_size: 10 -> 4",
                "chg_b2",
            ),
            (
                at(ALERT_SECOND + 60),
                "flag",
                "payment_fallback",
                "operator",
                "Because: the phone rang",
                "chg_c3",
            ),
        ],  # fmt: skip
        k8s=[
            (at(5), "gateway", "gateway-1", "state", "Running", 1),
            (at(5), "inventory", "inventory-1", "state", "Running", 1),
            (at(350), "inventory", "inventory-1", "event", "Unhealthy", 3),
            (at(650), "checkout", "checkout-1", "event", "Pulled", 1),
        ],
        recovery=[(at(END_SECOND + 60), "gateway", "error_rate", {}, 777123.0)],
    )
