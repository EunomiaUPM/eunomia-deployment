# [fafnir-wallet] Private keys are files inside the container: recreating it loses them

**Repository:** EunomiaUPM/fafnir-wallet · **Type:** bug · **Seen at:** `fc29987a`

## What happens

When a key is created, its private part goes to the vault and only a reference to the database:

- `src/modules/key_manager.rs:37-39`: `self.vault().write(None, &plan.id, &key)`, then `self.repo().keys().create(key_model)`

With `is_vault_real: false` (the only mode that works in v0.2.0, see `deployment/prod/docker-compose.agent.yaml` in eunomia-deployment) the vault is a directory under `VAULT_PATH`, which the compose files do not mount: it lives in the container's filesystem. A new container keeps the database rows but not the files, and every later use of the key fails:

```
ERROR ymir::errors::helpers: Error occurred: Read Error
Reason: Unable to read file: /app/vault/secrets/private_key.json.example
```

The agent's credential requests then fail (`POST /oid4vci` → 500), and the wallet does not recreate the key since its reference exists.

## Reproduce

Seen on Kubernetes, where pods are recreated often. With compose, `docker compose down && docker compose up` recreates the container the same way (not tried).

## Proposal

- Keep keys where the references are (encrypted in Postgres), or recreate a key whose file is missing; and
- until then, mount `VAULT_PATH` on a volume in eunomia-deployment's compose files (a one-line change there).

## Workaround today

A persistent volume for the wallet's vault directory.
