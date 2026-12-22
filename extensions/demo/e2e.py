"""The demo's end-to-end test: `eunomia demo test --consumer A --provider B`.

Any two agents will do; the provider needs the factory in its catalog
(`eunomia demo publish <provider>`).

  Discovery     participant DIDs, GNAP login, callback path, catalog request
  Grant         the consumer's grant widened to the dataset
  Negotiation   REQUESTED -> OFFERED -> REQUESTED -> OFFERED -> ACCEPTED
                -> AGREED -> VERIFIED -> FINALIZED -> agreement id
  Pull          REQUESTED -> STARTED. A GET through the consumer's dataplane
                (with its listener token) must return the factory's robots,
                while the same factory URL without a token returns 401:
                together that proves the provider fetched the token itself
                and the consumer never saw it.
  Lifecycle     SUSPENDED -> STARTED -> COMPLETED
  Push          a second transfer on the same agreement, http+push, started
                by the provider on its own (bff-rpc): it subscribes to the
                factory and the robot events must reach a temporary HTTP
                endpoint this process listens on.
"""

from __future__ import annotations

import argparse
import json
import os
from typing import Any, Dict, List, Optional, Tuple

from eunomia.ext import Peer, exchange, http, log

from . import publish
from .factory import Factory


def add_arguments(p: argparse.ArgumentParser) -> None:
    p.add_argument("--dataset", help="substring of the dataset title (default: the demo factory dataset)")
    p.add_argument("--list-datasets", action="store_true", help="list the provider's catalog and exit")
    p.add_argument("--keep-open", action="store_true", help="leave the pull transfer STARTED")
    p.add_argument("--no-suspend", action="store_true", help="skip the suspend/resume leg")
    p.add_argument("--no-data-pull", action="store_true", help="skip the data pull through the proxy")
    p.add_argument("--no-push", action="store_true", help="skip the push transfer")
    p.add_argument("-v", "--verbose", action="store_true", help="dump every request and response")


def session(consumer: Peer, provider: Peer) -> exchange.Session:
    return exchange.Session(consumer, provider, empty_hint=f"eunomia demo publish {provider.name}")


def choose(s: exchange.Session, datasets: List[Dict[str, Any]], dataset: Optional[str]) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """The dataset to negotiate (the factory's by default) and the offer to send."""
    chosen = exchange.pick_dataset(datasets, dataset or publish.title(), dataset is None)
    target = chosen["@id"]
    policies = chosen["hasPolicy"] if isinstance(chosen["hasPolicy"], list) else [chosen["hasPolicy"]]
    policy = policies[0]
    log.info(f"Dataset  : {exchange.title(chosen)}")
    log.info(f"Target   : {target}")
    log.info(f"Policy   : {policy['@id']}")
    log.info(f"Provider : {s.provider_dsp}")
    log.info(f"Formats  : {', '.join(exchange.formats(chosen)) or 'none advertised'}")
    return chosen, exchange.offer(policy, target, s.provider_did)


def describe(event: Any) -> str:
    if isinstance(event, dict) and "item_type" in event:
        value = event.get("last_value")
        value = f"{value:.2f}" if isinstance(value, (int, float)) else value
        return f"{event['item_type']} = {value}  ({event.get('last_measured_at')})"
    return json.dumps(event, ensure_ascii=False)[:200]


def check_pull(address: Dict[str, Any], factory: Factory, provider: str) -> None:
    log.step("Step 5 · Pulling the robots through the dataplane")
    log.info(f"GET {address['url']}")
    r = http.request("GET", address["url"], headers=address["headers"], timeout=90)
    if not r.ok:
        raise log.fail(
            f"Dataplane proxy -> HTTP {r.status}\n{r.text[:800]}\n"
            f"{provider} could not fetch from the factory. Look at: eunomia logs {provider}  and  eunomia logs demo"
        )
    data = r.json()
    # The factory answers with a JSON array; an object here is an error
    # envelope forwarded by the proxy.
    if not isinstance(data, list):
        raise log.fail(f"Expected the factory's robot list (a JSON array), got:\n{r.text[:800]}")
    if not data:
        raise log.fail("The factory returned an empty robot list through the proxy")
    first = data[0] if isinstance(data[0], dict) else {}
    log.ok(f"Dataplane proxy -> HTTP {r.status}, {len(data)} robot(s), {len(r.body)} bytes")
    if first:
        log.info(f"      first robot: {first.get('name')} ({first.get('model')}, {first.get('line')})")

    # The positive half proves the proxy forwards. The negative half proves
    # the token was added by the provider: the same upstream refuses us.
    direct = f"{factory.static_api}/robots/"
    status = http.request("GET", direct, timeout=30).status
    if status != 401:
        raise log.fail(
            f"GET {direct} without a token -> HTTP {status}, expected 401. "
            "The factory is open, so the proxy pull proves nothing about the provider's token."
        )
    log.ok(f"      {direct} without a token -> 401: the provider added the token")


