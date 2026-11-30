"""A whole data space on Kubernetes, from one file: `eunomia cloud up`.

The file (deploy/dataspace.yaml is the example) names the participants and
where they run; this module does what deploy/README.md lists by hand:

  up       the cluster (target kind: deploy/kind/up.sh), an identity Secret
           and a Helm release per participant (deploy/helm/*), every one
           answering on its public URL, then onboarding and GNAP logins
           (commands/onboard.py, the same steps as `eunomia onboard`)
  status   the releases, their pods and URLs
  test     an exchange through the data plane (cloud_test.py)
  down     uninstall everything the file names, data included

Image tags come from versions.env, as for the compose instances. One
participant per namespace, named after it. kubectl and helm must be on PATH
(and kind for target kind); PyYAML reads the file (pip install pyyaml).
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import http, log, settings
from . import onboard
from .onboard import Peer

DEPLOY_DIR = settings.REPO_ROOT / "deploy"
DEFAULT_FILE = DEPLOY_DIR / "dataspace.yaml"
CHARTS = {"authority": DEPLOY_DIR / "helm" / "eunomia-authority", "agent": DEPLOY_DIR / "helm" / "eunomia-agent"}
TARGETS = ("kind", "context")
ROLES = ("eco", "dataspace")


@dataclass
class Participant:
    name: str
    kind: str  # agent | authority
    role: str = ""
    values: Dict[str, Any] = field(default_factory=dict)


@dataclass
class Dataspace:
    name: str
    target: str
    context: Optional[str]
    domain: str
    protocol: str
    authority: Participant
    agents: List[Participant]
    onboard: bool = True
    login: bool = True
    sample_backend: Optional[str] = None  # the agent whose data plane may read it

    @property
    def participants(self) -> List[Participant]:
        return [self.authority, *self.agents]

    def peer(self, p: Participant) -> Peer:
        url = f"{self.protocol}://{p.name}.{self.domain}"
        return Peer(p.name, url, url)


# ---------------------------------------------------------------------------
# The file
# ---------------------------------------------------------------------------


def _yaml(path: Path) -> Dict[str, Any]:
    try:
        import yaml  # type: ignore
    except ImportError:
        raise log.fail("`eunomia cloud` reads YAML: pip install pyyaml  (or pip install -e '.[cloud]')")
    if not path.is_file():
        raise log.fail(f"No data space file at {path}. Start from deploy/dataspace.yaml.")
    data = yaml.safe_load(path.read_text()) or {}
    if not isinstance(data, dict):
        raise log.fail(f"{path}: expected a mapping at the top level")
    return data


def _name(value: Any, where: str) -> str:
    name = str(value or "").strip()
    # A Helm release, a namespace and a DNS label at once.
    if not name or len(name) > 40 or not all(c.isalnum() and c.islower() or c.isdigit() or c == "-" for c in name) or name[0] == "-" or name[-1] == "-":
        raise log.fail(f"{where}: {value!r} is not a valid name (lowercase letters, digits and '-', up to 40)")
    return name


def parse(data: Dict[str, Any]) -> Dataspace:
    target = data.get("target", "kind")
    if target not in TARGETS:
        raise log.fail(f"target: {target!r}, expected one of {', '.join(TARGETS)}")
    auth = data.get("authority") or {}
    if not isinstance(auth, dict):
        raise log.fail("authority: expected a mapping with a name")
    role = auth.get("role", "eco")
    if role not in ROLES:
        raise log.fail(f"authority.role: {role!r}, expected one of {', '.join(ROLES)}")
    authority = Participant(_name(auth.get("name", "authority"), "authority.name"), "authority", role, auth.get("values") or {})
    agents = []
    for i, a in enumerate(data.get("agents") or []):
        a = a if isinstance(a, dict) else {"name": a}
        agents.append(Participant(_name(a.get("name"), f"agents[{i}].name"), "agent", values=a.get("values") or {}))
    if not agents:
        raise log.fail("agents: name at least one agent")
    names = [p.name for p in [authority, *agents]]
    if len(set(names)) != len(names):
        raise log.fail(f"Participant names must be unique: {', '.join(names)}")
    backend = data.get("sampleBackend")
    if backend is True:
        backend = agents[0].name
    if backend and backend not in [a.name for a in agents]:
        raise log.fail(f"sampleBackend: {backend!r} is not one of the agents")
    return Dataspace(
        name=str(data.get("name") or "eunomia"),
        target=target,
        context=data.get("context") or None,
        domain=str(data.get("domain") or "eunomia.localtest.me"),
        protocol=str(data.get("protocol") or "http"),
        authority=authority,
        agents=agents,
        onboard=bool(data.get("onboard", True)),
        login=bool(data.get("login", True)),
        sample_backend=backend or None,
    )


def load(path: Optional[str]) -> Dataspace:
    return parse(_yaml(Path(path) if path else DEFAULT_FILE))


# ---------------------------------------------------------------------------
# Helm values
# ---------------------------------------------------------------------------


def _merge(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for key, value in extra.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def values(ds: Dataspace, p: Participant, versions: Dict[str, str]) -> Dict[str, Any]:
    """The chart values of a participant: versions.env pins, its URL, then the file's own values."""
    fafnir = {"repository": versions.get("FAFNIR_IMAGE"), "tag": versions.get("FAFNIR_TAG")}
    if p.kind == "authority":
        own = {"repository": versions.get("HEIMDALL_IMAGE"), "tag": versions.get("HEIMDALL_TAG")}
        base: Dict[str, Any] = {"role": p.role, "image": {"heimdall": own, "fafnir": fafnir}}
    else:
        own = {"repository": versions.get("EUNOMIA_IMAGE"), "tag": versions.get("EUNOMIA_TAG")}
        base = {"image": {"agent": own, "fafnir": fafnir}}
    # Unset pins keep the chart's defaults.
    base["image"] = {k: {kk: vv for kk, vv in v.items() if vv} for k, v in base["image"].items()}
    base["route"] = {"domain": ds.domain}
    base["publicUrl"] = {"protocol": ds.protocol}
    return _merge(base, p.values)


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------


