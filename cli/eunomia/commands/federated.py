"""Federated catalogs: an EDC Federated Catalog that crawls the agents.

The catalog (github.com/EunomiaUPM/EDC_Eunomia_federated_catalog) keeps a
cache of every agent's DSP catalog. It is a participant like the agents: its
own key, did:jwk and Fafnir wallet, a DataSpaceParticipant credential from an
authority, and a GNAP grant with each agent it crawls. The authority registers
it as a participant of type Catalog.

  1. Credential   the catalog asks the authority for its credential when it
                  starts (certificate only, approved at once), so onboarding
                  writes the authority's URL into its configuration and
                  restarts it
  2. Webhook      the authority's participant events (participants:*) keep
                  the catalog's list of agents up to date: the CLI subscribes
                  the catalog's webhook with a secret only the two share
  3. Sync         agents the authority admitted before the subscription, or
                  whose events the authority does not send, are announced to
                  the webhook by the CLI itself, signed with the same secret

Every agent on this machine then browses the catalog in its console
(/admin/catalog): its configuration gets catalog.federated_catalog.

Every step checks first, so `eunomia fc onboard` is safe to re-run.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from string import Template
from typing import Iterable, List, Optional

from .. import compose, http, log, settings
from ..settings import CONFIG_DIR
from . import instances
from .instances import Instance

WEBHOOK_PATH = "/webhook/participants/events"
CALLBACK_PATH = "/webhook/gnap/callback"
MGMT_PATH = "/api/management"
# Participant events, and the credential revocations that remove an agent.
TOPICS = ("participants:*", "heimdall:vc_status:*")
CREDENTIAL_TIMEOUT = 180.0


# ---------------------------------------------------------------------------
# Creating one
# ---------------------------------------------------------------------------


def new_instance(inst: Instance, taken: List[int]) -> Instance:
    """A catalog's extra ports and secrets on top of the HTTP (console) and DB ports."""
    other = local()
    if other:
        raise log.fail(
            f"There is already a federated catalog here ({other.name!r}): every agent's console points at one.\n"
            f"Remove it first with: eunomia rm {other.name}"
        )
    lo, hi = settings.http_ports()
    mgmt = compose.free_port(lo, hi, exclude=taken)
    webhook = compose.free_port(lo, hi, exclude=taken + [mgmt])
    return Instance(
        inst.name,
        "catalog",
        "local",
        http_port=inst.http_port,
        db_port=inst.db_port,
        mgmt_port=mgmt,
        webhook_port=webhook,
        mgmt_key=secrets.token_hex(24),
        webhook_secret=secrets.token_hex(32),
    )


def prepare(inst: Instance) -> None:
    """Identity (key, certificate, did:jwk), wallet and catalog configuration."""
    instances.new_vault("agent", inst.name, inst.dir / "vault")
    secrets_dir = inst.dir / "vault" / "secrets"
    # The wallet keeps its tables in their own database of the catalog's Postgres.
    (secrets_dir / "db.json.example").write_text(json.dumps({"user": "catalog", "password": "catalog", "name": "wallet"}, indent=2) + "\n")
    (inst.dir / "did").write_text(_jwk_did(secrets_dir) + "\n")
    (inst.dir / "config" / "fafnir.yaml").write_text((CONFIG_DIR / "agent" / "standalone" / "fafnir.template.yaml").read_text())
    write_config(inst, None)


