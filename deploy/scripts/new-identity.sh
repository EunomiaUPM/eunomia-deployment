#!/bin/sh
# Create the identity Secret of a participant in Kubernetes: a fresh RSA key
# pair and a self-signed certificate, the same files `eunomia agent add` and
# `eunomia authority add` write to instances/<name>/vault/secrets/.
#
#   deploy/scripts/new-identity.sh <namespace> <name>
#
# It prints the Helm flags of the agent chart that must match the certificate:
#   helm install provider deploy/helm/eunomia-agent -n provider \
#     $(deploy/scripts/new-identity.sh provider provider)
#
# The certificate subject carries the legal name and VAT number that the CLI
# derives from <name> (cli/eunomia/commands/instances.py: identity()), so an
# agent's Gaia-X legal credential matches its config. The Secret is left
# alone if it already exists: the identity of a participant must not change.
set -eu

NS=${1:?usage: new-identity.sh <namespace> <name>}
NAME=${2:?usage: new-identity.sh <namespace> <name>}
SECRET=${SECRET:-identity}
ROOT=$(cd "$(dirname "$0")/../.." && pwd)

IDENTITY=$(PYTHONPATH="$ROOT/cli" python3 -c '
import sys
from eunomia.commands.instances import identity
print(*identity(sys.argv[1]))
' "$NAME")
LEGAL=${IDENTITY% *}
VAT=${IDENTITY#* }
SUBJECT="/CN=$LEGAL.local/O=$LEGAL/C=ES/organizationIdentifier=$VAT"
# What the agent chart needs to match the certificate (the authority ignores it).
VALUES="--set identity.legalName=$LEGAL --set identity.vat=$VAT"

if kubectl -n "$NS" get secret "$SECRET" >/dev/null 2>&1; then
    echo "Secret $NS/$SECRET already exists, keeping it." >&2
    echo "$VALUES"
    exit 0
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
    -keyout "$TMP/private_key.pem.example" -out "$TMP/cert.pem.example" \
    -subj "$SUBJECT" -addext basicConstraints=critical,CA:TRUE 2>/dev/null
openssl pkey -in "$TMP/private_key.pem.example" -pubout -out "$TMP/public_key.pem.example"

kubectl get namespace "$NS" >/dev/null 2>&1 || kubectl create namespace "$NS" >/dev/null
kubectl -n "$NS" create secret generic "$SECRET" \
    --from-file="$TMP/private_key.pem.example" \
    --from-file="$TMP/public_key.pem.example" \
    --from-file="$TMP/cert.pem.example" >&2
echo "Identity of $NAME: $SUBJECT" >&2
echo "$VALUES"
