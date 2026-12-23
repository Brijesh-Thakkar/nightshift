# lab/services

- **Purpose:** a small quick-commerce shop: seven services and a payment provider.
- **May depend on:** public libraries. The services reach each other only over HTTP and Redis.
- **Must never contain or import:** anything else from this repository, real customer data, real brands, secrets, or a word that reveals an incident's cause.

Everything is one Python package, `nightshift_shop`. An argument picks the service:

```sh
python -m nightshift_shop gateway
```

| Service | Job | Needs |
|---|---|---|
| `gateway` | The only public entry, under `/api` | catalog, cart, checkout |
| `catalog` | Product search and detail | Postgres, and Redis as a cache |
| `cart` | Cart contents | Redis |
| `checkout` | Places orders and sends their events | cart, inventory, payment, Postgres, Redis for events |
| `inventory` | Reserves, confirms and releases stock | Postgres |
| `payment` | Takes or queues payments | payment-provider, Redis for the queue |
| `notifier` | Handles order events in order | Redis |
| `payment-provider` | Answers payment requests | nothing |

`python -m nightshift_shop migrate` creates the tables and `python -m nightshift_shop seed` adds about 2,000 products. Both read `SHOP_OWNER_DATABASE_URL`. An administrator runs `migrations/roles.sql` first.

`Dockerfile` builds one image for all of them. It runs as a normal user, has no build tools and works on a read-only filesystem. [lab/deploy](../deploy/README.md) runs it on Kubernetes.

## Settings

Each service reads `SHOP_*` environment variables. The settings class in its module lists them with their limits. These two are shared by all services:

- `SHOP_FLAGS_FILE`: a JSON file with feature flags. It is read again when it changes. `payment_fallback` queues payments instead of calling the provider.
- `OTEL_EXPORTER_OTLP_ENDPOINT`: where traces, metrics and logs go, over OTLP/HTTP. Without it, nothing is sent and log lines have no trace ID.

## Things to know

- **Logs:** a message is always a constant, and values go into `fields`. After changing a log call, run `make log-templates` to update `log_templates.json`. That file also says which fields a client can influence.
- **Retries:** only GET, HEAD, PUT and DELETE are repeated, because repeating them changes nothing.
- **Notifier:** a failing event is tried again until it works or is taken away, and later events wait. Run only one notifier.
- **Health:** `/live` says that the process runs. `/ready` also checks what the service can't work without.