def run(consumer: Peer, provider: Peer, factory: Factory, args: argparse.Namespace) -> int:
    exchange.verbose(args.verbose)
    s = session(consumer, provider)
    datasets = s.discover()

    if args.list_datasets:
        for d in datasets:
            print(f"{d['@id']}\t{len(d.get('hasPolicy') or [])} policy(ies)\t{exchange.title(d)}")
        return 0

    chosen, the_offer = choose(s, datasets, args.dataset)
    title = exchange.title(chosen)
    formats = exchange.formats(chosen)
    agreement = s.negotiate(the_offer)

    # -- Step 4 · Pull transfer -----------------------------------------------
    log.step("Step 4 · Pull transfer")
    pull = s.request_transfer(agreement, exchange.PULL)
    s.start(pull)
    address = s.pull_address(pull)
    log.info(f"      dataplane: {address['url']}")

    # -- Step 5 · Data --------------------------------------------------------
    if args.no_data_pull:
        log.info("Skipping the data pull (--no-data-pull)")
    else:
        check_pull(address, factory, provider.name)

    # -- Step 6 · Lifecycle ---------------------------------------------------
    if not args.no_suspend:
        log.step("Step 6 · Suspend and resume")
        s.suspend_resume(pull)
    else:
        log.info("Skipping the suspend/resume leg (--no-suspend)")

    if args.keep_open:
        log.step("Pull transfer left open (--keep-open)")
        log.ok(f"Dataplane: {address['url']}\n  {address['headers']['Authorization']}")
    else:
        s.complete(pull)

    # -- Step 7 · Push transfer -----------------------------------------------
    pushed = None
    if args.no_push:
        log.info("Skipping the push transfer (--no-push)")
    elif exchange.PUSH not in formats:
        log.info("The dataset offers no http+push distribution, so there is no push leg")
    else:
        log.step("Step 7 · Push transfer: robot events to a local endpoint")
        with exchange.EventSink(exchange.sink_port()) as sink:
            log.info(f"Listening on :{sink.port}, the consumer pushes to {sink.docker_url}")
            push = s.request_transfer(agreement, exchange.PUSH, sink.data_address, auto_start=True)
            s.wait_started(push)
            pushed = sink.wait(timeout=float(os.environ.get("EUNOMIA_PUSH_TIMEOUT", "30")))
            s.complete(push)
        if pushed is None:
            raise log.fail(
                f"No event reached :{sink.port} within the timeout. {provider.name} subscribes to the factory and\n"
                f"forwards each event to {consumer.name}, which POSTs it to the endpoint. Look at:\n"
                f"  eunomia logs demo   eunomia logs {provider.name}   eunomia logs {consumer.name}\n"
                "On Linux, the firewall may block containers from reaching the host (allow docker0)."
            )
        log.ok(f"  event received: {describe(pushed)}")

    log.step("=" * 60)
    log.ok(
        "END-TO-END TEST PASSED\n"
        f"  Consumer   : {consumer.name}\n"
        f"  Provider   : {provider.name}\n"
        f"  Dataset    : {title}\n"
        f"  Agreement  : {agreement}\n"
        f"  Pull       : {pull.consumer_pid} / {pull.provider_pid}"
        + (f"\n  Dataplane  : {address['url']}" if args.keep_open else "")
        + (f"\n  Push event : {describe(pushed)}" if pushed is not None else "")
    )
    log.step("=" * 60)
    return 0
