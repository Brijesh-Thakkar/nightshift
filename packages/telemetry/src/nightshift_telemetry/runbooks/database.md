# Checking the database

## Separate waiting from working

Use get_db_health. If requests wait for a connection and all connections are in use, the pool is the bottleneck. Then check whether each command became slower, or whether there are simply more of them.

## Compare the services that share it

Several services use the same database. If all of them slowed down together, look at the database. If only one did, look at that service and its own pool, settings and commands.
