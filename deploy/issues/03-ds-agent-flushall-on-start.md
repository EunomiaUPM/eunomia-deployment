# [ds-agent] Every process start runs FLUSHALL on Redis

**Repository:** EunomiaUPM/ds-agent · **Type:** bug · **Seen at:** `1d131e0b`

## What happens

Boot step 3 flushes the whole Redis database:

- `crates/common/src/boot/mod.rs:187`: `S::cleanup_cache(&config)`
- `crates/monolith/src/setup/boot.rs:208`: `cleanup_cache` → `flush_redis_cache`
- `crates/common/src/utils.rs:41-53`: `redis::cmd("FLUSHALL")`

With one process per Redis this is harmless. With several (replicas, or a data plane scaled by an autoscaler), every new process empties the cache all the others are using. With a Redis shared with anything else, it deletes that too.

In a load test, 48 in-flight requests on the other pods failed at the moment a new data plane pod started (and flushed). We did not isolate the flush as the only cause.

## Proposal

- Flush in `setup`, which runs once, rather than in `start`; or
- prefix the keys per agent and delete only that prefix; or
- nothing at all, since the cache reads through to Postgres.
