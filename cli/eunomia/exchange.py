"""A DSP exchange between two agents, whatever data they share.

  Session        discovery (DIDs, GNAP login, callback, catalog request),
                 the grant on the dataset, contract negotiation step by
                 step, transfers and their lifecycle; every step's state is
                 asserted, so a 200 that carries an embedded DSP rejection
                 still fails
  offer()        the offer exactly as the catalog advertises it
  Transfer       one transfer: the process id on each side, and where the
                 consumer reads a pull from
  EventSink      a throwaway endpoint the pushed data lands on

Every RPC body is JSON-LD (@context and @type), and each agent names its own
negotiation or transfer process by its local id (@id): the DSP consumerPid
and providerPid only correlate the two. The initial GNAP grant covers the
catalog; negotiating on a dataset needs the grant widened to it first.

Extensions build their tests and tools on it; the demo's `test`, `robots`
and `events` are three examples.
"""

from __future__ import annotations

import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit, urlunsplit

from . import http, log, settings
from .commands import onboard
from .commands.onboard import Peer

VERBOSE = False

CONTEXT = "https://w3id.org/eunomia/v1/context.jsonld"
PULL = "http+pull"
PUSH = "http+push"
# What a push transfer request names as its endpoint type.
HTTP_ENDPOINT = "https://w3id.org/idsa/v4.1/HTTP"


def message(kind: str, **fields: Any) -> Dict[str, Any]:
    """An RPC body: JSON-LD, or the agent refuses it with 400."""
    return {"@context": CONTEXT, "@type": kind, **fields}


def text(value: Any) -> str:
    """A DCAT text in a DSP catalog: plain, {"@value": ...}, a language map, or a list of them."""
    if isinstance(value, list):
        return text(value[0]) if value else ""
    if isinstance(value, dict):
        if "@value" in value:
            return str(value["@value"])
        return str(value.get("en") or next(iter(value.values()), ""))
    return value or ""


def title(dataset: Dict[str, Any]) -> str:
    return text(dataset.get("title") or dataset.get("dct:title")) or dataset.get("@id", "")


def verbose(on: bool) -> None:
    """Dump every request and response of the exchange."""
    global VERBOSE
    VERBOSE = on


def _dump(label: str, payload: Any) -> None:
    if VERBOSE:
        log.info(f"  {label}: {json.dumps(payload, indent=2, ensure_ascii=False)}")


def dig(obj: Any, *keys: str) -> Any:
    for key in keys:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(key)
    return obj


