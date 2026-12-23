CREATE SCHEMA checkout;

CREATE TABLE checkout.orders (
  order_id uuid PRIMARY KEY,
  -- One key can only ever belong to one order.
  idempotency_key text NOT NULL UNIQUE,
  request_digest text NOT NULL,
  cart_id uuid NOT NULL,
  delivery_note text,
  status text NOT NULL CHECK (status IN ('pending', 'failed', 'rejected', 'placed')),
  reason text,
  payment text,
  lines jsonb,
  total_minor bigint,
  currency text,
  -- Another request may take over a pending order after this time.
  lease_until timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- Events are stored with the order and sent afterwards, so none is lost.
CREATE TABLE checkout.outbox (
  event_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  payload jsonb NOT NULL,
  trace_headers jsonb NOT NULL
);

GRANT USAGE ON SCHEMA checkout TO shop_checkout;
GRANT SELECT, INSERT, UPDATE ON checkout.orders TO shop_checkout;
GRANT SELECT, INSERT, UPDATE, DELETE ON checkout.outbox TO shop_checkout;
