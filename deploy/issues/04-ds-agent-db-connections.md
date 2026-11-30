# [ds-agent] About 20 Postgres connections per process, one pool per module

**Repository:** EunomiaUPM/ds-agent · **Type:** enhancement · **Seen at:** `1d131e0b`

## What happens

Each module opens its own database pool (17 call sites of `Database::connect` / `get_db_connection` in `crates/*/src/setup/`). One ds-agent process holds about 19 connections to Postgres.

With the default `max_connections = 100`, a sixth process (1 control plane + 5 data plane replicas) cannot start:

```
Failed to create catalog router: DatabaseError { ... reason: "Error connecting to database", source: Some(Conn(SqlxError(PoolTimedOut))) }
```

and Postgres refuses every new client (`FATAL: sorry, too many clients already`).

## Proposal

- One pool shared by every module; and/or
- the pool size in the config (`db.max_connections`), so it can be sized to the deployment, or to a managed database's limit.

## Workaround today

`max_connections=250` on our Postgres.
