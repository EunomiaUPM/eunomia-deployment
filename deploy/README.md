# EUNOMIA on Kubernetes

Helm charts for the same participants that `eunomia authority add` / `agent add`
run with docker compose: same images (`versions.env`), same config templates
(`static/config/*/standalone`, linked into each chart's `files/`), same
identity files. One participant per namespace; inside it the services keep
their compose names (`db`, `redis`, `wallet`), so the templates work unchanged.

```
                      *.eunomia.localtest.me  (port 80 of this machine)
                                   │
                   ┌───────────────┴───────────────┐
                   │ Gateway (Envoy, Gateway API)  │   one HTTPRoute per participant
                   └──┬──────────────┬─────────────┘
       authority.…    │              │  provider.… / consumer.…
                      ▼              ├── /dataplane/proxy/*  ──► agent-dataplane (2..5, HPA)
                  heimdall           └── everything else     ──► agent (control plane)
                      │                                              │
                   wallet, db                          wallet, db, redis   (NetworkPolicies)
```

| compose | Kubernetes |
|---|---|
| `db` (postgres:18 + volume) | StatefulSet + PersistentVolumeClaim, or an external database (`database.internal: false`) |
| `redis` | Deployment (a cache; see below what happens when it is replaced) |
| `*-setup` (run once) | init containers: they run again, idempotently, whenever a pod is recreated |
| `wallet`, `heimdall`, `agent` | Deployments with readiness/liveness probes: Kubernetes restarts what fails |
| `agent` (one container) | two Deployments of the same image: `agent` (control plane) and `agent-dataplane` |
| `depends_on: service_healthy` | `wait-db` / `wait-wallet` init containers |
| `instances/<name>/config/` | ConfigMap rendered from the repo templates |
| `instances/<name>/vault/` | Secret `identity` (`scripts/new-identity.sh`) + an emptyDir for the derived keys |
| Fafnir's keys, in the container filesystem | PersistentVolumeClaim `wallet-vault` |
| `ports:` + `host.docker.internal` | Gateway API `HTTPRoute`, `http://<name>.eunomia.localtest.me` from everywhere |
| Docker network isolation | NetworkPolicies: only the control plane reaches the wallet, only the Gateway reaches the agents |

## A data space in one command

Needs Docker, [kind](https://kind.sigs.k8s.io), kubectl, Helm and PyYAML
(`pip install pyyaml`). `deploy/dataspace.yaml` describes the data space: one
authority, the agents, the domain and Helm values per participant.

```sh
./eunomia cloud up                 # cluster + participants + onboarding + GNAP logins (re-runnable)
./eunomia cloud status             # releases, pods, URLs, data plane autoscaler
./eunomia cloud test               # publish, negotiate, pull through the data plane
./eunomia cloud test --chaos       # ...with the provider's control plane down
./eunomia cloud test --load 120    # ...under load: watch the HPA add data plane pods
./eunomia cloud down               # uninstall it all, data and identities included
```

Another file, another data space: `./eunomia cloud up my-dataspace.yaml`. Two
data spaces can share a cluster as long as participant names differ.
`target: context` deploys to the cluster of a kubectl context instead of kind
(see `terraform/` for AWS).

From a fresh kind cluster with the images already pulled, three participants
are installed, answering and onboarded in about 40 seconds.

### By hand

What `eunomia cloud up` runs, for a single participant:

```sh
deploy/kind/up.sh                              # kind + Calico + Envoy Gateway + metrics-server
deploy/scripts/new-identity.sh authority authority
helm install authority deploy/helm/eunomia-authority -n authority
helm install provider deploy/helm/eunomia-agent -n provider $(deploy/scripts/new-identity.sh provider provider)
kubectl apply -f deploy/kind/sample-backend.yaml
```

| | URL | Console login |
|---|---|---|
| authority | http://authority.eunomia.localtest.me/admin/ (trailing slash) | none locally |
| agents | http://provider.eunomia.localtest.me/admin (no trailing slash) | `eunomia` / `eunomia`, checked in the browser only |

`*.localtest.me` is public DNS for 127.0.0.1, so the browser needs no setup;
inside the cluster CoreDNS sends the same names to the Gateway
(`kind/coredns-rewrite.sh`). Not `*.localhost`: Fafnir rewrites `localhost`
and `127.0.0.1` in every URL it calls into `host.docker.internal`.

`sample-backend.yaml` is a fixed JSON answered by Envoy (the image the Gateway
already pulled), readable only by the provider's data plane. The demo factory
of `extensions/demo` works too, but builds a Go image and runs Keycloak.

What was verified locally: onboarding and GNAP login of two agents; the 8 DSP
negotiation states (~0.5-0.8 s); HTTP pull through `/dataplane/proxy`, spread
over the data plane pods; pulls keep working with the control plane scaled to
0 (its API answers 503); the HPA scaling the data plane 2 → 5 under load with
no failed pulls; pods, Redis and Postgres restarting without losing identities
or credentials; the wallet unreachable from anything but the control plane.

## Clouds

`deploy/terraform/aws`: VPC, EKS (amd64 nodes), EBS volumes, network policies,
metrics-server, the same Gateway chart behind an NLB, ExternalDNS and a Let's
Encrypt wildcard certificate. Then `eunomia cloud up` with `target: context`.
Validated and plan-tested against mocked providers, not applied (see its README).

## Charts

- `helm/eunomia-authority`: Heimdall + Fafnir + Postgres. `role: eco | dataspace`.
- `helm/eunomia-agent`: ds-agent (control plane + data plane) + Fafnir + Postgres + Redis.
- `helm/eunomia-gateway`: the cluster's entry point (Envoy Gateway): NodePort on kind, a load balancer in a cloud, optional HTTPS.

Both take `route.domain` / `publicUrl.*` for the URL they advertise, and
`database.internal: false` + `database.host` for an external Postgres.

## Known limitations, and what ds-agent / Fafnir could fix

Each one is written up as an issue for its repository in [`issues/`](issues/).

| Finding | Workaround here | Proper fix |
|---|---|---|
| The ds-agent binary connects to the wallet at boot whatever it serves (`AuthApplication` → `FafnirService::new` → `POST /keys/new`), so the data plane cannot start without the wallet | `networkPolicy.dataplaneCanReachWallet: true` (temporary) | A data plane binary without the identity module; then `dataplane.image`/`args` and the flag to `false` |
| Fafnir writes private keys as files under `VAULT_PATH` and keeps only references in Postgres; a recreated container loses them (also with `docker compose down/up`) | Persistent volume for the wallet's vault directory | Keys in the database or a real Vault |
| ds-agent opens its Redis connection once, at boot, and never reopens it: when Redis is replaced every cached call fails while `/readiness` still answers 200 | The agent pods' liveness probe is `/api/v1/catalog-agent/catalogs/main`, which fails then, so Kubernetes restarts them | Reconnect to Redis (e.g. a connection manager) |
| Every ds-agent pod runs `FLUSHALL` on Redis at boot, so each new data plane pod empties the shared cache | Tolerated: the transfer cache reads through to Postgres | Flush only on `setup`, or only the pod's own keys |
| Each ds-agent pod opens ~20 Postgres connections (one pool per module) | `database.maxConnections: 250` | Configurable pool sizes / one shared pool |
| The console's live notifications live in the process (BFF broadcast channel) | One control plane replica | Redis pub/sub |
| The agent console login is checked in the browser only; the API is open | Gateway only, locally | Authentication at the Gateway (oauth2-proxy, as the authority's compose does) |

kind on WSL2: the kubelet is allowed to run on cgroup v1, and the cluster uses
Calico because kindnet's NetworkPolicies need nftables queues the WSL2 kernel
lacks.
