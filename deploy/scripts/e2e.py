#!/usr/bin/env python3
"""End-to-end exchange between two agents in Kubernetes, through both planes.

    deploy/scripts/e2e.py --provider provider --consumer consumer [--chaos]

  Publish      the sample backend (deploy/kind/sample-backend.yaml) in the
               provider's catalog: dataset, HTTP pull distribution, the
               policy template of static/policy_templates, a NO_AUTH pull
               connector. Skipped when already there.
  Negotiate    the 8 DSP states, REQUESTED -> FINALIZED (exchange.Session,
               the CLI's own, as `eunomia demo test` uses it).
  Transfer     HTTP pull: REQUESTED -> STARTED, then GETs on the provider's
               /dataplane/proxy/<id>, which the Gateway sends to the data
               plane pods; prints which pod served each one.
  --chaos      while the transfer is open, scale the provider's control
               plane to 0 and keep pulling: the data plane serves on its own.
  --load N     N seconds of concurrent pulls; the data plane's HPA adds pods.
  Complete     COMPLETED.

The provider pulls from the backend itself; the consumer only ever talks to
the provider's public URL.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "cli"))

from eunomia import catalog, exchange, http, log  # noqa: E402
from eunomia.commands.onboard import Peer  # noqa: E402

TITLE = "Air quality sensors (sample backend)"
BACKEND = "http://sensors.backends.svc.cluster.local:8080/readings"
# The ODRL template every agent loads at boot from static/policy_templates/.
POLICY_TEMPLATE = ROOT / "extensions" / "demo" / "payloads" / "04-policy-template-instantiate.json"

PULL_TEMPLATE_NO_AUTH = {
    "authentication": {"type": "NO_AUTH"},
    "interaction": {
        "mode": "PULL",
        "dataAccess": {
            "protocol": "HTTP",
            "urlTemplate": "{{__ACCESS_URL__}}",
            "method": "{{__ACCESS_METHODS__}}",
            "headers": "{{__ACCESS_HEADERS__}}",
        },
    },
    "parameters": [
        {"paramType": "STRING", "name": "ACCESS_URL", "title": "URL", "required": True},
        {"paramType": "VEC<STRING>", "name": "ACCESS_METHODS", "title": "Methods", "required": True},
        {"paramType": "MAP<STRING,STRING>", "name": "ACCESS_HEADERS", "title": "Headers", "required": True},
    ],
}


def publish(provider: Peer) -> None:
    cat = catalog.Catalog(provider.url)
    log.step(f"Publishing the sample backend in the catalog of {provider.name}")
    if any(d.get("dctTitle") == TITLE for d in cat.datasets()):
        log.ok("Already published")
        return
    dataset_id = cat.post(
        "/catalog-agent/datasets",
        {
            "dctTitle": TITLE,
            "dctDescription": "Air quality readings (PM2.5, NO2) of four city sensors, as a JSON array.",
            "catalogId": cat.main_catalog_id(),
        },
    )["id"]
    log.ok(f"  dataset      {dataset_id}")
    dist_id = cat.post(
        "/catalog-agent/distributions",
        {
            "dctTitle": "Air quality sensors - HTTP Pull",
            "dctDescription": "GET: the latest reading of every sensor.",
            "dcatAccessService": cat.main_data_service_id(),
            "datasetId": dataset_id,
            "dctFormats": "HTTP_PULL",
        },
    )["id"]
    log.ok(f"  distribution {dist_id}")
    policy = json.loads(POLICY_TEMPLATE.read_text())
    policy["entityId"] = dataset_id
    cat.post("/catalog-agent/policy-templates/instantiate-odrl-offer", policy)
    log.ok("  policy       from template policy-1")
    tpl = cat.template(PULL_TEMPLATE_NO_AUTH)
    cat.post(
        "/connector/instances",
        {
            "templateName": tpl["name"],
            "templateVersion": tpl["version"],
            "distributionId": dist_id,
            "metadata": {"description": "HTTP pull, no auth, from the sample backend", "ownerId": "SAMPLE-BACKEND"},
            "dryRun": False,
            "parameters": {"ACCESS_URL": BACKEND, "ACCESS_METHODS": ["GET"], "ACCESS_HEADERS": {"Accept": "application/json"}},
        },
    )
    log.ok(f"  connector    NO_AUTH pull -> {BACKEND}")


def kubectl(*args: str) -> str:
    return subprocess.run(["kubectl", *args], capture_output=True, text=True).stdout


def dataplane_hits(namespace: str) -> Dict[str, int]:
    """How many /dataplane/proxy requests each data plane pod has logged."""
    # Pods that are not being deleted (an earlier rollout may still be ending).
    items = json.loads(kubectl("-n", namespace, "get", "pods", "-l", "app.kubernetes.io/name=agent-dataplane", "-o", "json") or "{}").get("items", [])
    pods = [i["metadata"]["name"] for i in items if not i["metadata"].get("deletionTimestamp")]
    return {p: kubectl("-n", namespace, "logs", p, "-c", "agent").count("GET /dataplane/proxy/") for p in pods}


def pull(url: str, times: int, label: str) -> None:
    for i in range(times):
        r = http.request("GET", url, timeout=30)
        data = r.json() if r.ok else None
        if not isinstance(data, list) or not data:
            raise log.fail(f"{label}: GET {url} -> HTTP {r.status}\n{r.text[:600]}")
        log.ok(f"  {label} {i + 1}/{times}: HTTP {r.status}, {len(data)} readings, first {data[0].get('sensor')} pm25={data[0].get('pm25')}")


def chaos(provider: Peer, url: str) -> None:
    """Take the provider's control plane down (0 replicas) and keep pulling."""
    ns = provider.name
    replicas = kubectl("-n", ns, "get", "deploy", "agent", "-o", "jsonpath={.spec.replicas}").strip() or "1"
    log.step(f"Chaos · control plane of {provider.name} down (0 replicas) while the transfer is open")
    kubectl("-n", ns, "scale", "deploy/agent", "--replicas=0")
    kubectl("-n", ns, "wait", "--for=delete", "pod", "-l", "app.kubernetes.io/name=agent", "--timeout=120s")
    status = http.request("GET", f"{provider.url}/api/v1/readiness", timeout=10).status
    if status < 500:
        raise log.fail(f"The control plane still answers (HTTP {status}): the test would prove nothing")
    log.ok(f"  control plane API: HTTP {status}, no pod left")
    pull(url, 3, "pull with control plane down")
    log.info(f"  scaling the control plane back to {replicas}...")
    kubectl("-n", ns, "scale", "deploy/agent", f"--replicas={replicas}")
    kubectl("-n", ns, "rollout", "status", "deploy/agent", "--timeout=240s")
    log.ok(f"  control plane back: HTTP {http.request('GET', f'{provider.url}/api/v1/readiness', timeout=10).status}")


