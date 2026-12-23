"""Which metrics a bundle holds, and how Prometheus computes each one.

Counters become rates, because a number that only grows says little, and it would look
abnormal to every statistic. Rates are for each second, and times are in the unit that
the name says, or in seconds. Every name must be listed in telemetry_schema.yaml.
"""

from dataclasses import dataclass, field

from nightshift_core.components import ComponentId

WINDOW = "40s"  # Four samples of 10 seconds, so one that is late leaves no gap.
STEP_S = 10
BY = "service_name"
PROVIDER = f'{BY}!="{ComponentId.PAYMENT_PROVIDER}"'
REQUESTS = "http_server_requests_total"
DURATION = "http_server_request_duration_seconds_bucket"


@dataclass(frozen=True)
class Metric:
    """`labels` gives each Prometheus label its name in the bundle."""

    name: str
    query: str
    labels: dict[str, str] = field(default_factory=dict)
    fixed: dict[str, str] = field(default_factory=dict)


def rate(name: str, *labels: str, where: str = "", scale: str = "") -> str:
    by = ", ".join((BY, *labels))
    return f"{scale}sum by ({by}) (rate({name}{{{where}}}[{WINDOW}]))"


def p95(name: str, *labels: str, scale: str = "") -> str:
    by = ", ".join((BY, "le", *labels))
    inner = f"sum by ({by}) (rate({name}[{WINDOW}]))"
    return f"{scale}histogram_quantile(0.95, {inner})"


def gauge(name: str, *labels: str, how: str = "sum") -> str:
    # Whatever Kubernetes measures about the payment company, an outsider can't see.
    return f"{how} by ({', '.join((BY, *labels))}) ({name}{{{PROVIDER}}})"


RESULT = {"result": "result"}
P95 = {"quantile": "0.95"}
CPU = rate("container_cpu_usage_seconds_total", where=PROVIDER)
MEMORY = gauge("container_memory_working_set_bytes", how="max")

METRICS = (
    # Requests, as each service saw them
    Metric("request_rate", rate(REQUESTS)),
    Metric(
        "error_rate",
        f"100 * ({rate('http_server_errors_total')} or 0 * {rate(REQUESTS)})"
        f" / {rate(REQUESTS)}",
    ),
    Metric("latency_p95_ms", p95(DURATION, scale="1000 * ")),
    Metric(
        "http.server.requests",
        rate(REQUESTS, "http_route", "http_response_status_code"),
        {
            "http_route": "http.route",
            "http_response_status_code": "http.response.status_code",
        },
    ),
    Metric(
        "http.server.request.duration",
        p95(DURATION, "http_route"),
        {"http_route": "http.route"},
        P95,
    ),
    Metric(
        "http.client.requests",
        rate("http_client_request_duration_seconds_count", "server", "result"),
        {"server": "server", **RESULT},
    ),
    Metric(
        "http.client.request.duration",
        p95("http_client_request_duration_seconds_bucket", "server"),
        {"server": "server"},
        P95,
    ),
    # The shop's own numbers
    Metric("orders", rate("orders_total", "result"), RESULT),
    Metric("payments", rate("payments_total", "result"), RESULT),
    Metric("messaging.events", rate("messaging_events_total", "result"), RESULT),
    Metric(
        "messaging.consumer.lag",
        gauge("messaging_consumer_lag", "stream", how="max"),
        {"stream": "stream"},
    ),
    Metric(
        "messaging.delivery.duration",
        p95("messaging_delivery_duration_seconds_bucket"),
        fixed=P95,
    ),
    Metric(
        "cache.requests",
        rate("cache_requests_total", "cache", "result"),
        {"cache": "cache", **RESULT},
    ),
    Metric(
        "db.client.connection.count",
        gauge("db_client_connection_count", "state"),
        {"state": "state"},
    ),
    Metric("db.client.connection.max", gauge("db_client_connection_max")),
    Metric(
        "db.client.connection.pending_requests",
        gauge("db_client_connection_pending_requests"),
    ),
    Metric(
        "db.client.connection.wait_time",
        rate("db_client_connection_wait_time_total_milliseconds"),
    ),
    # Containers
    Metric(
        "cpu_percent",
        f"100 * {CPU} / {gauge('k8s_container_cpu_limit')}",
    ),
    Metric(
        "cpu_throttled_percent",
        f"100 * {rate('container_cpu_cfs_throttled_periods_total', where=PROVIDER)}"
        f" / {rate('container_cpu_cfs_periods_total', where=PROVIDER)}",
    ),
    Metric("memory_bytes", MEMORY),
    Metric(
        "memory_percent",
        f"100 * {MEMORY} / {gauge('k8s_container_memory_limit_bytes', how='max')}",
    ),
    Metric("process.memory.usage", gauge("process_memory_usage_bytes", how="max")),
    Metric("k8s.container.restarts", gauge("k8s_container_restarts")),
    Metric("k8s.deployment.available", gauge("k8s_deployment_available")),
    Metric("k8s.deployment.desired", gauge("k8s_deployment_desired")),
    # The two stores
    Metric("postgresql.backends", gauge("postgresql_backends")),
    Metric("postgresql.commits", rate("postgresql_commits_total")),
    Metric("postgresql.rollbacks", rate("postgresql_rollbacks_total")),
    Metric("postgresql.blocks_read", rate("postgresql_blocks_read_total")),
    Metric("postgresql.index.scans", rate("postgresql_index_scans_total")),
    Metric("redis.memory.used", gauge("redis_memory_used_bytes")),
    Metric("redis.clients.connected", gauge("redis_clients_connected")),
    Metric("redis.commands", rate("redis_commands_processed_total")),
    Metric("redis.keys.evicted", rate("redis_keys_evicted_total")),
    Metric("redis.keyspace.hits", rate("redis_keyspace_hits_total")),
    Metric("redis.keyspace.misses", rate("redis_keyspace_misses_total")),
)
