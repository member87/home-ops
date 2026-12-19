# Home-Ops Agent Guide

Keep this file short. Prefer discovering current details from the repo over storing long runbooks here.

## Repository

- `apps/`: plain Kubernetes manifests per application, each with a `kustomization.yaml`.
- `flux/system/`: Flux `GitRepository` and root `Kustomization` (entrypoint `./flux/cluster`).
- `flux/cluster/`: one Flux `Kustomization` per app/infra component (`apps.yaml`, `infrastructure.yaml`, `helm.yaml`).
- `flux/helm/`: `HelmRepository` plus `HelmRelease` objects for the few charts with real upstream dependencies.
- `infrastructure/`: cluster infrastructure manifests such as MetalLB, Traefik, cert-manager, Sealed Secrets, Longhorn, and CoreDNS custom hosts.
- `talos/`: SOPS-encrypted Talos configs.
- `charts/`: wrapper charts for upstream Helm dependencies.
- `scripts/validate-flux-manifests.sh`: build every path the Flux entrypoint references.
- `scripts/adopt-helmrelease.sh`: hand a release from Helm to its Kustomization without running `helm uninstall`.
- `seal-secrets.sh`: helper for Sealed Secrets.

## Core Rules

- Never commit plaintext secrets.
- Use Sealed Secrets for Kubernetes app secrets.
- Use SOPS with age for Talos configs in `talos/`.
- Talos and Kubernetes upgrades run through tuppr (`flux/helm/tuppr`, CRs in `infrastructure/tuppr`): `TalosUpgrade cluster` and `KubernetesUpgrade kubernetes` hold the versions the nodes run, and merging a change to them upgrades the cluster. Renovate opens one "Talos and Kubernetes" PR (branch `renovate/talos-and-kubernetes`) that bumps both CRs plus the installer and Kubernetes images in `talos/*.yaml`, never automerged. Watch a rollout with `kubectl get talosupgrade,kubernetesupgrade -w` and `kubectl describe talosupgrade cluster`.
  - **Ordering:** Flux applies the KubernetesUpgrade only after `tuppr-talos` is Ready, i.e. the TalosUpgrade Completed, so Talos always finishes first.
  - **Steps:** Talos must go through every minor and `upgrade-k8s` one Kubernetes minor at a time, and tuppr does not enforce either. Renovate proposes the lowest safe step (latest patch of the current minor, then the next minor; `separateMultipleMinor` on one fixed branch). Kubernetes is capped by `allowedVersions` in `renovate.json` at what the running Talos minor supports (Talos 1.14: Kubernetes 1.33-1.37); raise it in the same PR as the Talos minor that supports more, and keep `K8S_RANGE` in `scripts/talos-sync.sh` in step.
  - **Gates:** before each node, every node Ready and every attached Longhorn volume healthy. tuppr's CEL sees only an object's `status`; an expression that reads `spec` fails validation and parks the run in `HealthChecking` indefinitely, so the replica count cannot be checked there (a node holding an attached volume's only replica cannot drain anyway). talosctl drains each node during its upgrade (`waitForVolumeDetach` stays off: it hands the drain to tuppr, whose drain gives up on the first PDB-refused eviction and loops in `Draining`); Longhorn releases the node's instance-manager PDB only once its volumes detach, so the reboot waits for that, and the upgrade fails without rebooting if the drain exceeds 35m (qbittorrent's grace period is 30m).
  - **Image:** tuppr version-swaps each node's live `machine.install.image`, so that must stay `factory.talos.dev/metal-installer/<schematic>:...` with the schematic the node runs, or tuppr refuses the node. Talos upgrades do not update it themselves.
  - **Talos API access:** `talos/patches/tuppr-api-access.yaml` grants `system-upgrade` `os:admin`; it must be on every node, including any new one.
  - **Not covered by tuppr, check before merging a Talos minor:** patches a new Talos needs *before* its first boot (like `talos/patches/time-sync.yaml` for 1.14) must be applied first with `just talos-patch <node-ip> <file>` on every node. Mark such a patch `# jevil:before-boot v1.N` in its header: Jevil then blocks the v1.N bump until you confirm with `/jevil merge --allow lint` (it cannot see the nodes' config). tuppr has no system-disk latency gate (etcd shares the disk with Longhorn); the Longhorn healthy check covers the rebuild load that caused it.
  - `upgrade-k8s` overwrites the CoreDNS Corefile; the `coredns` Kustomization re-applies `infrastructure/coredns` every 5m.
- `just talos-drift` (read-only) compares nodes with `talos/controlplane.yaml`. `just talos-sync` is the manual break-glass path when tuppr cannot run; it does the same job with stricter pre-flight checks. Do not `just talos-apply` the full file for a small change; put plaintext, secret-free documents in `talos/patches/`, written for the running Talos version, and apply them with `just talos-patch <node-ip> <file>` (`--dry-run` first).
- Schematic (system extension) changes are not covered by tuppr, whose `TalosUpgrade` carries only a version: change `machine.install.image` in `talos/controlplane.yaml` and `talos/worker.yaml` (`sops set`, or `just talos-edit`) to the new factory schematic, then roll it out with `just talos-sync`. talos-sync also writes the new image into each node's live `machine.install.image`, which tuppr needs to keep upgrading the node.
- Before `just talos-sync` (manual path only):
  - **Network path:** reach `10.0.0.0/24` over the LAN (`tailscale set --accept-routes=false` on the workstation), not through the in-cluster Tailscale subnet router. That router is pinned to lox, so draining lox cuts the session mid-upgrade.
  - **Kubeconfig:** point it at the control-plane VIP `https://10.0.0.15:6443`, not one node.
  - **Reasons for the script's other steps:** Talos 1.14 cold boots hang until time syncs, and IPv6 NTP gets no answer here, so `talos/patches/time-sync.yaml` must be on a node before it first boots 1.14; the script applies accepted patches early. `upgrade-k8s` overwrites the CoreDNS Corefile, and the script re-applies `infrastructure/coredns`. A zero-disruption PDB blocks drains; the pre-flight names it.
- No swap on the nodes: Talos only supports swap partitions, and EPHEMERAL fills each node's single disk.
- Pin container images to explicit versions; never use `latest`.
- Update Glance dashboard icons/links when adding or removing apps.
- When exposing a new service publicly via FRP, add the `frpc` proxy in `apps/frp-client/config/frpc.toml`, the Caddy site block in `nixos/edge/Caddyfile` and the hostname in `public_hostnames` (`terraform/aws-edge-dns/main.tf`); see Public Access & the NixOS Edge (FRP). Jevil's lint blocks a PR that leaves the three disagreeing; mark a proxy only the edge box uses `# jevil:edge-local`.
- Read files before editing and make targeted changes.
- Test or validate changes when feasible.
- Flux reconciles from Git; do not manually mutate cluster state unless troubleshooting or explicitly requested.
- Never commit to `main` directly. Work in a git worktree on a branch (`git worktree add ../home-ops-<topic> -b <type>/<topic>`) and open a pull request, so PR checks run before Flux ever sees the commit. Remove the worktree once the PR merges.
- **Merge only with `/jevil merge`.** The GitHub merge button and `gh pr merge` are blocked: the `jevil-merges-only` ruleset lets nothing but the Jevil Bot App update `main`. Comment `/jevil merge` on the pull request (only logins in `commanders` in `apps/jevil/policy.json`); Jevil queues it at its current head, checks readiness one last time (same head, not draft or held, no conflict, no failing check, required Terrakube checks green), merges it (squash), waits until every Flux Kustomization or Terrakube workspace it touches has applied it, and comments that it is live. A push after the command dequeues it; comment again. `/jevil cancel` dequeues. A commanded merge never waits for another merge: any number deploy and are watched at once, overlapping or not, and a `merged-unhealthy` halt does not hold them either. Deploys in flight hold only the updates Jevil merges on its own (those deploying where one in flight does, or every one behind an infrastructure, Talos/Kubernetes, revert or `--alone` merge). Jevil's own `review` ruling does not block a commanded merge: the command is the human decision. Break-glass when Jevil is down: an admin disables the ruleset in Settings → Rules, merges, and re-enables it.
- Every open pull request carries one Jevil **card** comment: a TL;DR of why it has not merged, then collapsed sections, among them **📦 What this changes**: each Flux Kustomization, Git-sourced HelmRelease (deploys only on a `Chart.yaml` version bump), Terrakube workspace and new app it deploys, with the files under each, and what nothing deploys. Read it before `/jevil merge`; the post-merge "live" check waits for exactly those targets.
- Jevil also runs pre-merge checks on every pull request head (`jevil/checks` status; the table is in the same comment): `secret`, `validate` (kustomize build + kubeconform), `lint` (the rules in this file: memory limits, pinned images, explicit namespaces, `kustomization.yaml` completeness, `Chart.yaml` bumps, Longhorn image overrides, FRP/Caddy/DNS agreement, auth on new IngressRoutes, `jevil:before-boot` patches on a Talos minor bump, Glance and Prometheus keep-list warnings), `destructive` (removed PVCs/Namespaces/HelmReleases/CRDs, immutable fields, dropped `prune: disabled`) and `image` (the new tag exists). A blocking finding stops `/jevil merge`; after review, `/jevil merge --allow <checks>` accepts it. `/jevil merge` also waits while the cluster is unhealthy (a node NotReady, a degraded attached Longhorn volume, a tuppr upgrade not `Completed`, a failing Kustomization the PR does not touch); `--allow health` overrides. Mark a false secret hit with `jevil:allow` in a comment on that line. `/jevil revert` on a merged PR opens and queues the revert. Details: `docs/jevil.md`.
- Only `member87` can run Jevil commands (`commanders` in `apps/jevil/policy.json`; Jevil refuses to start with an empty list, and anyone else's command gets a refusal). A commander can merge anything to `main`, so do not add logins casually. The command is the first line of the comment; a note may follow on later lines.

## Conventions

- Namespaces use lowercase app names, for example `pocket-id`, `tinyauth`, `netbird`.
- Deployments use `<app>` or `<app>-<component>`.
- Services usually match deployment names.
- ConfigMaps use `<app>-config` or `<app>-<component>-config`.
- Secrets use `<app>-secrets` or `<app>-<component>-secret`.
- IngressRoutes use `<app>` or `<app>-<protocol>`.
- Internal app URLs use `<app>.lab.jackhumes.com`.
- Public app URLs use `<app>.jackhumes.com` when exposed externally.
- Pocket ID is the OIDC provider. Tiny Auth is used as ForwardAuth for apps without native OIDC.
- Apps and infrastructure are plain manifests applied by a per-component Flux `Kustomization`; there are no per-app wrapper charts. Only charts with a real upstream dependency stay `HelmRelease`s: `apps/immich`, `apps/pihole`, `apps/podinfo`, `charts/cert-manager`, `infrastructure/longhorn` (Git-sourced) and `radar` (skyhook `HelmRepository`), one `Kustomization` each under `flux/helm/<name>`.
- Git-sourced `HelmRelease`s use `reconcileStrategy: ChartVersion`: changing files in those chart dirs only deploys when `Chart.yaml` `version` is bumped. `scripts/validate-flux-manifests.sh` fails the build if you forget. Values live in the `HelmRelease` `spec.values`, where edits deploy immediately.
- Each `HelmRelease` carries `kustomize.toolkit.fluxcd.io/prune: disabled`: pruning one would make helm-controller uninstall the release and delete its PVCs.
- Kustomization-managed components have no automatic rollback (Helm remediation is gone for them): a bad manifest stays applied and is fixed forward. Leaf reconcile interval is 15m; a git push still reconciles immediately.

## Secrets

- Seal passwords, API keys, tokens, OAuth/OIDC client secrets, HMAC/JWT/session secrets, private keys, encryption keys, and credential-bearing connection strings.
- Public URLs, ports, hostnames, feature flags, log levels, and non-sensitive settings can live in ConfigMaps.
- SOPS age key: `~/.config/sops/age/keys.txt`.
- SOPS public key is in `.sops.yaml`; the private key must be backed up outside the repo.
- `talos/talosconfig` needs explicit YAML type flags when using `sops` directly.

Common commands:

```bash
kubeseal --fetch-cert --controller-namespace=sealed-secrets --controller-name=sealed-secrets-controller > /tmp/pub-cert.pem
echo -n 'secret-value' | kubeseal --raw --cert=/tmp/pub-cert.pem --from-file=/dev/stdin --namespace <namespace> --name <secret-name> --scope strict
just talos-edit controlplane.yaml
just talos-decrypt controlplane.yaml
sops --input-type yaml --output-type yaml talos/talosconfig
```

## Adding Or Updating Apps

- Put app resources under `apps/<app-name>/`.
- Typical files: `namespace.yaml`, `deployment.yaml`, `service.yaml`, `configmap.yaml`, `sealedsecret.yaml`, `ingressroute.yaml`, `kustomization.yaml`.
- Every hand-written manifest carries an explicit `metadata.namespace`; the only namespace transformers are `apps/{frp-client,glance,headscale,ip-checker,nas}`, where generated ConfigMaps need the transformer to receive a namespace. `kustomization.yaml` must reference every file in the directory.
- Add a Flux `Kustomization` for the app in `flux/cluster/apps.yaml`, then run `scripts/validate-flux-manifests.sh`.
- Only reach for a `HelmRelease` in `flux/helm/` when the app needs an upstream chart.
- Use health checks where supported. Use TCP probes when no HTTP health endpoint exists. Jevil's lint warns about a new or changed long-running container with neither a readiness nor a liveness probe, and the daily report lists those already on `main`; a workload that truly needs none says why with `# jevil:no-probe <why>` in its document.
- Give every application container a memory limit, init containers included. The Talos OOM ranking (`talos/patches/oom-config.yaml`) kills limited pods first and treats pods without a limit as infrastructure (Longhorn instance-manager, kube-apiserver), killed last. An app without a limit silently joins that protected tier. For Helm wrapper charts, values go under the dependency key, e.g. `values.podinfo.resources`.
- A Deployment that mounts a ReadWriteOnce PVC (every Longhorn volume) uses `strategy.type: Recreate`: a RollingUpdate pod landing on another node waits on Multi-Attach forever. Jevil's lint blocks it and suggests the fix.
- For OIDC apps, add the Pocket ID client to `terraform/pocket-id/main.tf` (`local.clients`), and seal the secret it creates. Pocket ID shows a client secret only at creation, so read it from the workspace state once (`client_secret`) or generate it in the UI right after the apply. Never let a plan replace an existing client: a new ID and secret break every app sealed with the old pair.
- For non-OIDC apps, add Tiny Auth ForwardAuth middleware. Jevil blocks a new IngressRoute with a route that has neither (an HTTPS-redirect route is fine); an app with its own login, or a route meant to be open, says so with `# jevil:auth <why>` in its manifests.
- Only add Grafana dashboards or app alerts when the app exposes Prometheus metrics or has a real exporter. Alerts go in `apps/<app>/alerts/*.yaml` (see Monitoring).

## Helm To Kustomize Cutover (one-off, in progress)

The live root `Kustomization` was applied by `bootstrap.sh`, not reconciled from Git, so the
entrypoint move to `./flux/cluster` must be applied by hand once. Until step 1 runs, Flux is
still trying to build the deleted `./flux/apps`.

```bash
# 0. preconditions: all nodes Ready, and no HelmRelease left in a failed/rollback state.
#    A failing release keeps retrying remediation, so it would fight the new Kustomization
#    over the same objects (Helm converging backwards, SSA converging forwards) until it is
#    adopted. Fix it or suspend it first. Healthy releases do not fight: drift detection is
#    off by default, so helm-controller only re-applies on a chart/values change.
flux get helmreleases -A | grep -v True       # must be empty before merging
# Merging re-upgrades the five Git-sourced charts once (version bump + values move).
# Rendered output is unchanged, but Longhorn runs chart hooks on any upgrade, so watch it:
#   kubectl -n longhorn-system get pods -w -l longhorn.io/component=instance-manager
# `flux suspend` does NOT hold here - kustomize-controller re-applies spec.suspend from
# Git. To genuinely hold a release back, commit `suspend: true` in flux/helm/<name>.
# 1. deliver the new entrypoint (one time; afterwards the flux-system Kustomization owns it)
kubectl apply -k flux/system
flux reconcile kustomization home-ops --with-source
scripts/validate-flux-manifests.sh
flux get kustomizations -A                    # expect 56 Ready
# 2. adopt each component: dry run, then apply. Stateless first, PVC-backed apps last.
scripts/adopt-helmrelease.sh ttyd
scripts/adopt-helmrelease.sh ttyd --apply
# 3. after every release is adopted
scripts/adopt-helmrelease.sh <name> --apply --purge-history
# generated-ConfigMap renames leave the old fixed-name objects owned by nothing
kubectl -n glance delete configmap glance-config
kubectl -n headscale delete configmap headscale-config
```

Final step, in a follow-up PR: flip the root `Kustomization` to `prune: true` (kept `false`
for the cutover so nothing can be deleted), and move the raw manifests still inside the five
Git-sourced chart dirs out to their own Kustomizations - their `helm.sh/resource-policy: keep`
annotations are the prerequisite that makes that safe.

Adopted objects keep fields that `helm-controller` owns, and kustomize-controller's
server-side apply never removes a field it does not own. Deleting a key from a manifest
therefore leaves it live if Helm wrote it: `grafana-alerting` kept a stale `policies.yaml`
that crash-looped Grafana. Check with `kubectl get <kind> <name> --show-managed-fields` and
remove such keys by hand.
## Public Access & the NixOS Edge (FRP)

External access for `<app>.jackhumes.com` is routed through the edge, an OVH VPS running NixOS (4 GB RAM, unmetered traffic), over FRP. Full chain: client -> Caddy (TLS, HTTP-01) -> frps remote port -> frpc tunnel -> Traefik -> app IngressRoute. This repo is public, so the edge's addresses never appear in it: they are `public_ipv4`, `public_ipv6` and `public_ipv6_gateway` in `nixos/edge/secrets.yaml` (sops), and the cluster side reads the IPv4 from sealed secrets (`frpc-secrets` `server_addr`, `headscale-edge-secret`). Keep it that way for any new address.

It is `nixosConfigurations.edge` in the root `flake.nix` (+ `flake.lock`), modules in `nixos/edge/`, secrets via sops-nix in `nixos/edge/secrets.yaml` (host key `nixos/edge/ssh_host_ed25519_key.sops.yaml`). It runs Caddy, frps (TLS forced, allowPorts 8081/8082/8084/8085/9091, dashboard `127.0.0.1:7500`), coturn STUN on IPv4 3478, Tailscale, node-exporter and a Prometheus agent (labels kept as `aws-edge-*`/`instance="aws-edge"`). Public firewall: TCP 80, 443, 7000; UDP 3478, 41641. comin on the box polls `main` and switches, so a merge touching `flake.nix`, `flake.lock` or `nixos/**` deploys the edge; Jevil waits for comin, then runs the edge health checks. comin never reboots: `edge-needs-reboot` fires after 6h of `comin_need_to_reboot`; reboot by hand. Updates are Renovate's weekly `flake.lock` PRs. `just edge-install <user@host> [--yes]` (re)installs with nixos-anywhere (wipes the disk, places the host key and a one-off Headscale preauth key).

Three places must agree when exposing a new public service (the cluster side alone is not enough):
1. `apps/frp-client/config/frpc.toml` — add a `[[proxies]]` TCP entry whose `remotePort` forwards to Traefik `:80`.
2. `nixos/edge/Caddyfile` — add the site block reverse-proxying the host to `localhost:<remotePort>`. comin deploys it after merge; never edit the live box as the source of truth.
3. Cloudflare DNS — an A record for the host pointing at `var.edge_ipv4`, declared in `terraform/aws-edge-dns` (`public_hostnames`). A only (coturn is IPv4-only); keep proxying off: ACME HTTP-01 and DERP need the real IP. That stack has no Terrakube workspace and no saved state, so nothing applies it on merge: apply the record from the workstation (Cloudflare API with the cert-manager token in `cloudflare-api-token-secret`, or `tofu`).

Tunnel map:

|Host|frpc remotePort|Target|
|---|---|---|
|`auth.jackhumes.com`|`8081`|Traefik -> Pocket ID|
|`headscale.jackhumes.com`|`8082`|Headscale (direct)|
|`terrakube-hook.jackhumes.com`|`8084`|Traefik -> Terrakube webhook gatekeeper|
|`gotify.jackhumes.com`|`8085`|Traefik -> Gotify (and `/alert-images/` for alert screenshots)|
|Edge-local metrics receiver|`9091`|Prometheus remote-write via frpc proxy `prometheus-remote-write` to `prometheus-write-gate` (POST /api/v1/write only); loopback on the edge, not opened by the firewall|

### SSH to the edge

```bash
just edge-ssh [command]   # root@edge (100.64.0.24) over the tailnet, via the subnet router pod (kubectl ProxyCommand); the workstation needs no tailnet
```

Public 22 is closed; SSH is tailnet-only as `root`. Break-glass: the OVH KVM console with the root password from `sops -d --extract '["root_password"]' nixos/edge/secrets.yaml`. A reinstall may change the tailnet IP.

## Terrakube IaC Pipeline

Everything under `terraform/` is planned and applied by Terrakube in-cluster. There are no GitHub Actions: GitHub only delivers webhooks, and all execution happens in the `terrakube` namespace.

- Organization `homeops`. Three workspaces, each with its own state, webhook and commit-status context:
  - `grafana` -> `terraform/grafana`, every Grafana dashboard and folder, plus all alerting: the rules in `apps/*/alerts/` and `infrastructure/*/alerts/`, the Discord contact point, its message template and the notification policy. Its webhook rules therefore match `terraform/grafana/**,apps/*/alerts/*,infrastructure/*/alerts/*` (comma-separated globs), so an alert-only pull request still gets a plan.
  - `b2-backup` -> `terraform/b2-backup`, the Backblaze B2 bucket for the Immich off-site backup. Provider credentials are the sensitive ENV variables `B2_APPLICATION_KEY_ID`/`B2_APPLICATION_KEY`.
  - `pocket-id` -> `terraform/pocket-id`, every Pocket ID client and group, and every user. The provider authenticates with Pocket ID's `STATIC_API_KEY` (sealed in `pocket-id-secrets`, mirrored in the sensitive ENV variable `POCKETID_API_TOKEN`). Users' names and emails are personal data and this repository is public, so they live in the sensitive HCL variable `users` (keyed by user ID) on the workspace, not in Git; edit that variable to change a user. Application settings stay env vars in `apps/pocket-id/deployment.yaml`.
- All are OpenTofu with remote execution, so `iacType` must be `tofu`; setting it to `terraform` with an OpenTofu version fails the job with "Invalid Terraform version range". State lives in Terrakube (MinIO-backed), never in a local `terraform.tfstate`.
- Each workspace registers its own GitHub webhook, and the v1 HMAC secret is `base64(workspaceId)`, so the gatekeeper takes a comma-separated `GITHUB_WEBHOOK_SECRETS` and accepts any of them. Adding a workspace means adding its secret there too, bumping `checksum/secrets` in `apps/terrakube/webhook-gate.yaml` so the gate restarts with it (plus the `apps/terrakube/Chart.yaml` version, or the change never deploys), and pointing the new GitHub hook at `https://terrakube-hook.jackhumes.com/webhook/v1/<webhookId>` (Terrakube registers it with the LAN-only API URL). A `PATCH` of the hook's `config` without `config[secret]` drops the secret, so send `base64(workspaceId)` again with the new URL.
- Pull request -> `Plan` template. Push to `main` -> `Plan and apply`. Both carry a file filter so only changes under the workspace's directory trigger a run.
- Terrakube posts the plan as a pull request comment and sets a GitHub commit status (`pending` -> `success`/`failure`), which is what branch protection requires to block a pull request with a failing plan. `terrakube plan` re-runs a plan from a comment; apply-via-comment is deliberately off.
- Provider secrets are sensitive workspace variables in Terrakube, not files in this repo.

### Why the webhook gatekeeper exists

This repo is public and Terrakube has no fork awareness, so a pull request from any fork would otherwise run `tofu plan` in the executor with those credentials in scope. `apps/terrakube/webhook-gate*.yaml` is a small service that GitHub talks to instead of the API. It verifies the `X-Hub-Signature-256` HMAC and forwards only:

- `push` to `main` in `member87/home-ops`,
- `pull_request` (opened/synchronize/reopened) whose head repo equals the base repo — every fork is dropped,
- `issue_comment` from an allowlisted login.

Anything else gets a `202` and goes no further. It is the only Terrakube component reachable from the internet (`terrakube-hook.jackhumes.com`, frp remote port `8084`); the UI and API stay on the LAN. The HMAC secret is the one Terrakube generated when registering the webhook, sealed into `terrakube-webhook-gate-secret` so both sides verify the same signature.

### Webhook event rules

The grafana workspace's webhook carries three event rules, set through the API because the UI cannot express all of them. They are matched in `priority` order and the first match wins:

| Priority | Event | Branch | Path | Template |
| --- | --- | --- | --- | --- |
| 1 | `PUSH` | `main` | grafana's globs (above) | Plan and apply |
| 1 | `PULL_REQUEST` | `.*` | grafana's globs (above) | Plan |
| 2 | `PULL_REQUEST` | `.*` | `**` | No IaC changes ack |

Two things about this are easy to get wrong:

- **`branch` is a Java regex, not a branch name**, and for a `pull_request` event Terrakube matches it against the *head* branch. A pull-request rule with `branch: main` therefore never fires — it silently logs `No valid template found for webhook event pull_request` and no job is created. Pull-request rules must use `.*`.
- **The priority-2 rule exists to keep branch protection satisfiable.** `main` requires the status check `Terrakube - homeops - grafana`, and GitHub blocks a pull request forever if a required check never reports. A pull request touching none of grafana's paths would never get a status, so the fallback rule runs a `customScripts` template that does nothing but report success. It has `prWorkflowEnabled: false`, so it posts no comment.

Branch protection on `main`: required status check `Terrakube - homeops - grafana`, `enforce_admins` on, no force pushes, no deletions. A failed plan leaves the pull request `mergeable_state: blocked` and merging returns HTTP 405 even for an admin.

### Known upstream defect: duplicated plan comments

Every plan posts its comment and commit status twice. It is cosmetic — terraform runs once — and there is no configuration that disables it.

A job's Quartz context is created under the canonical key `TerrakubeV2_Job_<id>`, while `JobManageHook` status changes schedule extra one-shot contexts named `TerrakubeV2_Job_<id>_<uuid>`. `ScheduleJob.removeJobContext` deletes only whichever key fired, so when a one-shot handles completion the canonical repeating trigger survives, fires once more, and re-runs the completion path — which calls `PrCommentService.postPlanResult` and `sendCommitStatus` again with no idempotency guard. `JobReconciliationSweep.reconcileTrigger` recreates the canonical trigger unconditionally, so `sweepEnabled: false` does not help.

### VCS auth is a GitHub App, not a user

Plans are posted by `terrakube-homeops-bot[bot]` — both the pull request comment and the commit status. The VCS connection is `terrakube-homeops-bot (GitHub App)`, `connectionType: STANDALONE`, holding the App's client id and PKCS#8 private key; `GitHubTokenService` signs an RS256 JWT with it, resolves the installation through `/repos/member87/home-ops/installation`, and caches per-installation tokens that `ScheduleGitHubAppToken` refreshes hourly. There is no user OAuth token in the database any more.

Three things will bite whoever touches this next:

- **The key must be PKCS#8.** GitHub hands out PKCS#1 (`BEGIN RSA PRIVATE KEY`); `generateJWT` strips only `-----BEGIN PRIVATE KEY-----` and feeds the rest to `PKCS8EncodedKeySpec`, so an unconverted key throws `InvalidKeySpecException`. Convert with `openssl pkcs8 -topk8 -nocrypt`.
- **`Issues: write` is required, not just `Pull requests: write`.** Plan comments go to `/repos/{owner}/{repo}/issues/{n}/comments` and the acknowledgement reaction to `/issues/comments/{id}/reactions`. The App needs Contents read, Metadata read, Pull requests write, Issues write, Commit statuses write, and Repository hooks write (Terrakube maintains the repo webhook itself).
- **The App's own webhook is deliberately disabled.** Deliveries must come from the repository webhook that points at the gatekeeper; an App-level webhook would deliver a second, ungated copy straight to the API.

The private key exists only in the Terrakube database and wherever it was backed up — it is not in this repo and cannot be recovered from GitHub. Generate a fresh one from the App settings if it is ever lost.

## Monitoring

- Monitoring stack includes Prometheus, Grafana, Loki, Alloy, kube-state-metrics, node-exporter, and Discord alerting.
- Alloy replaces Promtail; do not add Promtail.
- Prometheus stores only metrics something reads: every scrape job aliases the `keep_used_metrics` keep-list in `apps/prometheus/configmap.yaml`, built from the dashboards, the alert rules, Radar and `scripts/talos-sync.sh`. A new dashboard, alert or exporter whose metric is not listed gets no data and no history, so add the names in the same PR. The edge agent's remote-written series are not filtered. The Prometheus volume is excluded from Longhorn backups. Retention is size-only: `--storage.tsdb.retention.size=50GB`, no time limit, so history is as long as 50GB holds (~6.5 months at ~0.25 GB a day; a noisy new exporter shortens it). The 60Gi volume leaves room for the WAL and compaction (2 Longhorn replicas, so 120Gi of node disk). The PVC is create-only (`ssa: IfNotPresent`): growing it means changing `pvc.yaml` and patching the live PVC with `kubectl` (Longhorn expands it online). For more history, store recording-rule summaries rather than raising raw retention: the nodes' 236Gi disks are shared with etcd.
- Grafana dashboards live in `terraform/grafana/dashboards/<folder>/<name>.json` and are applied over the Grafana HTTP API by the `grafana` Terrakube workspace. They are not ConfigMaps and there is no dashboard sidecar; do not reintroduce either.
- To add a dashboard: drop the JSON in the right folder directory, give it a stable `uid`, strip `id`/`version`/`iteration`, and open a pull request. The plan runs on the PR, the apply runs on merge.
- A new folder directory also needs a title in `var.folders`, or the plan fails on its precondition instead of quietly using General.
- Folders carry `prevent_destroy`: deleting a Grafana folder deletes everything inside it, alert rules included.
- Alert rules live next to the component they watch, in `apps/<app>/alerts/*.yaml` or `infrastructure/<component>/alerts/*.yaml`, and are applied by `terraform/grafana/alerting.tf`. Each directory is one rule group named after it in the Alerts folder, evaluated every minute; the fields are Grafana's file-provisioning rule format (`uid`, `title`, `condition`, `data`, `for`, `labels`, `annotations`). Give every rule a stable, unique `uid`. Kustomize never reads `alerts/`, and the chart-version check ignores it, so alert edits inside chart dirs need no `Chart.yaml` bump. A Git-sourced chart dir with `alerts/` must list it in its `.helmignore` (`apps/pihole/.helmignore`): `templates/manifests.yaml` renders every `*/*.yaml`, so otherwise the next chart bump ships the rules as a kind-less object and the upgrade fails with `missing kind in object`.
- Notifications go to Discord: contact point `discord` (webhook in the workspace's sensitive `discord_webhook_url` variable), title and message from `terraform/grafana/templates/discord.tpl`, routed by `grafana_notification_policy.this`. Anything labelled `severity=critical|warning` notifies, and an alert that stays firing is posted again every hour (`repeat_interval = "1h"`) until it resolves; there is no file provisioning or `grafana-alerting` ConfigMap any more, so nothing needs a Grafana restart.
- Every rule gets a graph: `alerting.tf` generates the *Alert Rules* dashboard (uid `alert-rules`, one timeseries per rule, threshold dashed) and points each rule at its panel with `__dashboardUid__`/`__panelId__`. A panel draws only the series that met the rule's condition somewhere in its range, with their full history (a trailing `> N` filter in the query is dropped from what is drawn), named by the labels the rule's summary/description print; so it reads "No data" while nothing has fired lately, and every rule must stay query → `reduce` → one `gt`/`lt`/`eq` threshold. With `GF_UNIFIED_ALERTING_SCREENSHOTS_CAPTURE`, Grafana screenshots that panel (1000x500 at scale 1, fixed by Grafana; alert state history off) through `grafana-image-renderer` (`apps/grafana/renderer.yaml`, token in `grafana-renderer-secret`) and uploads it to the WebDAV store in `apps/gotify/alert-images.yaml`; notifications carry its public URL (`https://gotify.jackhumes.com/alert-images/<random>.png`, pruned after 7 days), which Discord embeds and the Gotify app loads away from home. Annotations read the reduced value as `$values.B.Value`; a bare `{{ $value }}` prints every expression's debug string in Grafana-managed rules.
- Critical alerts also go to the phone through Gotify (`apps/gotify`, `https://gotify.jackhumes.com`, Android app); warnings stay on Discord only. Contact point `gotify` is a webhook to the in-cluster Service with the "Grafana" application token (sensitive `gotify_app_token` variable) and a JSON body from `terraform/grafana/templates/gotify.tpl` (markdown, screenshot inline and as the notification's big picture, priority 10 firing / 4 resolved). The policy's Discord route has `continue = true`, and the Gotify route after it matches `severity="critical"`. Gotify has no local accounts (`GOTIFY_LOCALAUTH_ENABLED=false`, so no default admin is created either); login is the Pocket ID client "Gotify", admin group only, so an application token can only be created by that Pocket ID user in the Gotify UI.
- Both Grafana replicas evaluate every rule. Their alertmanagers gossip over the headless `grafana-alerting-ha` Service (port 9094 TCP+UDP); without it each replica posts its own copy of every notification.
- The Grafana provider authenticates as the admin user over API basic auth, because Grafana cannot provision a service account token declaratively. The password is sealed in `grafana-admin-secret` and mirrored into the workspace's sensitive `grafana_auth` variable. `GF_SECURITY_ADMIN_PASSWORD` only takes effect when the admin user is first created, so rotating it on an existing database also needs `grafana cli admin reset-admin-password` once inside a Grafana pod.
- Avoid alert fatigue. Add alerts only for actionable service availability, high error rate, severe latency, resource exhaustion, data integrity, or security issues.
- Existing cluster alerts already cover basic pod health, restarts, CPU, memory, disk and system-disk latency, workloads missing replicas, scrape targets and kube-state-metrics going down, missing edge metrics (edge box or FRP tunnel down), failing Flux resources, faulted or long-degraded Longhorn volumes, failed or stuck tuppr upgrades, CoreDNS losing Pi-hole, Pi-hole blocking off, a stale MetalLB config, a Traefik replica answering 404, and a tailnet device relayed through the edge for 5 minutes.

## Cluster Facts

- Platform: Talos Linux, version in `infrastructure/tuppr/talos/talosupgrade.yaml` (Renovate keeps `talos/*.yaml` equal; `just talos-drift` to compare). Nodes are Lenovo ThinkCentre (10T8), legacy BIOS/GRUB, one 256GB SATA SSD shared by etcd and Longhorn (a large Longhorn rebuild can stall etcd; rebuilds run one per node). RAM: lox and tug ~39GiB, t8o 8GiB.
- Base domain: `lab.jackhumes.com`.
- Auth server: `auth.jackhumes.com` externally and `auth.lab.jackhumes.com` internally.
- Flux namespace: `flux-system`. Flux itself is installed and upgraded by Flux Operator (`flux/helm/flux-operator`) from the `FluxInstance` in `infrastructure/flux-instance`; Renovate bumps its `distribution.version`. Do not run `flux install` against the cluster any more, it would fight the operator. Deleting the FluxInstance uninstalls Flux, so it carries `prune: disabled` and its Kustomization is `prune: false`.
- Flux Web UI: `https://flux.lab.jackhumes.com`, served by the operator, OIDC login via Pocket ID (admin group only). Pocket ID groups are impersonated as `pocketid:<group>`; `pocketid:admin` is bound to `flux-web-admin` in `apps/flux-web/rbac.yaml`. Never bind bare Pocket ID group names in RBAC: `admin` is already cluster-admin via `apps/radar/rbac.yaml`.
- Renovate is self-hosted as **Chore Bore** (`apps/chore-bore`): an hourly CronJob running the Renovate CLI as the `Chore Bore` GitHub App (`chore-bore[bot]`), not the Mend-hosted app. Repository rules stay in `renovate.json`; `apps/chore-bore/config.json` holds only global options. Each run mints a one-hour installation token from the App private key sealed in `chore-bore-secrets`; a lost key is regenerated in the App settings and resealed. Dashboard checkboxes act on the next run, or now with `kubectl -n chore-bore create job --from=cronjob/chore-bore chore-bore-manual`; logs are in the Job pod and Loki.
  - Renovate never merges (`"automerge": false`). Minor/patch updates under `apps/` and `terraform/` wait 12 hours after release where the registry publishes release dates (ghcr.io does not). Parked apps (`replicas: 0`) are disabled in `renovate.json`; drop their entry when scaling one back up.
- **Jevil** (`apps/jevil`, source in private `member87/jevil`) is the only thing that merges to `main` (see "Merge only with `/jevil merge`"). It also rules on every Chore Bore pull request, labels it (`pass|review|waiting` plus reason labels), and on its own merges what `apps/jevil/policy.json` passes, up to 5 a poll, each deploying where nothing in flight does, 08:00-22:00 London, as `jevil-bot[bot]`. Checks in code decide eligibility; Jev (TypeSafe's decision model, via OpenRouter) reads the release notes, Renovate's and the upstream project's (LinuxServer and home-operations images resolve to the application repository; `upstreams` in the policy overrides; boilerplate repeated from the running release is left out), plus the issues opened upstream since the release, and can only send a pull request to review: `migration`, `data-risk` and `addressed-to-bot` do, while `security`, `breaking` and `regression` are labels only (they were overridden almost every time; the post-merge soak and revert catch what breaks). On PRs touching `infrastructure/`, `talos/`, `flux/` or the edge it also warns (`manual` check) when it reads this file as asking for a step by hand, so keep runbook steps for a kind of change written here. Both scopes (`app`, `terraform`) are in `merge` mode (`shadow` = label only, you `/jevil merge`); go back to `shadow` if Jevil passes something you would have closed. After every merge it comments with the merge commit, waits for the deploy, and comments again when it is live; an unhealthy deploy gets `merged-unhealthy`, a revert pull request (merged with `/jevil merge`), and halts Jevil's own merges (not `/jevil merge`) until that label is removed. Commands: `/jevil merge [at HH:MM] [after #N] [--alone] [--first]|cancel|revert|status|explain|reclassify|hold|unhold` (`status` summarises one PR; `explain` shows which release-note lines drive Jev's flags; both land in the card). An update whose upstream target is only a prerelease never merges on its own (`prerelease`). Jevil also opens pull requests itself (`proposal`: right-sizing from up to 90 days of Prometheus RSS/CPU, refreshed with the newest numbers every run, safe cleanups, one-click lint suggestions) and keeps a "Jevil daily report" issue; it never merges its own, closing one silences that branch for 30 days, and a closed change is never proposed again. Right-sizing needs `container_memory_rss` on the Prometheus keep-list. Jevil remembers schedules, its command cursor, Jev's answers and proposal history on the `jevil-state` PVC; it never stores metrics, and everything that gates merging lives in labels and comments. One replica only: the PVC is ReadWriteOnce. Dashboard: Grafana *Jevil* (live queue, deploys being watched, health gate, open PRs, merge/reply/check/poll history). Details: `docs/jevil.md`.
- Self-hosted GitHub Actions runners: Actions Runner Controller (`flux/helm/arc-controller`, namespace `arc-system`) and one runner scale set per repository in `flux/helm/arc-runners/<repo>.yaml` (namespace `arc-runners`), all labelled `runs-on: homelab`. GitHub has no account-wide runners for a personal account, so a new repository needs its own copy of the scale set file and must be added to the `home-ops-runners` GitHub App installation (credentials sealed in `arc-runners-github-app`). Private repositories only: never home-ops or any public repository, because fork pull requests would run on the cluster. Every runner pod is a Kata VM, so its privileged Docker-in-Docker sidecar stays inside that VM (Talos keeps user namespaces off, so rootless builders cannot run). Pods stay off t8o for memory, have no Kubernetes API token, and `apps/arc-runners/networkpolicy.yaml` limits them to the internet and cluster DNS; keep all three when adding a scale set. Runners are ephemeral, at most 2 per repository, and keep caches in the GitHub Actions cache. Workflows pin actions by commit SHA. Dashboard *GitHub Actions Runners (ARC)* (`terraform/grafana/dashboards/infrastructure/arc-runners.json`): scaling and wait times from the controller and listener metrics (Prometheus jobs `arc-controller`, `arc-listener`; a new scale set's listener is scraped automatically), job results from the runner logs in Loki, and per-runner CPU, memory and network from cAdvisor, which under Kata sees only the whole pod VM, not its containers.
- Sealed Secrets namespace: `sealed-secrets`.
- Every node has an Intel UHD 630 iGPU (i915 extension in the schematic). `infrastructure/intel-gpu-plugin` exposes it as `gpu.intel.com/i915` (4 pods per GPU); request that instead of mounting `/dev/dri` privileged. Immich transcodes with VAAPI and Jellyfin with QSV (set in its `encoding.xml`), both unprivileged.
- Kata Containers (`siderolabs/kata-containers` in the schematic; `RuntimeClass kata` in `infrastructure/kata`) runs a pod in its own Cloud Hypervisor VM, so `privileged: true` inside it reaches only the guest kernel and no host device. Use it for anything that must run untrusted code or needs privilege, such as Docker-in-Docker. Every node is a control-plane node, so root on a node means etcd and the cluster PKI. The VM is Kata's 2048MiB plus the pod's limits, and touched guest memory is never returned, so the RuntimeClass `podFixed` overhead (2304Mi) must cover that 2048MiB or a guest that fills its page cache gets the whole VM killed.
- Nix cache (`apps/nix-cache`): Attic at `nix-cache.lab.jackhumes.com` (public `jackhumes` cache, LAN-only, signing key in the seed database in `nix-cache-attic-secret`) for the NixOS desktops in `member87/nixos`. A nightly Kata CronJob (01:00) updates that flake, builds every nixosConfiguration and homeConfiguration, pushes to Attic and then pushes `flake.lock` to its `main` with a deploy key; the desktops auto-upgrade from GitHub at 05:00. The builder's Nix store is an ext4 image on the NAS (`nix-cache/builder/store.img`, loop-mounted in the VM), Attic's chunks are under `nix-cache/attic`. Dashboard *Nix Cache*, alert `nix-cache-build-stale`. The Attic image has no version tags, so Renovate cannot bump it.
- Sure (`apps/sure`, `sure.lab.jackhumes.com`, LAN-only, Pocket ID login) is the personal finance app. No free aggregator covers UK banks, so Monzo comes in through `sure-monzo` (`monzo-bridge.py`), which reads the Monzo Developer API (confidential client at developers.monzo.com) and writes into Sure's API with the "Monzo bridge" API key, both in `sure-monzo-secret`. Its UI, `sure-monzo.lab.jackhumes.com` (Tiny Auth), connects Monzo and maps Monzo accounts and pots to Sure accounts. Monzo gives full history only in the 5 minutes after approval in the Monzo app, then 90 days, and wants re-approval every 90 days: alert `sure-monzo-unauthorized` (critical) means press Reconnect there. Tokens and sync state live on the `sure-monzo-state` PVC; losing it only means reconnecting (writes are idempotent on the Monzo transaction id). The Trading 212 Cash ISA has no API: the bridge reads the Stocks ISA's deposits and withdrawals with a read-only Trading 212 key (`T212_API_*` in the same secret) and mirrors every other Monzo payment to or from Trading 212 into the Sure account mapped as "Trading 212 Cash ISA"; its interest still needs a balance update in Sure by hand. Sure only suggests the transfers it matches ("Match?"), and its API cannot confirm one, so the `sure-transfers` CronJob (`transfers.rb`, `bin/rails runner` in the Sure image, every 30 minutes) confirms the certain pairs: a Monzo transaction and the bridge's pot or Cash ISA mirror of it, two legs the bridge tagged "Monzo transfer" (personal <-> joint), and Monzo payments to Trading 212 against the Stocks ISA deposits Sure's Trading 212 connector imports (matched by the job itself, closest date within 4 days). Other suggestions stay for the owner to confirm or reject. Categories are chosen by Jev (Sure's built-in `Provider::Jev`, through OpenRouter with its own key `JEV_API_KEY` in `sure-secrets`; `JEV_*` and `CATEGORIZATION_PROVIDER` in `sure-config`) from a Sure rule that auto-categorises new transactions; it only runs while an admin has AI turned on in Sure. Bump `config-revision` in `deployment.yaml` with any `sure-config`/`sure-secrets` change, since `envFrom` never restarts the pod. Amex comes from GetBankFeed (getbankfeed.com, £1/month, Open Banking): it keeps a Google Sheet of the card's transactions (90 days on first connect, then everything since) that the bridge reads every 15 minutes with the Google service account `sure-amex@home-ops-sheets.iam.gserviceaccount.com` (Viewer on that sheet only; `GOOGLE_SERVICE_ACCOUNT` and `AMEX_SHEET_ID` in `sure-monzo-secret`), writes into the Sure credit card mapped as "American Express" in the bridge UI, and keeps its balance at the sheet's. The sheet has no row ids, so a row is identified by date, description and amounts. Its consent lasts 90 days (GetBankFeed emails a renewal link); alert `sure-amex-feed-stale` fires when the sheet or the bridge's read of it is 36 hours old. `sure-transfers` also pairs each Monzo payment to American Express with the card's "PAYMENT RECEIVED" as a credit card payment. Amex history older than the sheet is a one-off import of the Amex website CSV.
- Every node runs exactly one host-network Tailscale client, so pods on any node can reach tailnet addresses (`100.64.0.0/10`): `tailscale-subnet-router` on lox, `tailscale-dns` on tug, and the `apps/tailscale-node` DaemonSet (hostname `k8s-node-<node>`, no routes advertised or accepted) on every other node. Two instances on one host fight over routing table 52, so the DaemonSet's node list must match where the other two are pinned. Its reusable Headscale pre-auth key expires 2027-11-09; a node joining after that needs a new one.
- NetworkPolicies are enforced by `infrastructure/kube-network-policies` (flannel enforces none). Charts that ship policies (Flux operator, Longhorn, Terrakube's MinIO/PostgreSQL) are now live: a new cross-namespace client of a selected pod needs an allow policy, like `longhorn-allow-prometheus.yaml`. It is fail-open, so policies lapse while its pod is down. Policies see pod IPs after kube-proxy DNAT, so allow the backing pods, not Service IPs.
- Shared headless browser: `apps/selenium` runs one Selenium Grid standalone Chrome (2 concurrent sessions, others queue) at `http://selenium.selenium.svc.cluster.local:4444/wd/hub`. Only the Grid console is exposed, at `selenium.lab.jackhumes.com` behind Tiny Auth; the WebDriver API stays cluster-internal. Apps needing a WebDriver use it instead of running their own browser; changedetection is the first (`WEBDRIVER_URL`). Raise `SE_NODE_MAX_SESSIONS` and the 2Gi memory limit together when adding heavy clients.
- Longhorn is the default replicated storage class.
- Direct NFS is used for media/download storage from NAS `10.0.0.9`.
- Use `longhorn` for app config, databases, and monitoring data.
- Use `nfs-manual` or direct NFS PVs only for shared media/download data.
- NAS paths: `/volume1/kubernetes/media`, `/volume1/kubernetes/downloads`, Longhorn backups at `/volume1/kubernetes/longhorn-backups`, and etcd snapshots at `/volume1/kubernetes/etcd-backups`.
- Sonarr and Radarr mount the whole `/volume1/kubernetes` export once at `/data` (library `/data/media/{tv,movies}`, downloads `/data/downloads`), so imports are hardlinks instead of copies over NFS; hardlinks fail across two mounts. SABnzbd and qBittorrent keep `/downloads`, translated by each app's remote path mappings (`/downloads/` -> `/data/downloads/`). Bazarr mounts media at `/data/media` to match; Jellyfin keeps `/data` = media, so Sonarr's and Radarr's Jellyfin connection maps `/data/media/` -> `/data/`.
- etcd snapshots: `infrastructure/etcd-backup` CronJob (03:30) runs `talosctl etcd snapshot` with a talos.dev ServiceAccount limited to `os:etcd:backup` (needs `talos/patches/etcd-backup-api-access.yaml` on every node) and keeps the newest 14 on the NAS. Jevil reports the newest one's age (alert `etcd-snapshot-stale`) and the age of every Longhorn backup (alert `longhorn-backup-stale`). Restore steps: `docs/etcd-backup.md`.
- Immich off-site backup: `apps/immich-backup` CronJob (04:00) runs `rclone sync` of `library/`, `upload/`, `profile/` and Immich's DB dumps (`backups/` -> `db/`) to B2 bucket `jackhumes-immich-backup`. The sealed key cannot delete; removed files are only hidden and B2 lifecycle rules purge them after 90 days (30 for `db/`). `thumbs/` and `encoded-video/` are skipped. `immich-backup-exporter` (list-only key) lists the bucket every 15 minutes for the *Immich Backup* dashboard (`terraform/grafana/dashboards/media/immich-backup.json`). Restore steps: `docs/immich-backup.md`.
- MetalLB address pool is `10.0.0.200-10.0.0.250`.
- External access uses FRP through the NixOS edge on OVH; see Public Access & the NixOS Edge (FRP) for the full chain, tunnel map, and SSH steps.
- Public traffic for `auth.jackhumes.com` must route through Traefik so CrowdSec can block banned IPs.
- FRP remote ports: Pocket ID `8081` (via Traefik), Headscale `8082` (direct to `headscale.headscale.svc:8080`), Terrakube webhook gate `8084` (via Traefik), Gotify `8085` (via Traefik).
- Headscale public URL is `https://headscale.jackhumes.com`.
- Headscale internal URL is `https://headscale.lab.jackhumes.com`.
- Home Assistant runs Home Assistant, OTBR, and Matter Server together and uses `hostNetwork`; preserve the Thread dataset because losing it requires factory-resetting Thread devices.
- Terrakube (`terrakube.lab.jackhumes.com`) runs the OpenTofu plan/apply pipeline for `terraform/`; see Terrakube IaC Pipeline.

Important IPs:

| IP | Purpose |
| --- | --- |
| `public_ipv4` in `nixos/edge/secrets.yaml` | OVH NixOS edge / FRP server (kept out of the repo) |
| `10.0.0.200` | Traefik LoadBalancer |
| `10.0.0.201` | Pi-hole DNS |
| `100.64.0.0/10` | Headscale Tailnet IPv4 range |

## Common Commands

```bash
flux get all -A
flux reconcile source git home-ops -n flux-system
flux reconcile kustomization home-ops -n flux-system --with-source
flux reconcile helmrelease <app-name> -n flux-system --with-source
kubectl get pods -n <namespace>
kubectl logs -n <namespace> <pod-name> --tail=50
kubectl describe pod -n <namespace> <pod-name>
kubectl port-forward -n <namespace> svc/<service> <local-port>:<remote-port>
just help
just talos-status
kubectl get talosupgrade,kubernetesupgrade   # tuppr: target vs progress of Talos/Kubernetes upgrades
just talos-drift    # nodes vs the Talos/Kubernetes versions in Git
just talos-sync     # break-glass: upgrade nodes by hand when tuppr cannot
```

## Troubleshooting Pointers

- App not syncing: check Flux root kustomization and the app `HelmRelease`, then reconcile source and kustomization.
- Pod not starting: check pod status, events, current logs, and previous logs for crashed pods.
- SealedSecret not unsealing: verify namespace/name, controller cert, generated Secret, and controller logs.
- OIDC failing: check redirect URI, client secret, supported scopes, audience, Pocket ID logs, and Tiny Auth logs if ForwardAuth is involved.
- cAdvisor missing on Talos: Prometheus may need kubelet TLS `insecure_skip_verify: true` and RBAC for `nodes/metrics` plus `/metrics/cadvisor`.
- CrowdSec not blocking: ensure external FRP traffic reaches Traefik, the IngressRoute has the bouncer middleware, and the bouncer is registered with LAPI.
- Grafana dashboard or alert stale: check the `grafana` Terrakube workspace's last apply on `main`; both are applied by Terraform, not by Flux.
- Loki duplicate logs: filter queries to a single log collection job.

### A Traefik Replica Serving 404 For Every Route Behind CrowdSec

- Symptom: a host 404s roughly half the time, or always after a node returns. `auth.jackhumes.com` (and `dawarich.jackhumes.com` while it existed) 404'd while `headscale.jackhumes.com` (which bypasses Traefik) and routes without the bouncer were fine, and Pocket ID answered 200 from inside the cluster. Seen after an apiserver outage and again after a node was unplugged without a drain.
- Cause: Traefik downloads the CrowdSec bouncer plugin from `plugins.traefik.io` once per process and never retries. A start without egress (a node still booting) timed out, Traefik logged `Plugins are disabled because an error has occurred` and kept running, every route using `crowdsec-bouncer` failed with `invalid middleware type or middleware does not exist`, and `/ping` kept liveness green. The router count in `/api/http/routers` looks normal; the error is on `/api/http/middlewares?status=disabled`.
- Handled now: the startup probe in `infrastructure/traefik/install.yaml` fails while a plugin Middleware is disabled that way, so kubelet restarts the container and it downloads again, every 2-7 minutes (2-minute probe window plus restart backoff) until egress is back. The pod is not Ready meanwhile, so the other replica serves. If both replicas start without internet (whole-cluster power cut with the WAN down), no Traefik is Ready and every ingress route, LAN-only ones included, is down until the download succeeds.
- Check: `kubectl -n traefik get pods` shows the replica not Ready with startup-probe restarts; its log has the plugin error. Alert `traefik-replica-404` fires if a replica keeps answering 404 while the other serves.
- Related trap: a client using a public resolver bypasses Pi-hole's `*.lab.jackhumes.com` wildcard and hits the public edge, which 404s for internal-only hosts. Test internal hosts with `curl --resolve <host>:443:10.0.0.200`.

### Renovate Bumped An Image Inside A Vendored Upstream Manifest

- Symptom: MetalLB speaker failed liveness with `statuscode: 400`, the release rollback-looped, and everything behind it (metallb-config, pihole, therefore LAN DNS) stayed NotReady.
- Cause: `infrastructure/*/install.yaml` are complete upstream manifests vendored whole. Renovate rewrote only the `image:` tags to v0.16.1, so 0.16 images ran against 0.15 plumbing (`/metrics` on 7472 over HTTP vs upstream's `/healthz` on 17472).
- Fix: pin the images back to the vendored manifest's version. Renovate is now disabled for those files; upgrading means re-vendoring the whole manifest. Jevil does that: a vendored file carries a `# jevil:vendor repo=... version=... url=...{version}...` marker, and Jevil opens a re-vendor pull request when upstream tags a newer version (or names the file in its daily report when upstream's changes collide with local ones). Give every newly vendored manifest a marker.

### Pi-hole Deployed With Chart Defaults (LAN DNS Dies)

- Symptom: `pihole-dns-tcp`/`-udp` appear as NodePort, `10.0.0.201` disappears, and nothing in the cluster can resolve external names because CoreDNS forwards to `10.0.0.201`. Chart dependency fetches then fail too, so Flux cannot fix it - break the loop by patching the Services back to `type: LoadBalancer` with `loadBalancerIP: 10.0.0.201` and the `metallb.universe.tf/allow-shared-ip: pihole-svc` annotation.
- Cause: the release was reconciled while its values were missing (values live in the `HelmRelease` `spec.values`, not in the chart dir). A values-less Pi-hole release means NodePort services and no `*.lab.jackhumes.com` wildcard.
### Leaked VPN Kill Switch On A Node

- Symptom: host-originated egress is dead on one or more nodes. Image pulls time out, `talosctl dmesg` logs `write: operation not permitted` for NTP, and off-LAN TCP is blackholed while `10.0.0.0/24` still works.
- Diagnose: from a privileged `hostNetwork` pod on the node, `iptables-nft -L -n` shows filter `INPUT`/`OUTPUT`/`FORWARD` policy `DROP` with a gluetun allowlist: `lo`, `ESTABLISHED`, LAN/pod/service CIDRs, ProtonVPN endpoints on `udp/51820`, and a `-o tun0` rule for an interface that does not exist on the host.
- Fix: set the three policies back to `ACCEPT` and delete only the leaked gluetun rules; keep the `KUBE-FIREWALL` and `FLANNEL-FWD` jumps intact.
- Prevent: exit-node pods must never use `hostNetwork` — gluetun's kill switch then writes into the host netns and survives pod deletion. The `exit-node-manager-deny-hostnetwork` ValidatingAdmissionPolicy enforces this in the `tailscale-exit-node-manager` namespace; gluetun's firewall inside its own pod netns is correct and stays on.
### Longhorn Upgrade Stalls: New Instance Manager `OutOfcpu`

- Symptom: after a Longhorn chart upgrade, attached volumes stay on the old engine image (`kubectl -n longhorn-system get engineimages.longhorn.io` refCount never drains), replicas on one node log `invalid instance manager ..., state error`, and the node's new `instance-manager-*` pod is recreated every ~2 minutes with `OutOfcpu` events. Seen on the 1.12.1 -> 1.13.0 upgrade on lox.
- Cause: during an upgrade each node runs the old and the new instance manager side by side, each requesting `guaranteed-instance-manager-cpu` (12% = 714m). The instance-manager pod is bound to its node directly, so kubelet admission rejects it when the node's CPU *requests* are full (lox was at 93%); the scheduler never gets a chance to place it elsewhere.
- Fix: free ~350m of requests on that node. Cordon it and t8o (8GB), delete a few stateless, PVC-less pods (Grafana, the idle Terrakube executor, Flux image-automation/notification controllers) so they land on tug, uncordon once the instance manager is `running`. The engine upgrade then completes on its own within minutes.
- After a live engine upgrade the old instance managers keep running the engine processes (and keep their CPU request) until each volume next detaches; the next node drain (tuppr Talos upgrade) retires them. Check `kubectl describe node` CPU requests before merging a Longhorn upgrade.
- The upgrade's first Helm attempt can also fail with `failed calling webhook "mutator.longhorn.io" ... connection refused` while the managers restart. Upgrades are never rolled back (`upgrade.remediation.retries: 0`); once the managers are Ready, `flux reconcile helmrelease longhorn -n flux-system --force` finishes it.
## Commit Style

Use concise conventional commits:

```text
feat(<scope>): add <thing>
fix(<scope>): resolve <problem>
docs(<scope>): update <topic>
chore(<scope>): perform maintenance
```
