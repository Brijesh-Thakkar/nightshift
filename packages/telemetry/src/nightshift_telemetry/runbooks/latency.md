# Checking latency

## Find where the time is spent

Use compare_services on the latency metric to see which services slowed down. Then use find_traces with kind slow on the alerting service, and get_trace on one or two results.

On the critical path, compare self_ms with duration_ms. A span with a high self time is slow itself. A span with a low self time is waiting for another one.

## Compare with a normal trace

Open a trace from before the onset as well. Look for more spans than usual, the same call repeated many times, or one call that takes longer. More calls and slower calls have different causes.
