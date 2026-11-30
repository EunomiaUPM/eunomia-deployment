# `terraform test`: a full plan against mocked providers, no AWS account.
# It checks what `terraform validate` cannot: that every expression, module
# input and precondition evaluates, with DNS + TLS on and off.

mock_provider "aws" {
  mock_data "aws_availability_zones" {
    defaults = { names = ["eu-central-1a", "eu-central-1b", "eu-central-1c"] }
  }
  mock_data "aws_iam_policy_document" {
    defaults = { json = "{\"Version\":\"2012-10-17\",\"Statement\":[]}" }
  }
  mock_data "aws_partition" {
    defaults = { partition = "aws", dns_suffix = "amazonaws.com" }
  }
  mock_data "aws_caller_identity" {
    defaults = { account_id = "123456789012", arn = "arn:aws:iam::123456789012:user/test" }
  }
  mock_data "aws_iam_session_context" {
    defaults = { issuer_arn = "arn:aws:iam::123456789012:role/test", arn = "arn:aws:iam::123456789012:role/test" }
  }
  mock_data "aws_region" {
    defaults = { name = "eu-central-1", region = "eu-central-1" }
  }
}
mock_provider "helm" {}
mock_provider "kubernetes" {}
mock_provider "tls" {}
mock_provider "time" {}
mock_provider "cloudinit" {}
mock_provider "null" {}

run "with_dns_and_tls" {
  command = plan
  variables {
    domain          = "dataspace.example.org"
    route53_zone_id = "Z0123456789ABCDEFGHIJ"
    acme_email      = "ops@example.org"
  }
  assert {
    condition     = length(helm_release.external_dns) == 1 && length(helm_release.cert_manager) == 1
    error_message = "DNS and TLS add-ons expected with a hosted zone"
  }
  assert {
    condition     = strcontains(local.corefile, "(.+)[.]dataspace[.]example[.]org eunomia-gateway.envoy-gateway-system.svc.cluster.local")
    error_message = "CoreDNS must rewrite the domain to the Gateway"
  }
  assert {
    condition     = local.tls
    error_message = "TLS on: participants advertise https"
  }
}

run "without_dns" {
  command = plan
  variables {
    domain = "dataspace.example.org"
  }
  assert {
    condition     = length(helm_release.external_dns) == 0 && length(helm_release.cert_manager) == 0
    error_message = "no hosted zone: no ExternalDNS, no cert-manager"
  }
  assert {
    condition     = !local.tls
    error_message = "TLS off without DNS-01: participants advertise http"
  }
}

run "tls_needs_an_email" {
  command = plan
  variables {
    domain          = "dataspace.example.org"
    route53_zone_id = "Z0123456789ABCDEFGHIJ"
  }
  expect_failures = [helm_release.gateway]
}
