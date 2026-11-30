# The platform an EUNOMIA data space runs on, in AWS: a VPC, an EKS cluster
# with amd64 nodes, and the add-ons the charts expect (EBS volumes, network
# policies, metrics, a Gateway API entry point, DNS and certificates).
# The data space itself goes on top with `eunomia cloud up` (target: context).

provider "aws" {
  region = var.region
  default_tags {
    tags = var.tags
  }
}

data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  azs          = slice(data.aws_availability_zones.available.names, 0, 3)
  dns          = var.route53_zone_id != ""
  tls          = var.tls && local.dns
  zone_arns    = local.dns ? ["arn:aws:route53:::hostedzone/${var.route53_zone_id}"] : []
  cluster_name = var.name

  # As on kind (deploy/kind/coredns-rewrite.sh): inside the cluster every
  # participant's public name resolves straight to the Gateway's Service, so
  # agent-to-agent calls stay in the cluster instead of hairpinning through
  # the load balancer. EKS's default Corefile plus that one rewrite.
  domain_regex = replace(var.domain, ".", "[.]")
  corefile     = <<-EOT
    .:53 {
        errors
        health {
            lameduck 5s
        }
        ready
        rewrite name regex (.+)[.]${local.domain_regex} eunomia-gateway.envoy-gateway-system.svc.cluster.local answer auto
        kubernetes cluster.local in-addr.arpa ip6.arpa {
            pods insecure
            fallthrough in-addr.arpa ip6.arpa
        }
        prometheus :9153
        forward . /etc/resolv.conf
        cache 30
        loop
        reload
        loadbalance
    }
  EOT
}

module "vpc" {
  source  = "terraform-aws-modules/vpc/aws"
  version = "~> 6.0"

  name = var.name
  cidr = var.vpc_cidr
  azs  = local.azs

  private_subnets = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 4, i)]
  public_subnets  = [for i, _ in local.azs : cidrsubnet(var.vpc_cidr, 8, 48 + i)]

  enable_nat_gateway = true
  single_nat_gateway = true # one is enough for a data space node; one per AZ for HA

  # Where Kubernetes may place internet-facing and internal load balancers.
  public_subnet_tags  = { "kubernetes.io/role/elb" = 1 }
  private_subnet_tags = { "kubernetes.io/role/internal-elb" = 1 }
}

module "eks" {
  source  = "terraform-aws-modules/eks/aws"
  version = "~> 21.0"

  name               = local.cluster_name
  kubernetes_version = var.kubernetes_version

  endpoint_public_access                   = true
  enable_cluster_creator_admin_permissions = true

  vpc_id     = module.vpc.vpc_id
  subnet_ids = module.vpc.private_subnets

  addons = {
    eks-pod-identity-agent = { before_compute = true }
    vpc-cni = {
      before_compute = true
      # NetworkPolicies are what keep the Fafnir wallet (no authentication)
      # away from everything but the agent's control plane.
      configuration_values = jsonencode({ enableNetworkPolicy = "true" })
    }
    kube-proxy         = {}
    coredns            = { configuration_values = jsonencode({ corefile = local.corefile }) }
    aws-ebs-csi-driver = {}
    metrics-server     = {} # the data plane's HorizontalPodAutoscaler
  }

  eks_managed_node_groups = {
    default = {
      ami_type       = "AL2023_x86_64_STANDARD"
      instance_types = var.node_instance_types
      desired_size   = var.node_count.desired
      min_size       = var.node_count.min
      max_size       = var.node_count.max
    }
  }
}

# EKS Pod Identity: AWS rights for the pods that need them, nothing for the rest.
module "ebs_csi_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "~> 2.0"

  name                      = "${var.name}-ebs-csi"
  attach_aws_ebs_csi_policy = true
  associations = {
    this = {
      cluster_name    = module.eks.cluster_name
      namespace       = "kube-system"
      service_account = "ebs-csi-controller-sa"
    }
  }
}

module "external_dns_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "~> 2.0"
  count   = local.dns ? 1 : 0

  name                          = "${var.name}-external-dns"
  attach_external_dns_policy    = true
  external_dns_hosted_zone_arns = local.zone_arns
  associations = {
    this = {
      cluster_name    = module.eks.cluster_name
      namespace       = "external-dns"
      service_account = "external-dns"
    }
  }
}

module "cert_manager_identity" {
  source  = "terraform-aws-modules/eks-pod-identity/aws"
  version = "~> 2.0"
  count   = local.tls ? 1 : 0

  name                          = "${var.name}-cert-manager"
  attach_cert_manager_policy    = true
  cert_manager_hosted_zone_arns = local.zone_arns
  associations = {
    this = {
      cluster_name    = module.eks.cluster_name
      namespace       = "cert-manager"
      service_account = "cert-manager"
    }
  }
}
