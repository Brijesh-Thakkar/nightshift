# Checking the cache and the queue

## Check the cache

Compare hits and misses with query_metric on the cache requests. If misses rise, more requests reach the database. Then check whether the database slowed down after that, and not before.

## Check the queue

Use query_metric on the consumer lag. A lag that grows means that events arrive faster than they are handled, or that handling stopped. Check the logs of the notifier for an event that is tried again and again.
