# EUNOMIA on AWS (EKS)

Terraform for the platform a data space runs on; the data space itself goes
on top with `./eunomia cloud up`, exactly as on kind.

| Terraform creates | Why |
|---|---|
| VPC: 3 AZs, private subnets for the nodes, public ones for the load balancer, one NAT gateway | the network |
| EKS with an amd64 managed node group (`t3.large` ×2, up to 4) | the EUNOMIA images are amd64 only |
| VPC CNI with network policies enabled | they keep the Fafnir wallet away from all but the agent's control plane |
| EBS CSI driver (Pod Identity) and an encrypted gp3 default StorageClass, `Retain` | Postgres, Redis and wallet volumes |
| metrics-server add-on | the data plane's HorizontalPodAutoscaler |
| CoreDNS with `*.<domain>` rewritten to the Gateway | agents call each other inside the cluster, not through the load balancer |
| Envoy Gateway + `deploy/helm/eunomia-gateway` behind an NLB | one entry point; each participant's HTTPRoute attaches to it |
| ExternalDNS (if `route53_zone_id`) | every participant's name published in Route 53 automatically |
| cert-manager + Let's Encrypt DNS-01 wildcard certificate (if `tls`) | HTTPS on the Gateway |

## Use

Needs Terraform ≥ 1.6, the AWS CLI with credentials, kubectl and Helm.

```sh
cd deploy/terraform/aws
cp terraform.tfvars.example terraform.tfvars   # region, domain, Route 53 zone, email
terraform init
terraform apply                                 # ~15-20 min, mostly EKS
$(terraform output -raw configure_kubectl)

terraform output -raw dataspace_file            # target, context, domain, protocol
# put those lines in a copy of deploy/dataspace.yaml (without sampleBackend), then:
cd ../../.. && ./eunomia cloud up my-dataspace.yaml
```

`terraform destroy` removes it all; `eunomia cloud down` first, so the load
balancer and the DNS records go before the VPC. Volumes are `Retain`: delete
leftover EBS volumes by hand when the data is no longer needed.

Rough cost while it runs (eu-central-1): EKS ~0.10 $/h, two t3.large ~0.19 $/h,
NAT gateway ~0.05 $/h, NLB ~0.03 $/h: about 0.40 $/h.

## Status

Not applied: nothing here has run against an AWS account. Checked without one:

```sh
terraform init -backend=false
terraform validate        # schema, module inputs, types
terraform test            # full plans against mocked providers (tests/plan.tftest.hcl):
                          # with DNS + TLS, without DNS, and TLS without an email (rejected)
```

The charts and `eunomia cloud` it hands over to are the ones tested on kind.

## Not covered yet

- **Managed Postgres (RDS / Aurora)**: the charts take `database.internal:
  false` and a host, but every participant needs its own database and user, so
  that is one RDS instance plus a provisioning step per participant.
- **`did:web`**: participants keep `did:jwk`. With public names and TLS in
  place, `did:web` is a config change in the agent and authority templates.
- **Console and API authentication**: the authority's compose puts Keycloak +
  oauth2-proxy in front of `/admin`; on the Gateway that is an Envoy Gateway
  `SecurityPolicy` (OIDC) per participant.
- **Other clouds**: the same split works anywhere with Gateway API: a GKE /
  AKS / Scaleway / OVHcloud module only replaces this one's VPC, cluster,
  storage class and load balancer annotations.
