#!/usr/bin/env python3
"""Onboard agents running in Kubernetes with an authority, and log them in.

The same steps as `eunomia onboard` and `eunomia login` (cli/eunomia/commands/
onboard.py, imported as is): link wallets, DataSpaceParticipant credential,
Gaia-X credentials, then a GNAP login between every pair of agents.

    deploy/scripts/onboard.py --authority authority provider consumer

Every participant has one URL, http://<name>.<domain>, the same from this
machine (port 80 -> the Gateway) and from inside the cluster (CoreDNS sends
*.<domain> to the Gateway), so the CLI's two URLs per peer are equal here.
"""

from __future__ import annotations

import argparse
import itertools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "cli"))

from eunomia.commands import onboard  # noqa: E402
from eunomia.commands.onboard import Peer  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("agents", nargs="+", help="agent names (their Helm release names)")
    parser.add_argument("--authority", default="authority")
    parser.add_argument("--domain", default="eunomia.localtest.me")
    parser.add_argument("--protocol", default="http")
    parser.add_argument("--no-gaia", action="store_true", help="the authority is not an EcoAuthority")
    parser.add_argument("--no-login", action="store_true", help="skip the GNAP login between agents")
    args = parser.parse_args()

    def peer(name: str) -> Peer:
        url = f"{args.protocol}://{name}.{args.domain}"
        return Peer(name, url, url)

    authority = peer(args.authority)
    agents = [peer(a) for a in args.agents]
    for agent in agents:
        onboard.onboard_agent(agent, authority, with_gaia=not args.no_gaia)
    if not args.no_login:
        for a, b in itertools.combinations(agents, 2):
            onboard.login(a, b)


if __name__ == "__main__":
    main()
