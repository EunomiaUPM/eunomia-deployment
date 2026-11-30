#!/bin/sh
# Inside the cluster, <name>.eunomia.localtest.me resolves to the Gateway, as
# it does for the browser (*.localtest.me is public DNS for 127.0.0.1, and
# port 80 of this machine is the Gateway). So every participant has one URL,
# the same from inside and outside the cluster.
#
# Not *.localhost: Fafnir (is_docker: true, as in compose) rewrites
# "localhost" and "127.0.0.1" in every URL it calls into host.docker.internal.
set -eu
DOMAIN=${DOMAIN:-eunomia.localtest.me}
TARGET=eunomia-gateway.envoy-gateway-system.svc.cluster.local
RULE="rewrite name regex (.+)[.]$(echo "$DOMAIN" | sed 's/\./[.]/g') $TARGET answer auto"
COREFILE=$(kubectl -n kube-system get configmap coredns -o jsonpath='{.data.Corefile}')
case "$COREFILE" in *"$RULE"*) echo "CoreDNS: already set"; exit 0 ;; esac
NEW=$(printf '%s\n' "$COREFILE" | grep -v "$TARGET" | awk -v rule="$RULE" '{print} /^[ \t]*ready$/ {match($0,/^[ \t]*/); print substr($0,1,RLENGTH) rule}')
kubectl -n kube-system create configmap coredns --from-literal=Corefile="$NEW" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl -n kube-system rollout restart deploy/coredns >/dev/null
kubectl -n kube-system rollout status deploy/coredns --timeout=120s >/dev/null
echo "CoreDNS: *.$DOMAIN -> Gateway"