def _require_tools(ds: Dataspace) -> None:
    needed = ["kubectl", "helm"] + (["kind", "docker"] if ds.target == "kind" else [])
    missing = [t for t in needed if not shutil.which(t)]
    if missing:
        raise log.fail(f"`eunomia cloud` needs {', '.join(missing)} on PATH (see deploy/README.md)")


def _run(cmd: List[str], check: bool = True, capture: bool = True, quiet_errors: bool = False) -> str:
    r = subprocess.run(cmd, capture_output=capture, text=True)
    if check and r.returncode != 0:
        if not quiet_errors:
            log.warn(f"{' '.join(cmd)} -> exit {r.returncode}\n{(r.stderr or '').strip()[-1500:]}")
        raise log.fail(f"Command failed: {' '.join(cmd[:4])} ...")
    return r.stdout if capture else ""


def kubectl(*args: str, check: bool = True) -> str:
    return _run(["kubectl", *args], check=check)


def _context(ds: Dataspace) -> None:
    if ds.context:
        kubectl("config", "use-context", ds.context)
    elif ds.target == "kind":
        kubectl("config", "use-context", "kind-eunomia")
    log.info(f"Kubernetes context: {kubectl('config', 'current-context').strip()}")


# ---------------------------------------------------------------------------
# up
# ---------------------------------------------------------------------------


def _identity(p: Participant) -> List[str]:
    """Create the participant's identity Secret if missing; the Helm flags that must match it."""
    out = _run([str(DEPLOY_DIR / "scripts" / "new-identity.sh"), p.name, p.name])
    return out.split()


def _install(ds: Dataspace, p: Participant, versions: Dict[str, str]) -> None:
    flags = _identity(p)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        # JSON is YAML: Helm reads it as a values file.
        json.dump(values(ds, p, versions), f)
        values_file = f.name
    try:
        _run(
            ["helm", "upgrade", "--install", p.name, str(CHARTS[p.kind]), "-n", p.name, "--create-namespace",
             "-f", values_file, *(flags if p.kind == "agent" else [])]
        )
    finally:
        Path(values_file).unlink(missing_ok=True)
    log.ok(f"  {p.kind:<9} {p.name:<12} installed ({ds.peer(p).url})")


def _wait_ready(ds: Dataspace, timeout: float = 600) -> None:
    """Every participant answers on its public URL: pods, Gateway route and DNS all work."""
    log.step("Waiting for every participant to answer on its URL")
    pending = {p.name: ds.peer(p) for p in ds.participants}
    deadline = time.monotonic() + timeout
    while pending and time.monotonic() < deadline:
        for name, peer in list(pending.items()):
            try:
                ok = http.request("GET", f"{peer.url}/.well-known/did.json", timeout=5).ok
            except Exception:
                ok = False
            if ok:
                log.ok(f"  {name:<12} {peer.url}")
                del pending[name]
        if pending:
            time.sleep(5)
    if pending:
        raise log.fail(
            f"Not answering after {int(timeout)}s: {', '.join(pending)}.\n"
            f"Look at: kubectl get pods -n <name>   and   eunomia cloud status"
        )


