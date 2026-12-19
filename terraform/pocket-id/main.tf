# Pocket ID clients, groups and users as code, through the pocket-id/pocketid provider.
#
# Everything here was created in the UI first and adopted with the import blocks below, so
# every ID is the existing one. Never let a plan replace a client: Pocket ID only reveals a
# client secret when it creates one, so a re-created client gets a new ID and secret and
# every app sealed with the old pair stops signing in. The provider sends PATCH for updates,
# so settings it does not model (token lifetimes, claim mapping, notes, logos) stay as set.
#
# Application settings are not here: they come from the environment in
# apps/pocket-id/deployment.yaml (UI_CONFIG_DISABLED=true), which already keeps them in Git.

locals {
  groups = {
    admin = {
      id            = "f245cb1e-d62d-4d05-a003-87ff5d16fcf6"
      friendly_name = "Admin"
      # Predates Pocket ID's own groups claim. `groups` is a reserved name now, so the API
      # refuses to write it; this only keeps Terraform from planning its removal.
      custom_claims = { groups = "[\"admin\"]" }
    }
  }

  # pkce_enabled and launch_url are spelled out for every client: the provider defaults PKCE
  # to on, which would break the apps that do not send a code challenge.
  clients = {
    argocd = {
      id            = "c758dec3-896b-4167-8192-f70f530c7801"
      name          = "ArgoCD"
      callback_urls = ["https://argocd.lab.jackhumes.com/auth/callback"]
      launch_url    = "https://argocd.lab.jackhumes.com"
      pkce_enabled  = false
      groups        = ["admin"]
    }
    audiobookshelf = {
      id   = "1447cfce-5e9e-4ade-8e91-796526ec6f58"
      name = "Audiobookshelf"
      callback_urls = [
        "https://audiobookshelf.lab.jackhumes.com/auth/openid/callback",
        "https://audiobookshelf.lab.jackhumes.com/auth/openid/mobile-redirect",
        "https://audiobookshelf.lab.jackhumes.com/audiobookshelf/auth/openid/callback",
        "https://audiobookshelf.lab.jackhumes.com/audiobookshelf/auth/openid/mobile-redirect",
      ]
      pkce_enabled = false
    }
    checkmk = {
      id            = "c9992305-eb26-47b8-b474-c79fe8b0e25f"
      name          = "CheckMK"
      callback_urls = []
      launch_url    = "https://checkmk.lab.jackhumes.com/"
      pkce_enabled  = false
    }
    flux_web = {
      id   = "0fe6c0e7-a42f-4cff-82b1-df3700417fb0"
      name = "Flux Web UI (ex-Radar)"
      callback_urls = [
        "https://radar.lab.jackhumes.com/auth/callback",
        "https://flux.lab.jackhumes.com/oauth2/callback",
      ]
      pkce_enabled = false
      groups       = ["admin"]
    }
    gotify = {
      id   = "b353eecb-481e-47b8-8456-21a78baef652"
      name = "Gotify"
      callback_urls = [
        "https://gotify.jackhumes.com/auth/oidc/callback",
        "gotify://oidc/callback",
      ]
      launch_url   = "https://gotify.jackhumes.com"
      pkce_enabled = true
      groups       = ["admin"]
    }
    grafana = {
      id            = "1f82bc12-5f49-4d1d-a31e-602866895a74"
      name          = "Grafana"
      callback_urls = ["https://grafana.lab.jackhumes.com/login/generic_oauth"]
      launch_url    = "https://grafana.lab.jackhumes.com"
      pkce_enabled  = true
    }
    headplane = {
      id            = "4f76cfd0-245e-4f84-a2e4-b488b0cbbcbc"
      name          = "Headplane"
      callback_urls = ["https://headplane.lab.jackhumes.com/admin/oidc/callback"]
      launch_url    = "https://headscale.lab.jackhumes.com"
      pkce_enabled  = false
      groups        = ["admin"]
    }
    headscale = {
      id            = "ab49bd88-09b1-4330-bc41-f84c9ad4e61d"
      name          = "Headscale"
      callback_urls = ["https://headscale.jackhumes.com/oidc/callback"]
      launch_url    = "https://headscale.jackhumes.com"
      pkce_enabled  = true
    }
    immich = {
      id   = "75d9fecb-14aa-48a4-83c9-82f1830d4cd5"
      name = "Immich"
      callback_urls = [
        "https://immich.lab.jackhumes.com/user-settings",
        "app.immich:///oauth-callback",
        "https://immich.lab.jackhumes.com/auth/login",
      ]
      pkce_enabled = false
    }
    karakeep = {
      id            = "2bf50eab-ca98-4599-9a7e-1f9e82b35323"
      name          = "Karakeep"
      callback_urls = ["https://karakeep.lab.jackhumes.com/api/auth/callback/custom"]
      launch_url    = "https://karakeep.lab.jackhumes.com"
      pkce_enabled  = true
    }
    profilarr = {
      id            = "723c331c-a283-48d2-acc3-0317d7b39a45"
      name          = "Profilarr"
      callback_urls = ["https://profilarr.lab.jackhumes.com/auth/oidc/callback"]
      launch_url    = "https://profilarr.lab.jackhumes.com"
      pkce_enabled  = false
      groups        = ["admin"]
    }
    qui = {
      id            = "e4bd390f-7cc8-4d63-b522-94fa7c06543d"
      name          = "QUI"
      callback_urls = ["https://qui.lab.jackhumes.com/api/auth/oidc/callback"]
      launch_url    = "https://qui.lab.jackhumes.com"
      pkce_enabled  = false
    }
    readmeabook = {
      id            = "26c225b4-bf72-45ee-a026-0bcf5fd06b73"
      name          = "Read Me a Book"
      callback_urls = ["https://readmeabook.lab.jackhumes.com/api/auth/oidc/callback"]
      pkce_enabled  = false
    }
    sure = {
      id            = "bbc11387-dba1-47c7-8fb2-2581e4cf4f5f"
      name          = "Sure"
      callback_urls = ["https://sure.lab.jackhumes.com/auth/openid_connect/callback"]
      pkce_enabled  = false
    }
    terrakube = {
      id            = "1a143f3f-2aae-48ca-aa19-1523816aac84"
      name          = "terrakube"
      callback_urls = ["https://terrakube-api.lab.jackhumes.com/dex/callback"]
      launch_url    = "https://terrakube-api.lab.jackhumes.com"
      pkce_enabled  = false
      groups        = ["admin"]
    }
    tinyauth = {
      id            = "bc64c2f1-968f-4db5-aa26-2ef3a5d521e5"
      name          = "tinyauth"
      callback_urls = ["https://tinyauth.lab.jackhumes.com/api/oauth/callback/pocketid"]
      launch_url    = "https://tinyauth.lab.jackhumes.com"
      pkce_enabled  = false
    }
    trek = {
      id            = "9a3eaef3-8efa-47ca-878f-8f3955554060"
      name          = "TREK"
      callback_urls = ["https://trek.lab.jackhumes.com/api/auth/oidc/callback"]
      pkce_enabled  = false
    }
  }

  # Keys only: the IDs are not personal data, and for_each cannot take a sensitive value.
  user_ids = nonsensitive(toset(keys(var.users)))
}

