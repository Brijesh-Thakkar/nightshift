-- Database roles for NightShift (SEC-18). Run this as an administrator, connected to
-- the application database. It is safe to run again.
-- This file holds no passwords. Set them outside the repository.

DO $$
DECLARE
  role_name text;
BEGIN
  FOREACH role_name IN ARRAY ARRAY[
    'nightshift_migrator', 'nightshift_api', 'nightshift_worker', 'nightshift_eval'
  ]
  LOOP
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = role_name) THEN
      EXECUTE format(
        'CREATE ROLE %I LOGIN NOCREATEDB NOCREATEROLE NOINHERIT', role_name
      );
    END IF;
  END LOOP;

  -- Only a member may give a database to another role. A superuser always counts as
  -- one, but Neon's owner isn't a superuser.
  IF NOT pg_has_role(current_user, 'nightshift_migrator', 'SET') THEN
    GRANT nightshift_migrator TO CURRENT_USER;
  END IF;

  -- PUBLIC may connect and create temporary tables by default. Only these roles may
  -- connect, and only the migrator may create anything.
  EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
  EXECUTE format(
    'GRANT CONNECT ON DATABASE %I TO nightshift_api, nightshift_worker, nightshift_eval',
    current_database()
  );
  EXECUTE format(
    'ALTER DATABASE %I OWNER TO nightshift_migrator', current_database()
  );
END
$$;
