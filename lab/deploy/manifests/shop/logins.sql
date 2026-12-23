-- Gives each role its password, once, when the database is created. The passwords are
-- random for each cluster and come from a Kubernetes Secret.
\getenv owner SHOP_OWNER_PASSWORD
\getenv catalog SHOP_CATALOG_PASSWORD
\getenv checkout SHOP_CHECKOUT_PASSWORD
\getenv inventory SHOP_INVENTORY_PASSWORD
\getenv monitor SHOP_MONITOR_PASSWORD
ALTER ROLE shop_owner PASSWORD :'owner';
ALTER ROLE shop_catalog PASSWORD :'catalog';
ALTER ROLE shop_checkout PASSWORD :'checkout';
ALTER ROLE shop_inventory PASSWORD :'inventory';
-- The Collector reads statistics with this role. It can't read any table.
CREATE ROLE shop_monitor LOGIN NOCREATEDB NOCREATEROLE PASSWORD :'monitor';
GRANT pg_monitor TO shop_monitor;
GRANT CONNECT ON DATABASE shop TO shop_monitor;
