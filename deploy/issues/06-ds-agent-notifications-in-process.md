# [ds-agent] Console notifications are kept in process memory

**Repository:** EunomiaUPM/ds-agent · **Type:** enhancement · **Seen at:** `1d131e0b`

## What happens

The BFF sends live notifications to the console over `/api/ws` from an in-process `tokio::sync::broadcast` channel:

- `crates/bff/src/gateway/service.rs:60-69`, `crates/bff/src/gateway/router.rs:90`

With more than one ds-agent process behind a load balancer, an event handled by one process reaches only the browsers connected to that one.

## Proposal

Publish notifications through Redis pub/sub (already a dependency), so any process can deliver them. Until then, deployments must keep a single control plane replica.