def load(provider: Peer, url: str, seconds: int, workers: int) -> None:
    """Hammer the data plane and watch its HorizontalPodAutoscaler react."""
    import threading
    import urllib.request

    ns = provider.name
    log.step(f"Load · {workers} concurrent pullers for {seconds}s on {provider.name}'s data plane")
    stop = time.monotonic() + seconds
    counts = {"ok": 0, "err": 0}
    lock = threading.Lock()

    def worker() -> None:
        while time.monotonic() < stop:
            try:
                with urllib.request.urlopen(url, timeout=30) as r:
                    r.read()
                    key = "ok" if r.status == 200 else "err"
            except Exception:
                key = "err"
            with lock:
                counts[key] += 1

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(workers)]
    for t in threads:
        t.start()
    while time.monotonic() < stop:
        time.sleep(15)
        hpa = kubectl("-n", ns, "get", "hpa", "agent-dataplane", "-o",
                      "jsonpath={.status.currentMetrics[0].resource.current.averageUtilization}% cpu, "
                      "{.status.currentReplicas} -> {.status.desiredReplicas} replicas").strip()
        log.info(f"  {int(stop - time.monotonic()):>4}s left · {counts['ok']} ok / {counts['err']} errors · HPA: {hpa}")
    for t in threads:
        t.join()
    log.ok(f"  {counts['ok']} pulls served, {counts['err']} errors")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--provider", default="provider")
    p.add_argument("--consumer", default="consumer")
    p.add_argument("--domain", default="eunomia.localtest.me")
    p.add_argument("--pulls", type=int, default=6)
    p.add_argument("--chaos", action="store_true", help="take the provider's control plane down mid-transfer")
    p.add_argument("--load", type=int, metavar="SECONDS", help="load the data plane for SECONDS and watch the HPA")
    p.add_argument("--workers", type=int, default=32, help="concurrent pullers for --load")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    exchange.verbose(args.verbose)

    def peer(name: str) -> Peer:
        url = f"http://{name}.{args.domain}"
        return Peer(name, url, url)

    provider, consumer = peer(args.provider), peer(args.consumer)
    publish(provider)

    s = exchange.Session(consumer, provider)
    datasets: List[dict] = s.discover()
    chosen = exchange.pick_dataset(datasets, TITLE, True)
    the_offer = exchange.offer(chosen["hasPolicy"][0], chosen["@id"])
    t0 = time.monotonic()
    agreement = s.negotiate(the_offer)
    log.info(f"  negotiation took {time.monotonic() - t0:.2f}s")

    log.step("Pull transfer")
    pids = s.request_transfer(agreement, "HTTP_PULL")
    url = exchange.dataplane_url(s.start(pids), provider)
    if not url:
        raise log.fail("The transfer started without a dataplane address")
    log.info(f"  dataplane URL: {url}")

    before = dataplane_hits(provider.name)
    log.step(f"Pulling {args.pulls} times through {provider.name}'s data plane")
    pull(url, args.pulls, "pull")
    after = dataplane_hits(provider.name)
    for pod in sorted(after):
        log.info(f"  {pod}: {after[pod] - before.get(pod, 0)} request(s)")

    if args.chaos:
        chaos(provider, url)
    if args.load:
        load(provider, url, args.load, args.workers)

    log.step("Completing the transfer")
    s.complete(pids)
    log.ok(f"\n{consumer.name} got the data of {provider.name} through its data plane, under agreement {agreement}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
