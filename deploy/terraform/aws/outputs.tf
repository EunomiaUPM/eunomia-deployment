output "configure_kubectl" {
  description = "Point kubectl (and `eunomia cloud`) at the cluster."
  value       = "aws eks update-kubeconfig --region ${var.region} --name ${module.eks.cluster_name}"
}

output "kubectl_context" {
  value = module.eks.cluster_arn
}

output "dataspace_file" {
  description = "The target part of a data space file for `eunomia cloud up`."
  value       = <<-EOT
    target: context
    context: ${module.eks.cluster_arn}
    domain: ${var.domain}
    protocol: ${local.tls ? "https" : "http"}
  EOT
}

output "dns" {
  value = local.dns ? "ExternalDNS publishes <participant>.${var.domain} in zone ${var.route53_zone_id}" : "Point *.${var.domain} at the load balancer of service envoy-gateway-system/eunomia-gateway (kubectl -n envoy-gateway-system get svc eunomia-gateway)"
}
