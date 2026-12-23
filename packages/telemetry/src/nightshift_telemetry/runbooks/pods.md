# Checking pods

## Look at states and restarts

Use get_workload_state for the service. Look for pods that restart or wait, and note the time of the first such event. Compare it with the first abnormal metric.

## Compare use with the limit

Use query_metric on processor and memory use. Steady growth over the whole recording differs from a jump at one moment. Check whether a release or a setting changed at the time of the jump.
