# [ds-agent] A process that only serves the data plane cannot start without the wallet

**Repository:** EunomiaUPM/ds-agent · **Type:** enhancement · **Seen at:** `1d131e0b`

## Context

Running ds-agent on Kubernetes, we split the agent into two Deployments of the same image: a control plane (catalog, DSP, GNAP, API, console) and a data plane that only receives `/dataplane/proxy/*`. The data plane scales on its own and keeps serving started transfers while the control plane is down, since transfer state is in Postgres and Redis.

To keep the Fafnir wallet (no authentication) isolated, a NetworkPolicy lets only the control plane reach it. The data plane pods then never start.

## What happens

`start` always builds the identity module, which calls the wallet at boot:

- `crates/monolith/src/setup/router.rs:41`: `AuthApplication::create_router(...).expect("Unable to build auth router")`
- `crates/auth/src/setup/app.rs:140-173`: `AuthApplication::wallet` → `FafnirService::new` (ymir) → `POST http://wallet:7001/keys/new`

If the wallet is unreachable, the process panics:

```
thread 'main' panicked at crates/monolith/src/setup/router.rs:41:95:
Unable to build auth router: PetitionError { ... url: "http://wallet:7001/keys/new", method: "POST" ... source: TimedOut }
```

## Proposal

A way to run only the data plane proxy, without the identity module, for example:

- a `start --role dataplane` mode, or
- a small binary that serves `DataplaneSetup::build_testing_proxy` (`crates/dataplane/src/setup/mod.rs`) with the config, Postgres and Redis it already needs.

The proxy itself does not need the wallet: in our tests it served every pull with the control plane scaled to zero.

## Workaround today

The data plane is allowed to reach the wallet (it never receives identity requests, since the gateway only routes `/dataplane/proxy/*` to it).