def _jwk_did(secrets_dir) -> str:
    """did:jwk of the RSA key, as the catalog and Fafnir build it: {"e","kty","n"}, base64url without padding."""
    out = compose.run(
        [
            "docker", "run", "--rm", "-v", f"{secrets_dir.resolve()}:/in:ro", "postgres:18", "sh", "-c",
            "openssl rsa -in /in/private_key.pem.example -noout -modulus; "
            "openssl rsa -in /in/private_key.pem.example -noout -text | grep publicExponent",
        ],
        capture=True,
    )
    modulus = re.search(r"Modulus=([0-9A-Fa-f]+)", out)
    exponent = re.search(r"publicExponent: (\d+)", out)
    if not (modulus and exponent):
        raise log.fail(f"Could not read the catalog's public key:\n{out}")
    e = int(exponent.group(1))

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    jwk = '{"e":"%s","kty":"RSA","n":"%s"}' % (b64(e.to_bytes((e.bit_length() + 7) // 8, "big")), b64(bytes.fromhex(modulus.group(1))))
    return "did:jwk:" + b64(jwk.encode())


def did(inst: Instance) -> str:
    return (inst.dir / "did").read_text().strip()


def render_config(inst: Instance, authority: Optional[Instance]) -> str:
    """federated-catalog.properties of a local catalog."""
    if authority:
        line = f"edc.catalog.gnap.authority.url={authority.peer.docker_url}"
    else:
        line = "# not onboarded yet: eunomia fc onboard sets edc.catalog.gnap.authority.url"
    values = {
        "DID": did(inst),
        "PORT": str(inst.http_port),
        "MGMT_PORT": str(inst.mgmt_port),
        "WEBHOOK_PORT": str(inst.webhook_port),
        "MGMT_KEY": inst.mgmt_key,
        "AUTHORITY": line,
    }
    template = CONFIG_DIR / "catalog" / "standalone" / "federated-catalog.template.properties"
    return Template(template.read_text()).substitute(values)


def write_config(inst: Instance, authority: Optional[Instance]) -> bool:
    """Write the configuration; True when it changed."""
    path = inst.dir / "config" / "federated-catalog.properties"
    text = render_config(inst, authority)
    if path.is_file() and path.read_text() == text:
        return False
    path.write_text(text)
    return True


# ---------------------------------------------------------------------------
# What it shows
# ---------------------------------------------------------------------------


def urls(inst: Instance):
    host = f"http://{settings.local_host()}"
    return {
        "console": f"{host}:{inst.http_port}/",
        "management": f"{host}:{inst.mgmt_port}{MGMT_PATH}",
        "webhook": f"{host}:{inst.webhook_port}{WEBHOOK_PATH}",
        # As the authority and the agents reach it, from their containers.
        "docker_webhook": f"http://host.docker.internal:{inst.webhook_port}{WEBHOOK_PATH}",
        "docker_management": f"http://host.docker.internal:{inst.mgmt_port}{MGMT_PATH}",
    }


def notebook_env() -> dict:
    """What 05_federated_catalog reads: the local catalog and the authority it is onboarded with. {} without one."""
    cat = local()
    if not cat:
        return {}
    env = {
        "EUNOMIA_CATALOG": cat.name,
        "EUNOMIA_CATALOG_URL": urls(cat)["console"].rstrip("/"),
        "EUNOMIA_CATALOG_MANAGEMENT_URL": urls(cat)["management"],
        "EUNOMIA_CATALOG_API_KEY": cat.mgmt_key,
        "EUNOMIA_CATALOG_DID": did(cat),
    }
    authority = next((i for i in instances.all_instances() if i.name == cat.authority), None) if cat.authority else None
    if authority:
        env["EUNOMIA_AUTHORITY"] = authority.name
        env["EUNOMIA_AUTHORITY_URL"] = authority.peer.url
    return env


def describe(inst: Instance) -> str:
    u = {k: settings.for_humans(v) for k, v in urls(inst).items()}
    onboarded = f"onboarded with {inst.authority}" if inst.authority else f"not onboarded (eunomia fc onboard {inst.name})"
    return "\n".join(
        [
            f"\nFederated catalog {inst.name!r} ({onboarded}):",
            f"  Console          {u['console']}   (no login: keep it on this machine)",
            f"  Management API   {u['management']}   (x-api-key: {inst.mgmt_key})",
            f"  Webhook          {u['webhook']}",
            f"  DID              {did(inst)[:60]}...",
            f"  Postgres         127.0.0.1:{inst.db_port}",
            f"  Logs             eunomia logs {inst.name}",
        ]
    )


def local() -> Optional[Instance]:
    """The federated catalog on this machine, if there is one (there is at most one)."""
    return next((i for i in instances.all_instances() if i.kind == "catalog" and i.local), None)


def agent_block() -> str:
    """catalog.federated_catalog of an agent's configuration: the local catalog, if any."""
    cat = local()
    if not cat:
        return "  # federated_catalog: added by `eunomia fc add`"
    return (
        "  # The local federated catalog, browsed in the console's /admin/catalog.\n"
        "  federated_catalog:\n"
        f'    url: "{urls(cat)["docker_management"]}"\n'
        f'    api_key: "{cat.mgmt_key}"'
    )


# ---------------------------------------------------------------------------
# Onboarding
# ---------------------------------------------------------------------------


def _participants(authority: Instance) -> List[dict]:
    """The authority's participants: /.well-known/federated-catalog."""
    return http.get_json(f"{authority.peer.url}/.well-known/federated-catalog") or []


def registered(inst: Instance, authority: Instance) -> Optional[dict]:
    me = did(inst)
    return next((p for p in _participants(authority) if p.get("participant_id") == me), None)


def onboard(inst: Instance, authority: Instance) -> Instance:
    """Credential, webhook subscription and the agents the authority already admitted."""
    if not inst.local:
        raise log.fail(f"{inst.name!r} is not a local federated catalog")
    log.step(f"Onboarding federated catalog {inst.name} with {authority.name}")
    if inst.authority and inst.authority != authority.name:
        log.warn(f"{inst.name} was onboarded with {inst.authority}: it now asks {authority.name} for its credential")
    inst = _with(inst, authority=authority.name)
    instances.save(inst)

    # 1. The credential: the catalog asks for it at start, from the authority in its configuration.
    if write_config(inst, authority):
        log.info(f"{inst.name} now asks {authority.name} for its credential: restarting it")
        instances.compose_run(inst, "restart", "catalog")
        compose.wait_http(inst.name, f"{inst.peer.url}{instances.READINESS['catalog']}")
    _wait_credential(inst, authority)

    # 2. The authority's participant events.
    subscribe(inst, authority)

    # 3. The agents it admitted before.
    sync(inst, authority)
    log.ok(f"\n{inst.name} is onboarded with {authority.name}. Its console: {settings.for_humans(urls(inst)['console'])}")
    return inst


def _wait_credential(inst: Instance, authority: Instance) -> None:
    deadline = time.monotonic() + CREDENTIAL_TIMEOUT
    while True:
        found = registered(inst, authority)
        if found:
            kind = found.get("participant_type", "?")
            log.ok(f"{inst.name} holds its credential: {authority.name} registered it as a {kind}")
            if kind != "Catalog":
                log.warn(f"{authority.name} does not tell catalogs apart (participant_type {kind}): an older Heimdall")
            return
        if time.monotonic() > deadline:
            raise log.fail(
                f"{authority.name} has not registered {inst.name} after {int(CREDENTIAL_TIMEOUT)} s.\n"
                f"The catalog asks for its credential when it starts; see why with: eunomia logs {inst.name} catalog\n"
                f"and: eunomia logs {authority.name}"
            )
        time.sleep(3)


def _subscriptions(authority: Instance) -> List[dict]:
    return http.items(f"{authority.peer.url}/api/v1/events/subscriptions")


def subscribe(inst: Instance, authority: Instance) -> None:
    """Subscribe the catalog's webhook to the authority's participant events (idempotent)."""
    callback = urls(inst)["docker_webhook"]
    existing = {(s.get("callback_address"), s.get("topic_pattern")) for s in _subscriptions(authority)}
    for topic in TOPICS:
        if (callback, topic) in existing:
            log.info(f"{authority.name} already sends {topic} to {inst.name}")
            continue
        http.checked(
            "POST",
            f"{authority.peer.url}/api/v1/events/subscriptions",
            {
                "callback_address": callback,
                "topic_pattern": topic,
                "secret": inst.webhook_secret,
                "delivery_format": "envelope",
                "retry_limit": 10,
            },
        )
        log.ok(f"{authority.name} sends {topic} to {inst.name}")


def unsubscribe(inst: Instance) -> None:
    """Drop the catalog's subscriptions from its authority, if it is still there. Never aborts."""
    if not inst.authority or not (settings.INSTANCES_DIR / inst.authority).is_dir():
        return
    authority = instances.get(inst.authority)
    if http.probe(f"{authority.peer.url}{instances.READINESS['authority']}") != 200:
        return
    callback = urls(inst)["docker_webhook"]
    try:
        for s in _subscriptions(authority):
            if s.get("callback_address") == callback and s.get("id"):
                http.request("DELETE", f"{authority.peer.url}/api/v1/events/subscriptions/{s['id']}")
    except log.Abort:
        log.warn(f"Could not drop {inst.name}'s subscriptions from {authority.name}")


# ---------------------------------------------------------------------------
# Sync: announce agents to the webhook
# ---------------------------------------------------------------------------


def _signed_event(inst: Instance, participant: dict) -> http.Response:
    """A participants:registered event, as the authority sends it (bare payload, topic in a header)."""
    body = json.dumps(
        {
            "participant_id": participant["participant_id"],
            "participant_type": "Agent",
            "base_url": participant["base_url"],
        }
    ).encode()
    signature = hmac.new(inst.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    return http.raw_post(
        urls(inst)["webhook"],
        body,
        {
            "Content-Type": "application/json",
            "X-Event-Topic": "participants:registered",
            "X-Hub-Signature-256": f"sha256={signature}",
            "X-Event-Id": f"eunomia-sync-{int(time.time())}",
        },
    )


def sync(inst: Instance, authority: Instance, only: Iterable[str] = ()) -> None:
    """Announce the authority's agents to the catalog (all of them, or the DIDs in `only`)."""
    wanted = set(only)
    agents = [
        p
        for p in _participants(authority)
        if p.get("participant_type", "Agent") == "Agent" and p.get("base_url") and (not wanted or p.get("participant_id") in wanted)
    ]
    if not agents:
        log.info(f"{authority.name} has admitted no agents yet: {inst.name} learns of them as they are onboarded")
        return
    for p in agents:
        name = p.get("participant_slug") or p.get("participant_nick") or p["participant_id"][:40]
        r = _signed_event(inst, p)
        if r.ok:
            log.ok(f"{inst.name} crawls {name} ({p['base_url']})")
        else:
            log.warn(f"{inst.name} did not take {name}: HTTP {r.status} {r.text[:200]}. See: eunomia logs {inst.name} catalog")


def announce(agent: Instance, authority: Instance) -> None:
    """After an agent is onboarded: every local catalog onboarded with that authority crawls it."""
    for cat in instances.all_instances():
        if cat.kind != "catalog" or not cat.local or cat.authority != authority.name:
            continue
        if instances.state(cat).startswith("running"):
            agent_did = http.get_json(f"{agent.peer.url}/.well-known/did.json")["id"]
            sync(cat, authority, only=[agent_did])


# ---------------------------------------------------------------------------
# The agents' consoles
# ---------------------------------------------------------------------------


def wire_agents() -> None:
    """Point every local agent's console at the local catalog (or at none), restarting the agents that change."""
    for agent in instances.all_instances():
        if agent.kind != "agent" or not agent.local:
            continue
        path = agent.dir / "config" / "agent.yaml"
        config, _ = instances.render_agent_config(agent.name, agent.http_port)
        if path.is_file() and path.read_text() == config:
            continue
        path.write_text(config)
        if instances.state(agent).startswith(("running", "restarting")):
            log.info(f"{agent.name}: its console now browses the federated catalog; restarting it")
            instances.compose_run(agent, "restart", "agent")
            compose.wait_http(agent.name, f"{agent.peer.url}{instances.READINESS['agent']}")


def _with(inst: Instance, **changes) -> Instance:
    from dataclasses import replace

    return replace(inst, **changes)
