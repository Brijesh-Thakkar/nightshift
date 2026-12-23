-- Database roles for the shop. Run this as an administrator, connected to the shop's
-- database. It is safe to run again. It holds no passwords.

DO $$
DECLARE
  role_name text;
BEGIN
  FOREACH role_name IN ARRAY ARRAY[
    'shop_owner', 'shop_catalog', 'shop_inventory', 'shop_checkout'
  ]
  LOOP
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = role_name) THEN
      EXECUTE format(
        'CREATE ROLE %I LOGIN NOCREATEDB NOCREATEROLE NOINHERIT', role_name
      );
    END IF;
  END LOOP;

  EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format(
    'GRANT CONNECT ON DATABASE %I TO shop_catalog, shop_inventory, shop_checkout',
    current_database()
  );
  EXECUTE format('ALTER DATABASE %I OWNER TO shop_owner', current_database());
END
$$;