resource "pocketid_group" "this" {
  for_each = local.groups

  name          = each.key
  friendly_name = each.value.friendly_name
  custom_claims = each.value.custom_claims
}

resource "pocketid_client" "this" {
  for_each = local.clients

  name          = each.value.name
  callback_urls = each.value.callback_urls
  launch_url    = try(each.value.launch_url, null)
  pkce_enabled  = each.value.pkce_enabled
  is_public     = false

  # Unset means every user may sign in; a set restricts the client to those groups.
  allowed_user_groups = (
    length(try(each.value.groups, [])) > 0
    ? toset([for g in each.value.groups : pocketid_group.this[g].id])
    : null
  )

  lifecycle {
    prevent_destroy = true
  }
}

resource "pocketid_user" "this" {
  for_each = local.user_ids

  id           = each.key
  username     = var.users[each.key].username
  email        = var.users[each.key].email
  first_name   = var.users[each.key].first_name
  last_name    = var.users[each.key].last_name
  display_name = var.users[each.key].display_name
  is_admin     = var.users[each.key].is_admin
  # Every address was confirmed when the account was set up; the provider defaults to false.
  email_verified = true
  groups = (
    length(var.users[each.key].groups) > 0
    ? toset([for g in var.users[each.key].groups : pocketid_group.this[g].id])
    : null
  )

  lifecycle {
    # Deleting a user deletes their passkeys, which Terraform cannot create again.
    prevent_destroy = true
  }
}

import {
  for_each = local.groups
  to       = pocketid_group.this[each.key]
  id       = each.value.id
}

import {
  for_each = local.clients
  to       = pocketid_client.this[each.key]
  id       = each.value.id
}

import {
  for_each = local.user_ids
  to       = pocketid_user.this[each.key]
  id       = each.key
}
