variable "pocketid_base_url" {
  description = "Pocket ID base URL. Runs execute in the Terrakube executor pod, so this is the in-cluster Service rather than auth.jackhumes.com: no edge, FRP or CrowdSec hop between Terraform and the API."
  type        = string
  default     = "http://pocket-id.pocket-id.svc.cluster.local"
}

variable "users" {
  description = <<-EOT
    Pocket ID accounts, keyed by user ID (UUID). Names and email addresses of the people using
    this lab are personal data and this repository is public, so the map is a sensitive HCL
    variable on the Terrakube workspace, never committed. Only the IDs reach plans and state
    addresses. groups lists keys of local.groups.
  EOT
  type = map(object({
    username     = string
    email        = string
    first_name   = string
    last_name    = optional(string)
    display_name = string
    is_admin     = optional(bool, false)
    groups       = optional(list(string), [])
  }))
  sensitive = true
}
