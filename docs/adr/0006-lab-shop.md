# 0006: The lab's shop

**Status:** accepted, 23 December 2026

## Context

The agent needs a real system to investigate. PRD sections 5.1 to 5.3 describe a small quick-commerce shop: seven services and a payment provider, with traces, metrics and logs. This record covers LAB-01 and the shop side of LAB-04, LAB-06 and LAB-13.

The shop runs as normal local processes for now. There is no container, cluster, load or fault yet.

## Decision

- **One package, eight processes:** `nightshift_shop` holds all services, and an argument picks one. That gives one small image later. The services never import each other. They talk over HTTP or Redis only, and a test checks it.
- **Alone in the repository:** the shop imports nothing else from here, and nothing in the product imports it. Local tools and tests may.
- **Neutral words:** a test reads every file in `lab/services` and refuses words such as "fault" and the fault IDs. Otherwise the agent could read the answer in a log line (LAB-13). One library call, `propagate.inject`, is allowed by its exact name.

### Orders

- **An idempotency key belongs to one order for good.** The key is stored before anything else happens. A retry with the same key continues the same order ID, and every step after that uses the order ID. A second order or a second charge can't appear.
- **Two requests at once:** the second gets `409 order_in_progress`. If the first one died, its lease ends after 60 seconds and a retry takes over.
- **Stock is reserved, then confirmed or released.** Inventory changes it with one conditional statement in Postgres, so it can't fall below zero. If a later step fails, checkout releases the stock. If checkout dies before it confirms, inventory frees the stock after 15 minutes.
- **Outbox:** the order and its event are stored in one transaction. A loop then sends the events to the stream in order, so an order placed while Redis is down still notifies the customer.
- **Retries:** at most three attempts, with a random and growing wait, and only for GET, HEAD, PUT and DELETE. RFC 9110 calls these idempotent. A POST is sent once.

### The notifier waits

The notifier handles one event at a time. An event that fails is tried again with a growing wait, up to 30 seconds, and the ones behind it wait. It is never skipped, and it comes back first after a restart. Taking it away (`XACK`) frees the queue. A later scenario depends on this.

### Telemetry

- **Off without an endpoint.** With one, traces, metrics and logs go out over OTLP/HTTP.
- **One trace per order,** from the gateway to the payment provider. The notifier has its own trace with a link to the message, because an event can wait for a long time.
- **Our own metrics.** The libraries' metrics are switched off. Ours use route templates, so no ID or search text becomes a label.
- **Constant log messages.** Values go into separate fields. `log_templates.json` is generated from the source and says which fields a client can influence. The sanitizer will rely on it. A test fails when it is stale.
- **Library logs lose their text.** It isn't constant and can hold a database address. Only the logger's name and the error's type are kept.
- **Polling loops make no traces.** They would bury the useful ones.
- **Pinned pre-releases:** the instrumentation packages have no stable release. We pin 0.67b1 with SDK 1.46.1.

## Redis is not real here

No Redis server package exists for Python 3.15, so **every test and `make shop` use fakeredis. Nothing in this step ran against a real Redis.** Consumer groups, blocking reads, timeouts and reconnects can behave differently. The lab tests them against a real Redis in the next step.

Postgres is real: version 18, started by `scripts/local_postgres.py`.

## Alternatives rejected

- **One package per service:** eight builds and eight images for very little code.
- **Ready-made demo shops:** large, in several languages, and models have seen their faults and write-ups in training.
- **Publishing the event right after the order is stored:** a crash between the two would lose it.
- **A dead-letter queue in the notifier:** good practice in a real shop, but it would remove a behaviour that a later scenario needs.

## Known limits

- **An order can be paid but not placed,** if a step after the payment fails and nobody retries. There is no refund. A retry with the same key finishes the order without a second charge.
- **Confirmed stock can stay taken** if the release fails or checkout dies right after confirming, and nobody retries. A failed release is logged as `stock_release_failed`.
- **Queued payments stay queued.** Nothing takes them later, because no scenario needs it.
- **Run one notifier only.** Two would handle events at the same time.
- **Span attributes still hold raw paths and search text,** because the libraries put them there. They are untrusted, like all telemetry.
- **LAB-01 is partly met:** the telemetry was received and checked by a small test receiver, not by a real backend.
- **LAB-04 is partly met:** a flag change is logged with its old and new value, and each start logs the version and a digest of the settings. There is no change log to query yet.
- **LAB-06 is partly met:** the metrics for the objectives exist, but the objectives and alerts don't.
- **LAB-13 is partly met:** only the shop is checked. Manifests and names in the cluster don't exist yet.