def _sample_backend(ds: Dataspace) -> None:
    manifest = (DEPLOY_DIR / "kind" / "sample-backend.yaml").read_text()
    # Only the chosen agent's data plane may read it.
    manifest = manifest.replace("kubernetes.io/metadata.name: provider}", f"kubernetes.io/metadata.name: {ds.sample_backend}}}")
    manifest = manifest.replace("name: sensors-provider", f"name: sensors-{ds.sample_backend}")
    subprocess.run(["kubectl", "apply", "-f", "-"], input=manifest, text=True, capture_output=True, check=True)
    log.ok(f"  sample backend: http://sensors.backends.svc.cluster.local:8080/readings (read by {ds.sample_backend}'s data plane)")


def up(path: Optional[str]) -> int:
    ds = load(path)
    _require_tools(ds)
    versions = settings.versions()
    log.step(f"Data space {ds.name!r}: 1 authority, {len(ds.agents)} agent(s), target {ds.target}, *.{ds.domain}")
    if ds.target == "kind":
        log.info("Cluster: deploy/kind/up.sh (kind + Calico + Envoy Gateway + metrics-server)")
        r = subprocess.run([str(DEPLOY_DIR / "kind" / "up.sh")], env={**os.environ, "DOMAIN": ds.domain})
        if r.returncode != 0:
            raise log.fail("deploy/kind/up.sh failed: see its output above")
    _context(ds)

    log.step("Installing the participants")
    for p in ds.participants:
        _install(ds, p, versions)
    if ds.sample_backend:
        _sample_backend(ds)
    _wait_ready(ds)

    if ds.onboard:
        authority = ds.peer(ds.authority)
        for a in ds.agents:
            onboard.onboard_agent(ds.peer(a), authority, with_gaia=ds.authority.role == "eco")
        if ds.login:
            for a, b in itertools.combinations(ds.agents, 2):
                onboard.login(ds.peer(a), ds.peer(b))
    _summary(ds)
    return 0


def _summary(ds: Dataspace) -> None:
    log.step(f"Data space {ds.name!r} is up")
    for p in ds.participants:
        url = ds.peer(p).url
        console = f"{url}/admin/" if p.kind == "authority" else f"{url}/admin"
        print(f"  {p.kind:<9} {p.name:<12} {url:<45} console {console}", flush=True)
    if len(ds.agents) >= 2:
        log.info(f"\nTry an exchange: eunomia cloud test --provider {ds.agents[0].name} --consumer {ds.agents[1].name}")


# ---------------------------------------------------------------------------
# status, down
# ---------------------------------------------------------------------------


def status(path: Optional[str]) -> int:
    ds = load(path)
    _require_tools(ds)
    _context(ds)
    for p in ds.participants:
        release = kubectl("-n", p.name, "get", "deploy,sts", "--no-headers", "-o",
                          "custom-columns=NAME:.metadata.name,READY:.status.readyReplicas,WANT:.spec.replicas", check=False)
        try:
            up_ = http.request("GET", f"{ds.peer(p).url}/.well-known/did.json", timeout=5).ok
        except Exception:
            up_ = False
        log.step(f"{p.kind} {p.name}  {ds.peer(p).url}  {'answering' if up_ else 'NOT answering'}")
        for line in release.strip().splitlines() or ["  (not installed)"]:
            name, ready, want = (line.split() + ["", "", ""])[:3]
            ready = "0" if ready in ("", "<none>") else ready
            print(f"  {name:<18} {ready}/{want}", flush=True)
        if p.kind == "agent":
            hpa = kubectl("-n", p.name, "get", "hpa", "agent-dataplane", "-o",
                          "jsonpath={.status.currentReplicas} replicas (min {.spec.minReplicas}, max {.spec.maxReplicas})", check=False)
            if hpa.strip():
                print(f"  data plane HPA     {hpa.strip()}", flush=True)
    return 0


def down(path: Optional[str], yes: bool) -> int:
    ds = load(path)
    _require_tools(ds)
    _context(ds)
    names = [p.name for p in ds.participants]
    if not yes:
        log.info(f"This removes {', '.join(names)}: releases, namespaces, databases, wallets and identities.")
        if input("Type 'yes' to go on: ").strip() != "yes":
            raise log.fail("Nothing removed.")
    for name in names:
        _run(["helm", "uninstall", name, "-n", name], check=False)
        # The namespace takes the volumes (PVCs kept by helm.sh/resource-policy) and the identity.
        kubectl("delete", "namespace", name, "--ignore-not-found", "--wait=false", check=False)
        log.ok(f"  removed {name}")
    if ds.sample_backend:
        # The backend may serve other data spaces: only this one's access goes.
        kubectl("-n", "backends", "delete", "networkpolicy", f"sensors-{ds.sample_backend}", "--ignore-not-found", check=False)
    log.info("The cluster itself stays; for kind: kind delete cluster --name eunomia")
    return 0
