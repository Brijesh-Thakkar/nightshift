CREATE SCHEMA catalog;

CREATE TABLE catalog.products (
  product_id text PRIMARY KEY,
  name text NOT NULL,
  category text NOT NULL,
  description text NOT NULL,
  price_minor bigint NOT NULL CHECK (price_minor > 0),
  currency text NOT NULL,
  search tsvector NOT NULL
    GENERATED ALWAYS AS (to_tsvector('simple', name || ' ' || category)) STORED
);

CREATE INDEX products_search_idx ON catalog.products USING gin (search);

GRANT USAGE ON SCHEMA catalog TO shop_catalog;
GRANT SELECT ON catalog.products TO shop_catalog;
