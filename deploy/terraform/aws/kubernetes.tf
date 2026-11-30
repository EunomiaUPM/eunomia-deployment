# What runs inside the cluster before any participant: storage, the Gateway,
# DNS and certificates. The same eunomia-gateway chart as on kind, exposed
# through an AWS Network Load Balancer instead of a NodePort.

provider "kubernetes" {
  host                   = module.eks.cluster_endpoint
  cluster_ca_certificate = base64decode(module.eks.cluster_certificate_authority_data)
  exec {
    api_version = "client.authentication.k8s.io/v1beta1"
    command     = "aws"
    args        = ["eks", "get-token", "--cluster-name", module.eks.cluster_name, "--region", var.region]
  }
}

provider "helm" {
  kubernetes = {
    host                   = module.eks.cluster_endpoint
    cluster_ca_certificate = base64decode(module.eks.cluster_certificate_authority_data)
    exec = {
      api_version = "client.authentication.k8s.io/v1beta1"
      command     = "aws"
      args        = ["eks", "get-token", "--cluster-name", module.eks.cluster_name, "--region", var.region]
    }
  }
}

# The charts' Postgres, Redis and wallet volumes: encrypted gp3, the default class.
resource "kubernetes_storage_class_v1" "gp3" {
  metadata {
    name        = "gp3"
    annotations = { "storageclass.kubernetes.io/is-default-class" = "true" }
  }
  storage_provisioner    = "ebs.csi.aws.com"
  volume_binding_mode    = "WaitForFirstConsumer"
  allow_volume_expansion = true
  reclaim_policy         = "Retain" # a participant's identity and data outlive its namespace
  parameters = {
    type      = "gp3"
    encrypted = "true"
  }

  depends_on = [module.eks]
}

resource "helm_release" "envoy_gateway" {
  name             = "eg"
  repository       = "oci://docker.io/envoyproxy"
  chart            = "gateway-helm"
  version          = var.envoy_gateway_version
  namespace        = "envoy-gateway-system"
  create_namespace = true
  wait             = true

  depends_on = [module.eks]
}

resource "helm_release" "cert_manager" {
  count = local.tls ? 1 : 0

  name             = "cert-manager"
  repository       = "https://charts.jetstack.io"
  chart            = "cert-manager"
  version          = var.cert_manager_version
  namespace        = "cert-manager"
  create_namespace = true
  wait             = true

  values = [yamlencode({
    crds           = { enabled = true }
    serviceAccount = { name = "cert-manager" }
    # Check the DNS-01 records against public DNS: the cluster's CoreDNS
    # rewrites every name under the domain to the Gateway.
    extraArgs = ["--dns01-recursive-nameservers-only", "--dns01-recursive-nameservers=1.1.1.1:53,8.8.8.8:53"]
  })]

  depends_on = [module.cert_manager_identity]
}

resource "helm_release" "external_dns" {
  count = local.dns ? 1 : 0

  name             = "external-dns"
  repository       = "https://kubernetes-sigs.github.io/external-dns/"
  chart            = "external-dns"
  version          = var.external_dns_version
  namespace        = "external-dns"
  create_namespace = true

  # Every participant's HTTPRoute hostname becomes a Route 53 record
  # pointing at the Gateway's load balancer.
  values = [yamlencode({
    provider       = { name = "aws" }
    env            = [{ name = "AWS_DEFAULT_REGION", value = var.region }]
    sources        = ["gateway-httproute"]
    domainFilters  = [var.domain]
    policy         = "sync"
    registry       = "txt"
    txtOwnerId     = local.cluster_name
    serviceAccount = { name = "external-dns" }
  })]

  depends_on = [module.external_dns_identity, helm_release.envoy_gateway]
}

resource "helm_release" "gateway" {
  name             = "eunomia-gateway"
  chart            = "${path.module}/../../helm/eunomia-gateway"
  namespace        = "eunomia-gateway"
  create_namespace = true

  values = [yamlencode({
    domain = var.domain
    service = {
      type = "LoadBalancer"
      annotations = {
        "service.beta.kubernetes.io/aws-load-balancer-type"   = "nlb"
        "service.beta.kubernetes.io/aws-load-balancer-scheme" = "internet-facing"
      }
    }
    envoy = { replicas = 2 }
    tls   = { enabled = local.tls }
    certManager = {
      issuer = local.tls ? "letsencrypt" : ""
      letsEncrypt = {
        create  = local.tls
        email   = var.acme_email
        route53 = { region = var.region, hostedZoneID = var.route53_zone_id }
      }
    }
  })]

  depends_on = [helm_release.envoy_gateway, helm_release.cert_manager]

  lifecycle {
    precondition {
      condition     = !local.tls || var.acme_email != ""
      error_message = "tls needs acme_email (Let's Encrypt account contact)."
    }
  }
}
