# AGENTS.md

This file provides guidance to AI coding agents (Claude Code, Cursor, GitHub Copilot, etc.) when working with code in this repository.

## Project Overview

Homelab Kubernetes cluster managed as GitOps Infrastructure-as-Code. Single-node Talos Linux cluster with Flux CD for continuous reconciliation. All cluster state is defined in Git — manual `kubectl apply` or `helm install` for persistent changes is prohibited.

## Key Commands

```bash
# Run all lint + security checks (required before PRs)
task check

# Individual checks
task lint              # kubeconform schema validation
task security          # Trivy HIGH/CRITICAL scan
task security:all      # Trivy all severities (informational)
```

**Prerequisites**: `brew install go-task kubeconform trivy`

## Architecture

### Flux CD Reconciliation Layers

Flux reconciles three layers from `k8s/` in dependency order:

1. **`k8s/infrastructure/`** — Cluster infrastructure (Helm-based): Cilium CNI, local-path-provisioner storage, K8up backups, Tailscale operator, Grafana Alloy, kube-state-metrics, metrics-server, CloudNativePG, Actions Runner Controller, Renovate Operator (self-hosted Renovate)
2. **`k8s/configs/`** — Post-infrastructure configuration: Tailscale ingress/proxy, PostgreSQL cluster + databases, ARC runner definitions, tsidp (tailnet OIDC provider), Renovate Operator UI ingress. Depends on `infrastructure` and waits for Tailscale operator health.
3. **`k8s/apps/`** — User applications: Audiobookshelf, Home Assistant, Vikunja, Outline, home-control, document-ingest (nightly CronJob: Drive PDFs to the knowledge-base wiki). Depends on `configs`.
4. **Private apps** (`homelab-k8s-private` repo) — Components with private configuration (e.g., radigo-recorder). Deployed via Flux multi-source reconciliation with `dependsOn: apps`.

Orchestrated via `k8s/flux/` Kustomizations with explicit `dependsOn` chains.

### Infrastructure Components

Each infrastructure component in `k8s/infrastructure/<name>/` follows a standard pattern:
- `kustomization.yaml` — lists component resources
- `helmrepository.yaml` — Flux HelmRepository source
- `helmrelease.yaml` — Flux HelmRelease with pinned version and values
- `namespace.yaml` — dedicated namespace (when needed)
- `secret-*.sops.yaml` — SOPS-encrypted secrets (when needed)

### Node Configuration

Single node (`192.168.0.10`) running Talos Linux. Config managed via Talhelper:
- `infra/talos/talconfig.yaml` — node and cluster config
- `infra/talos/talsecret.sops.yaml` — encrypted cluster secrets
- Cilium as CNI (kube-proxy disabled), Tailscale extension baked into Talos image

## Secrets Management

All secrets use **SOPS + Age** encryption. Rules defined in `.sops.yaml`.

- Encrypted files must be named `*.sops.yaml`
- Pattern `k8s/.*\.sops\.yaml$` encrypts `data` and `stringData` fields
- Age key file: `age.agekey` at project root (gitignored, never commit)
- **SOPS commands require** `SOPS_AGE_KEY_FILE=age.agekey` environment variable (or export it before running sops)
- Encrypt: `SOPS_AGE_KEY_FILE=age.agekey sops -e -i <file>` / Decrypt: `SOPS_AGE_KEY_FILE=age.agekey sops -d -i <file>`
- Flux Kustomizations reference `sops-age` secret for automatic decryption

## CI/CD

- **PR checks** (`.github/workflows/k8s-lint-security.yaml`): Runs `task check` on changes to `k8s/**`, `Taskfile.yaml`, or Trivy configs
- **ARC runner tests**: Workflow to validate Actions Runner Controller setup
- **Renovate**: Automated dependency updates for Helm chart versions and container image tags across `k8s/infrastructure/`, `k8s/apps/`, `k8s/configs/`, plus Talos/Kubernetes versions and GitHub Action versions. Every version is pinned in Git (charts by `spec.chart.spec.version`, images by `tag@sha256:...`) so updates only ever arrive as reviewable PRs — see `docs/renovate.md`

## Conventions

- Helm charts are deployed exclusively through Flux HelmRelease resources, never imperative `helm install`
- Kustomize is used for all manifest composition — each directory with multiple resources has a `kustomization.yaml`
- CRDs skipped in kubeconform validation: `HelmRelease, HelmRepository, Kustomization, GitRepository, CiliumNetworkPolicy, PrometheusRule` (see `SKIP_KINDS` in Taskfile.yaml)
- Trivy skip rules: `KSV0014` (readOnlyRootFilesystem — audiobookshelf needs writable volumes)
- The `docs/` directory contains operational documentation for each component
- A `docs/` record meant to outlive a change must not depend on the current contents of files that change removes. Do not link to a doc scheduled for deletion, and do not assert what another file currently says — state the fact inline and attribute it to a commit SHA, which git keeps after the file is gone
- Each component that writes to Cloudflare R2 gets its own bucket and an API token scoped to that bucket only (e.g. `homelab-postgres-backups`, `homelab-k8up-backups`). Do not reuse another component's bucket or token, so removing one component never strands another's backups or credentials
- In docs and commands, refer to custom resources by their fully qualified name (e.g. `backups.k8up.io`, `backups.postgresql.cnpg.io`). Short names such as `backup` are ambiguous in this cluster — several operators define a `Backup` kind — and can silently return another operator's resources
- `specs/` is a historical archive of feature planning documents — read-only reference, do not edit
- Talos OS / Kubernetes versions are managed by Renovate via customManagers in `renovate.json5` and arrive as **separate PRs** (their apply procedures and blast radius differ). After merging, apply the change manually with `talosctl` per the procedure in `docs/talos-operations.md` (`#renovate-upgrade-flow`).
- The Tailscale tailnet policy is managed as code in the private `homelab-k8s-private` repo (`tailscale/policy.hujson`, applied by `tailscale/gitops-acl-action` on merge; admin-console editing is locked). It has no allow-all rule: a new Tailscale Ingress (VIP Service `svc:<name>`) or a new tag needs a grant and a test there, or nothing can reach it. Do not put tailnet names, device IPs or account emails in this public repo
- Flux does not reconcile `infra/talos/`. A merged change there has no effect until it is applied with `talosctl apply-config`. Do not close the issue it implements until the change is applied and its effect is observed on the node (e.g. `talosctl get volumestatus <name>` reports `ready` for a new user volume). A user volume merged in `9aeaacb` went unapplied for 12 days, and the next change that needed it failed only then
- Before deleting the last local copy of migrated data (retained PVs, old volumes, a superseded storage system), confirm that the first **scheduled** backup of the new location has succeeded. A successful on-demand backup taken during the migration does not count, because it does not prove the schedule picks up the new volumes
- A PR that changes `renovate.json5` must pass `npx --yes --package renovate@latest renovate-config-validator --strict renovate.json5` before it is opened. Without `@latest`, npx reuses whatever Renovate it has cached (37.x was seen), which wrongly rejects Renovate 42+ options this config relies on (`managerFilePatterns`, `minimumReleaseAgeBehaviour`).
