variable "region" {
  description = "AWS region. Any EU region keeps the data space in the EU."
  type        = string
  default     = "eu-central-1"
}

variable "name" {
  description = "Name of the cluster and prefix of its resources."
  type        = string
  default     = "eunomia"
}

variable "kubernetes_version" {
  description = "EKS Kubernetes version."
  type        = string
  default     = "1.34"
}

variable "vpc_cidr" {
  type    = string
  default = "10.42.0.0/16"
}

variable "node_instance_types" {
  description = "x86_64 only: the EUNOMIA images are amd64."
  type        = list(string)
  default     = ["t3.large"]
}

variable "node_count" {
  description = "Nodes of the managed node group: desired, min and max."
  type = object({
    desired = number
    min     = number
    max     = number
  })
  default = { desired = 2, min = 2, max = 4 }
}

variable "domain" {
  description = "Participants answer at <name>.<domain>, e.g. dataspace.example.org."
  type        = string
}

variable "route53_zone_id" {
  description = "Hosted zone of the domain. Set: ExternalDNS publishes every participant's name, and with tls also the certificate. Empty: point *.<domain> at the load balancer yourself."
  type        = string
  default     = ""
}

variable "tls" {
  description = "HTTPS with a Let's Encrypt wildcard certificate (needs route53_zone_id and acme_email)."
  type        = bool
  default     = true
}

variable "acme_email" {
  description = "Contact address for Let's Encrypt."
  type        = string
  default     = ""
}

variable "envoy_gateway_version" {
  type    = string
  default = "v1.10.0"
}

variable "external_dns_version" {
  type    = string
  default = "1.19.0"
}

variable "cert_manager_version" {
  type    = string
  default = "v1.19.1"
}

variable "tags" {
  type    = map(string)
  default = { project = "eunomia" }
}
