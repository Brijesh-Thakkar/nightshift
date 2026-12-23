CREATE SCHEMA inventory;

-- The price is stored with the stock, so a client can never choose what it pays.
CREATE TABLE inventory.stock (
  product_id text PRIMARY KEY,
  available integer NOT NULL CHECK (available >= 0),
  reserved integer NOT NULL DEFAULT 0 CHECK (reserved >= 0),
  price_minor bigint NOT NULL CHECK (price_minor > 0),
  currency text NOT NULL
);

CREATE TABLE inventory.reservations (
  reservation_id uuid PRIMARY KEY,
  state text NOT NULL CHECK (state IN ('held', 'confirmed', 'released')),
  expires_at timestamptz NOT NULL
);

CREATE INDEX reservations_expiry_idx
  ON inventory.reservations (expires_at) WHERE state = 'held';

CREATE TABLE inventory.reservation_lines (
  reservation_id uuid NOT NULL REFERENCES inventory.reservations ON DELETE CASCADE,
  product_id text NOT NULL REFERENCES inventory.stock,
  quantity integer NOT NULL CHECK (quantity > 0),
  price_minor bigint NOT NULL,
  PRIMARY KEY (reservation_id, product_id)
);

GRANT USAGE ON SCHEMA inventory TO shop_inventory;
GRANT SELECT, UPDATE ON inventory.stock TO shop_inventory;
GRANT SELECT, INSERT, UPDATE ON inventory.reservations TO shop_inventory;
GRANT SELECT, INSERT, DELETE ON inventory.reservation_lines TO shop_inventory;