def rpc(url: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    _dump(f"-> {url}", payload)
    body = http.post_json(url, payload, timeout=60) or {}
    _dump("<-", body)
    return body


def expect_state(body: Dict[str, Any], url: str, *accepted: str) -> str:
    """The state sits under different keys depending on the answer's shape."""
    state = (
        dig(body, "response", "state")
        or dig(body, "negotiationAgentModel", "state")
        or dig(body, "transferAgentModel", "state")
        or dig(body, "state")
    )
    pretty = json.dumps(body, indent=2, ensure_ascii=False)[:1500]
    if state is None:
        raise log.fail(f"{url}: no state in response\n{pretty}")
    short = state.rsplit(":", 1)[-1].upper()
    if short not in {s.upper() for s in accepted}:
        raise log.fail(f"{url}: expected {' or '.join(accepted)}, got {state}\n{pretty}")
    return short


def pick_dataset(datasets: List[Dict[str, Any]], wanted: str, is_default: bool) -> Dict[str, Any]:
    """The first dataset whose title or id contains `wanted`. Datasets without a policy cannot be negotiated."""
    usable = [d for d in datasets if d.get("hasPolicy")]
    if not usable:
        raise log.fail("The catalog has no dataset with a policy.")
    needle = wanted.casefold()
    for d in usable:
        if needle in title(d).casefold() or needle in d.get("@id", "").casefold():
            return d
    if not is_default:
        titles = "\n".join(f"  - {title(d)}" for d in usable)
        raise log.fail(f"No dataset matches {wanted!r}. Available:\n{titles}")
    log.info(f"No dataset matches the default {wanted!r}, using the first one")
    return usable[0]


def offer(policy: Dict[str, Any], target: str, assigner: str = "") -> Dict[str, Any]:
    """Echo the offer exactly as the catalog advertises it, naming its target and assigner.

    Inventing permissions here would measure the agents' tolerance for
    mismatched offers instead of the real negotiation.
    """
    out = {**policy, "@type": "Offer", "target": target}
    if assigner:
        out["assigner"] = assigner
    return out


def formats(dataset: Dict[str, Any]) -> List[str]:
    out = []
    for dist in dataset.get("distribution") or []:
        fmt = dist.get("format") or dist.get("dct:format") or dist.get("formats")
        fmt = fmt.get("@id") if isinstance(fmt, dict) else fmt
        if fmt:
            out.append(fmt)
    return out


@dataclass
class Transfer:
    """One transfer: each agent's own process id, and the DSP ids that correlate them."""

    consumer_id: str
    provider_id: str
    consumer_pid: str
    provider_pid: str


# ---------------------------------------------------------------------------
# Push sink
# ---------------------------------------------------------------------------


class EventSink:
    """A throwaway HTTP endpoint that collects what the data space pushes to it.

    It listens on every interface: the consumer agent reaches it from its
    container at http://host.docker.internal:<port>/events.
    """

    def __init__(self, port: int) -> None:
        self.port = port
        self.events: "queue.Queue[Any]" = queue.Queue()
        events = self.events

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802 (http.server API)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                try:
                    events.put(json.loads(raw))
                except ValueError:
                    events.put(raw.decode("utf-8", errors="replace"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args: Any) -> None:
                pass

        try:
            self.server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
        except OSError as e:
            raise log.fail(f"Cannot listen on port {port} for the pushed events ({e}). Set EUNOMIA_SINK_PORT to a free port.")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def docker_url(self) -> str:
        return f"http://host.docker.internal:{self.port}/events"

    @property
    def data_address(self) -> Dict[str, Any]:
        """What a push transfer request names as its destination."""
        return {"endpointType": HTTP_ENDPOINT, "endpoint": self.docker_url, "endpointProperties": []}

    def __enter__(self) -> "EventSink":
        self.thread.start()
        return self

    def __exit__(self, *exc: Any) -> None:
        self.server.shutdown()
        self.server.server_close()

    def wait(self, timeout: float) -> Optional[Any]:
        try:
            return self.events.get(timeout=timeout)
        except queue.Empty:
            return None


def sink_port() -> int:
    """Where the CLI's own push legs listen (EUNOMIA_SINK_PORT, default 1290)."""
    return settings.port("EUNOMIA_SINK_PORT", 1290)


# ---------------------------------------------------------------------------
# The exchange
# ---------------------------------------------------------------------------


class Session:
    """Two agents, consumer and provider in this exchange, after discovery.

    `empty_hint` is what to tell the person when the provider's catalog is
    empty: the command that publishes into it.
    """

    def __init__(self, consumer: Peer, provider: Peer, empty_hint: str = "") -> None:
        self.consumer_peer = consumer
        self.provider_peer = provider
        self.consumer = consumer.url
        self.provider = provider.url
        self.empty_hint = empty_hint
        self.provider_did = ""
        self.provider_dsp = ""
        self.callback = ""

    def discover(self) -> List[Dict[str, Any]]:
        """DIDs, the GNAP login if missing, the consumer's callback and the provider's catalog."""
        c, p = self.consumer_peer, self.provider_peer
        log.step(f"Step 1 · {c.name} (consumer) and {p.name} (provider)")
        consumer_did = http.get_json(f"{self.consumer}/api/v1/mates/myself")["participant_id"]
        self.provider_did = http.get_json(f"{self.provider}/api/v1/mates/myself")["participant_id"]
        log.info(f"{c.name:<9} DID: {consumer_did}")
        log.info(f"{p.name:<9} DID: {self.provider_did}")

        # The GNAP login is idempotent: it skips when the token is already there.
        if onboard.has_token(c, self.provider_did):
            log.ok(f"{c.name} is logged in with {p.name}")
        else:
            onboard.connect(c, p)

        version = http.get_json(f"{self.consumer}/.well-known/dspace-version/2025-1")
        self.callback = c.docker_url + version["path"]
        log.info(f"Consumer callback: {self.callback}")

        log.step(f"Step 2 · Requesting the catalog of {p.name}")
        cat = rpc(
            f"{self.consumer}/dsp/current/catalog/rpc/setup-catalog-request",
            message("RpcCatalogRequestMessage", associatedAgentPeer=self.provider_did, noCache=True),
        )
        response = cat.get("response") or {}
        datasets = response.get("dataset") or []
        if isinstance(datasets, dict):
            datasets = [datasets]
        if not datasets:
            raise log.fail(f"The catalog of {p.name} is empty." + (f" Publish into it: {self.empty_hint}" if self.empty_hint else ""))
        service = response.get("service")
        service = service[0] if isinstance(service, list) and service else service
        self.provider_dsp = dig(service, "endpointURL")
        if not self.provider_dsp:
            raise log.fail("The catalog response carries no service endpointURL")
        log.ok(f"Catalog returned {len(datasets)} dataset(s)")
        return datasets

    # -- the grant ------------------------------------------------------------

    def widen(self, dataset_id: str) -> None:
        """Widen the consumer's GNAP grant to the dataset: the login grant covers the catalog only."""
        grant = onboard.approved_grant(self.consumer_peer, self.provider_did)
        if not grant:
            raise log.fail(f"{self.consumer_peer.name} holds no grant for {self.provider_peer.name}: eunomia login {self.consumer_peer.name} {self.provider_peer.name}")
        covered = [g.get("identifier") for g in grant.get("granted") or []]
        if dataset_id in covered:
            log.info(f"The grant already covers {dataset_id}")
            return
        rpc(f"{self.consumer}/api/v1/peer-connection/request/{grant['id']}/access", {"dataset": dataset_id})
        log.ok(f"Grant {grant['id']} widened to {dataset_id}")

    # -- negotiation ----------------------------------------------------------

    def _provider_process(self, path: str, field: str, value: str) -> str:
        """The provider's own id of the process the consumer opened, found by its DSP id."""
        for _ in range(20):
            for item in http.items(f"{self.provider}/api/v1/{path}", limit=50):
                if dig(item, "correlation", field) == value:
                    return item["id"]
            time.sleep(0.25)
        raise log.fail(f"{self.provider_peer.name} has no process with {field} {value}")

    def negotiate(self, the_offer: Dict[str, Any]) -> str:
        """The whole contract negotiation, step by step. Returns the agreement id."""
        log.step("Step 3 · Contract negotiation")
        self.widen(the_offer["target"])
        consumer, provider = self.consumer, self.provider
        url = f"{consumer}/dsp/current/negotiations/rpc/setup-request-init"
        body = rpc(
            url,
            message(
                "RpcNegotiationRequestInitMessage",
                associatedAgentPeer=self.provider_did,
                providerAddress=self.provider_dsp,
                callbackAddress=self.callback,
                offer=the_offer,
            ),
        )
        expect_state(body, url, "REQUESTED")
        consumer_id = dig(body, "negotiationAgentModel", "id")
        consumer_pid = dig(body, "negotiationAgentModel", "correlation", "consumerPid")
        if not (consumer_id and consumer_pid):
            raise log.fail(f"setup-request-init returned no process id\n{json.dumps(body, indent=2)[:1500]}")
        provider_id = self._provider_process("negotiation-agent/negotiation-processes", "consumerPid", consumer_pid)
        log.ok(f"  1/8 REQUESTED  {consumer_pid}")

        own = {consumer: consumer_id, provider: provider_id}
        steps = (
            (provider, "setup-offer", "RpcNegotiationOfferMessage", {"offer": the_offer}, "OFFERED", "2/8 OFFERED    (provider)"),
            (consumer, "setup-request", "RpcNegotiationRequestMessage", {"offer": the_offer}, "REQUESTED", "3/8 REQUESTED  (consumer)"),
            (provider, "setup-offer", "RpcNegotiationOfferMessage", {"offer": the_offer}, "OFFERED", "4/8 OFFERED    (provider, final terms)"),
            (consumer, "setup-acceptance", "RpcNegotiationAcceptanceMessage", {}, "ACCEPTED", "5/8 ACCEPTED   (consumer)"),
            (provider, "setup-agreement", "RpcNegotiationAgreementMessage", {}, "AGREED", "6/8 AGREED     (provider)"),
            (consumer, "setup-verification", "RpcNegotiationVerificationMessage", {}, "VERIFIED", "7/8 VERIFIED   (consumer)"),
            (provider, "setup-finalization", "RpcNegotiationFinalizationMessage", {}, "FINALIZED", "8/8 FINALIZED  (provider)"),
        )
        for base, rpc_name, kind, extra, state, label in steps:
            url = f"{base}/dsp/current/negotiations/rpc/{rpc_name}"
            expect_state(rpc(url, message(kind, **{"@id": own[base]}, **extra)), url, state)
            log.ok(f"  {label}")

        agreements = http.items(f"{provider}/api/v1/negotiation-agent/agreements/process/{provider_id}")
        if not agreements:
            raise log.fail(f"The negotiation finalized but {self.provider_peer.name} lists no agreement for it")
        agreement = agreements[0]["id"]
        log.ok(f"  agreement    {agreement}")
        return agreement

    # -- transfers --------------------------------------------------------------

    def request_transfer(self, agreement: str, fmt: str, data_address: Optional[Dict[str, Any]] = None, auto_start: bool = False) -> Transfer:
        """Open a transfer on the agreement. With auto_start the provider starts it on its own (bff-rpc)."""
        route = "bff-rpc" if auto_start else "rpc"
        url = f"{self.consumer}/dsp/current/transfers/{route}/setup-request"
        fields: Dict[str, Any] = {
            "associatedAgentPeer": self.provider_did,
            "providerAddress": self.provider_dsp,
            "callbackAddress": self.callback,
            "agreementId": agreement,
            "format": fmt,
        }
        if data_address:
            fields["dataAddress"] = data_address
        body = rpc(url, message("RpcTransferRequestMessage", **fields))
        expect_state(body, url, "REQUESTED", "STARTED")
        model = body.get("transferAgentModel") or {}
        consumer_pid, provider_pid = dig(model, "correlation", "consumerPid"), dig(model, "correlation", "providerPid")
        if not (model.get("id") and provider_pid):
            raise log.fail(f"Transfer setup-request returned no process id\n{json.dumps(body, indent=2)[:1500]}")
        provider_id = self._provider_process("transfer-agent/transfer-processes", "providerPid", provider_pid)
        log.ok(f"  REQUESTED  {fmt}  {provider_pid}")
        return Transfer(model["id"], provider_id, consumer_pid or "", provider_pid)

    def _provider_rpc(self, name: str, kind: str, transfer: Transfer, state: str, **extra: Any) -> Dict[str, Any]:
        url = f"{self.provider}/dsp/current/transfers/rpc/{name}"
        body = rpc(url, message(kind, **{"@id": transfer.provider_id}, **extra))
        expect_state(body, url, state)
        return body

    def start(self, transfer: Transfer) -> Dict[str, Any]:
        body = self._provider_rpc("setup-start", "RpcTransferStartMessage", transfer, "STARTED")
        log.ok("  STARTED    (provider)")
        return body

    def wait_started(self, transfer: Transfer, timeout: float = 15.0) -> None:
        """For auto-started transfers: until the consumer sees STARTED."""
        deadline = time.monotonic() + timeout
        state = ""
        while time.monotonic() < deadline:
            state = str(http.get_json(f"{self.consumer}/api/v1/transfer-agent/transfer-processes/{transfer.consumer_id}").get("state", ""))
            if state.rsplit(":", 1)[-1].upper() == "STARTED":
                log.ok("  STARTED    (by the provider, on its own)")
                return
            time.sleep(0.3)
        raise log.fail(f"The transfer did not start on its own: {state or 'no state'}")

    def pull_address(self, transfer: Transfer, timeout: float = 15.0) -> Dict[str, Any]:
        """Where the consumer reads a started pull: its own dataplane, with the listener token.

        {"url": ..., "headers": {"Authorization": "Bearer ..."}}. The consumer's
        dataplane forwards to the provider's with the transfer token; the
        provider checks the agreement's policy and calls its backend.
        """
        url = f"{self.consumer}/api/v1/transfer-agent/dataplane/dataplane-processes/transfer-process/{transfer.consumer_id}"
        deadline = time.monotonic() + timeout
        dp: Dict[str, Any] = {}
        while time.monotonic() < deadline:
            r = http.request("GET", url)
            dp = r.json() if r.ok else {}
            if dp.get("state") == "Started":
                break
            time.sleep(0.3)
        token = dig(dp, "ingressConfig", "HttpListener", "token")
        if not (dp.get("id") and token):
            raise log.fail(f"The consumer's dataplane did not start for the transfer\n{json.dumps(dp, indent=2)[:1200]}")
        return {"url": f"{self.consumer}/dataplane/proxy/{dp['id']}", "headers": {"Authorization": f"Bearer {token}"}}

    def suspend_resume(self, transfer: Transfer) -> None:
        self._provider_rpc("setup-suspension", "RpcTransferSuspensionMessage", transfer, "SUSPENDED", code="SUSPEND", reason=["eunomia suspension"])
        log.ok("  SUSPENDED  (provider)")
        self._provider_rpc("setup-start", "RpcTransferStartMessage", transfer, "STARTED")
        log.ok("  STARTED    (provider, resumed)")

    def complete(self, transfer: Transfer) -> None:
        self._provider_rpc("setup-completion", "RpcTransferCompletionMessage", transfer, "COMPLETED")
        log.ok("  COMPLETED  (provider)")
