#!/bin/sh
# Create the local cluster: kind + Calico + Envoy Gateway + metrics-server. Idempotent.
set -eu
DIR=$(cd "$(dirname "$0")" && pwd)
# Participants answer at <name>.$DOMAIN; *.localtest.me is public DNS for 127.0.0.1.
DOMAIN=${DOMAIN:-eunomia.localtest.me}
CALICO_VERSION=v3.33.1
ENVOY_GATEWAY_VERSION=v1.10.0
METRICS_SERVER_VERSION=v0.9.1

if ! kind get clusters 2>/dev/null | grep -qx eunomia; then
    kind create cluster --config "$DIR/cluster.yaml"
fi
kubectl config use-context kind-eunomia >/dev/null

echo "Calico (NetworkPolicies)..."
kubectl apply --server-side -f "https://raw.githubusercontent.com/projectcalico/calico/$CALICO_VERSION/manifests/calico.yaml" >/dev/null
kubectl -n kube-system rollout status ds/calico-node --timeout=300s >/dev/null
kubectl wait --for=condition=Ready node --all --timeout=120s >/dev/null

echo "Envoy Gateway (Gateway API)..."
helm upgrade --install eg oci://docker.io/envoyproxy/gateway-helm --version "$ENVOY_GATEWAY_VERSION" \
    -n envoy-gateway-system --create-namespace --wait --timeout 5m >/dev/null
helm upgrade --install eunomia-gateway "$DIR/../helm/eunomia-gateway" -n eunomia-gateway --create-namespace \
    --set domain="$DOMAIN" >/dev/null   # NodePort 30080 = port 80 of this machine (cluster.yaml)
kubectl -n eunomia-gateway wait --for=condition=Programmed gateway/eunomia --timeout=180s >/dev/null

DOMAIN="$DOMAIN" "$DIR/coredns-rewrite.sh"

echo "metrics-server (CPU metrics for the data plane's HPA)..."
kubectl apply -f "https://github.com/kubernetes-sigs/metrics-server/releases/download/$METRICS_SERVER_VERSION/components.yaml" >/dev/null
# kind's kubelets serve self-signed certificates.
kubectl -n kube-system get deploy metrics-server -o jsonpath='{.spec.template.spec.containers[0].args}' | grep -q kubelet-insecure-tls ||
    kubectl -n kube-system patch deploy metrics-server --type=json \
        -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]' >/dev/null
kubectl -n kube-system rollout status deploy/metrics-server --timeout=180s >/dev/null
echo "Ready: http://<participant>.$DOMAIN"
