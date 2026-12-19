terraform {
  # for_each in import blocks
  required_version = ">= 1.7"

  required_providers {
    pocketid = {
      source  = "pocket-id/pocketid"
      version = "~> 3.1"
    }
  }
  # State lives in the Terrakube workspace "pocket-id" (organization homeops);
  # runs execute remotely. Never commit *.tfstate (gitignored).
}

# Authenticates with Pocket ID's STATIC_API_KEY (sealed in pocket-id-secrets), set as the
# workspace's sensitive POCKETID_API_TOKEN environment variable.
provider "pocketid" {
  base_url = var.pocketid_base_url
}
