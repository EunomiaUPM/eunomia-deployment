# [ds-agent] The Redis connection is never reopened: after Redis restarts, every cached call fails

**Repository:** EunomiaUPM/ds-agent · **Type:** bug · **Seen at:** `1d131e0b`

## What happens

ds-agent opens its Redis connection once, at boot (e.g. `get_multiplexed_async_connection()` in `crates/dataplane/src/setup/mod.rs`), and keeps using it. When the Redis server is restarted or replaced, that connection is dead and nothing reopens it:

- calls that go through the cache fail, e.g. `GET /api/v1/catalog-agent/catalogs/main` → **500**, and a peer's catalog request → `502 Petition Error ... Something unexpected happened`;
- `GET /api/v1/readiness` still answers **200**, so health checks do not notice;
- only restarting ds-agent recovers it.

An emptied Redis is fine (`FLUSHALL` with the same server: everything keeps working, the cache refills from Postgres). Only a new connection is needed.

## Reproduce

Seen on Kubernetes by replacing the Redis pod. With compose it should be the same (not tried):

```bash
docker restart <redis container>
curl -i http://<agent>/api/v1/catalog-agent/catalogs/main     # 500
curl -i http://<agent>/api/v1/readiness                       # 200
```

## Proposal

- Use a connection that reconnects, e.g. `redis::aio::ConnectionManager`.
- Optionally, make `/readiness` (or a separate liveness endpoint) check Redis.

## Workaround today

Our liveness probe calls `/api/v1/catalog-agent/catalogs/main`, so Kubernetes restarts the pods about a minute after Redis is replaced.
