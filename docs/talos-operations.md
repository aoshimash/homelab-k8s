# Talos Linux Day 2 Operations

This document describes common Day 2 operations for the Talos Linux cluster.

## Prerequisites

Ensure you have the following environment variables set:

```bash
export TALOSCONFIG=/path/to/infra/talos/clusterconfig/talosconfig
export SOPS_AGE_KEY_FILE=/path/to/age.agekey
```

> **Reaching the node — LAN vs Tailscale**: The commands below use the node's
> LAN address `192.168.0.10` (the value baked into `talconfig.yaml` and the
> generated `talosconfig`). That only works from the home LAN. When operating
> from outside the LAN (i.e. over the tailnet — the common case for a laptop),
> the LAN address is unreachable (`dial tcp 192.168.0.10:50000: connect: no
> route to host`). Override the endpoint and node with the node's **tailnet IP**
> instead, e.g. `--endpoints <tailnet-ip> --nodes <tailnet-ip>`. Find it with
> `kubectl get node -o wide` (INTERNAL-IP) or `tailscale status`.
>
> `talosctl upgrade-k8s` needs one more override: it also talks to the
> Kubernetes API, and by default uses the cluster endpoint from the machine
> config (`https://192.168.0.10:6443`), which `--endpoints` does not change.
> Over the tailnet it fails with `error detecting the lowest Kubernetes version
> ... dial tcp 192.168.0.10:6443: connect: no route to host` until you add
> `--endpoint https://<tailnet-ip>:6443` (singular — the Kubernetes API, not the
> Talos API). `talosctl health` did not need this when last run over the tailnet
> (2026-10-05).

## Upgrading Talos Linux

### When to Upgrade

- **Talos version upgrade**: New Talos Linux version available
- **Extension changes**: Adding/removing system extensions (e.g., iscsi-tools, tailscale)
- **Configuration changes**: Modifying `talconfig.yaml` settings

### Upgrade Procedure

#### 1. Update talconfig.yaml

Edit `infra/talos/talconfig.yaml` with the new configuration:

```yaml
nodes:
  - hostname: homelab-node-01
    # Update the Image Factory URL with new schematic
    talosImageURL: factory.talos.dev/installer/<new-schematic-id>
```

#### 2. Create New Image Schematic (if needed)

If adding/removing extensions, create a new schematic at [Talos Image Factory](https://factory.talos.dev/):

1. Select your architecture (amd64)
2. Select platform (metal)
3. Select Talos version
4. Add required extensions
5. Copy the generated Schematic ID

**Current Extensions:**
- `siderolabs/iscsi-tools` - Added for Longhorn, which was removed in [#305](https://github.com/aoshimash/homelab-k8s/issues/305). Nothing needs it now; removing it from the schematic is deferred to the next Talos upgrade, and [#307](https://github.com/aoshimash/homelab-k8s/issues/307) decides whether to keep it
- `siderolabs/tailscale` - VPN connectivity

#### 3. Perform the Upgrade

> ⚠️ **Single Node Cluster Warning**: By default, `talosctl upgrade` cordons the
> node and drains its pods before rebooting. On a single-node cluster the drain
> cannot succeed — there is nowhere to move the pods, and any PodDisruptionBudget
> with `ALLOWED DISRUPTIONS = 0` (the CloudNativePG primary) blocks eviction
> until the drain times out. The upgrade can also hang
> waiting for kubelet lifecycle finalizers.
> See [GitHub Issue #11775](https://github.com/siderolabs/talos/issues/11775) for details.

**For single-node clusters, skip the drain with `--drain=false`:**

```bash
# Upgrade the node with new image (single-node cluster)
talosctl upgrade --nodes 192.168.0.10 \
  --image factory.talos.dev/installer/<schematic-id>:v1.13.4 \
  --drain=false

# Monitor the upgrade progress
talosctl dmesg -f --nodes 192.168.0.10
```

`--drain=false`:
- Skips the cordon/drain process entirely, so the upgrade does not stall on the
  un-satisfiable single-node drain or on blocking PodDisruptionBudgets.
- Is not a "hard kill": Talos still runs its graceful shutdown sequence, sending
  SIGTERM + grace period to pods during the reboot. Stateful workloads
  (CloudNativePG) recover via normal crash recovery on restart.

> **Note — `--preserve` is gone:** Older docs and Talos guides told single-node
> operators to pass `--preserve`. That flag controlled *ephemeral-partition data
> preservation* (not the drain), and it was **removed in `talosctl` 1.13.0+** —
> passing it now errors with `unknown flag: --preserve`. Data preservation is the
> default in 1.13+, and the single-node concern (skipping the drain) is handled by
> `--drain=false`. Do not add `--preserve`.

The node will:
1. Download the new image
2. Stage the upgrade
3. Reboot with the new image

#### 4. Verify the Upgrade

```bash
# Check Talos version
talosctl version --nodes 192.168.0.10

# Verify extensions are loaded
talosctl get extensions --nodes 192.168.0.10

# Check node health
talosctl health --nodes 192.168.0.10

# Verify Kubernetes node status
kubectl get nodes
```

### Rollback Procedure

If the upgrade fails, Talos automatically boots from the previous image. To manually rollback:

```bash
talosctl rollback --nodes 192.168.0.10
```

## Renovate upgrade flow

Renovate opens PRs to bump the Talos OS image and Kubernetes versions referenced
in `infra/talos/talconfig.yaml`. These PRs do **not** apply the upgrade to the
cluster — they only update the desired state in Git. The operator must apply
the change manually with `talosctl` after merge.

Talos OS and Kubernetes upgrades are kept as **separate Renovate PRs** because
their apply procedures and blast radius differ:

- A Talos OS bump (`talosVersion`) reboots the node — full control plane is
  unavailable for the duration of the reboot.
- A Kubernetes bump (`kubernetesVersion`) updates control-plane static pods
  and kubelet — the apiserver bounces briefly but the node stays up.

### PR review criteria

Before merging a Renovate PR, verify:

- **CHANGELOG / release notes**: Read the upstream Talos and Kubernetes release
  notes for the proposed version. Look for breaking changes, deprecated flags,
  and new minimum requirements.
- **Cilium compatibility**: Confirm the new Kubernetes version is supported by
  the currently deployed Cilium release. Cross-check the Cilium support matrix
  before approving Kubernetes minor-version bumps.
- **Breaking-change scan**: Search the diff for changes to `talconfig.yaml`
  schema, machine config keys, or extension references that imply a manual
  follow-up step.
- **Config generation (required for `talosVersion` bumps)**: The three checks
  above only *read*. This one *executes*: check out the PR branch and generate
  the machine config from it, exactly as the post-merge apply would.

  ```bash
  # -C resets any stale local copy to the PR's current head — Renovate reuses
  # branch names, so a plain `git switch` can land on an old checkout.
  git fetch origin && git switch -C <pr-branch> origin/<pr-branch>
  task talos:genconfig     # runs talhelper genconfig; needs age.agekey at the repo root
  ```

  **A generation failure is a do-not-merge signal, not a warning.** Merging
  anyway strands `main` ahead of the node with a desired state that cannot be
  applied, and the only way out is a revert (this happened with #293 → #314).
  The failure is deterministic, takes seconds, and needs no cluster access, so
  there is no reason to discover it after the merge.

  Expect the talhelper-vs-Talos version gap as the usual cause: talhelper is
  released on its own schedule and is pinned in `aqua.yaml` outside Renovate,
  so it does not move when Talos does. A new Talos minor can therefore land
  before any talhelper release understands its config schema — talhelper says
  so itself (`WARNING: "<version>" might not be compatible with this Talhelper
  version you're using`) and then fails on the documents that changed. When
  that is the cause, the fix is a talhelper bump and/or a `talconfig.yaml`
  migration in a separate PR *before* the Talos PR can merge.

  This check stays a local pre-merge step rather than a CI job on purpose:
  `talhelper genconfig` decrypts `talsecret.sops.yaml`, and running it in CI
  would mean handing CI the SOPS age key. The same property is why it comes
  *after* the breaking-change scan: the command runs the checked-out branch's
  `Taskfile.yaml` with your age key, so confirm the PR touches only
  `talconfig.yaml` (a Renovate bump changes one line) before running it.

### Manual operation after merge — Talos OS bump

> **Upgrade the OS before applying config — never the reverse.**
> `talhelper genconfig` writes the machine config in the format of the
> `talosVersion` in `talconfig.yaml`, and a node cannot decode config documents
> introduced by a Talos version newer than the one it runs. A node still on
> v1.13.9 rejects a config generated for v1.14.x outright:
>
> ```
> error decoding document v1alpha1/DiscoveryServiceConfig/default (line 48):
> "DiscoveryServiceConfig" "v1alpha1": not registered
> ```
>
> (The reverse direction is fine — a newer Talos still accepts an older config's
> form. The v1alpha1 Kubernetes fields are deprecated in 1.14, not removed.)
>
> So after a `talosVersion` bump merges, do **not** reach for
> `task talos:apply-config` (or the [Applying Configuration
> Changes](#applying-configuration-changes) procedure) first — its description
> says "non-version", and this is a version change. Run the `talosctl upgrade`
> command block below instead, **including `--drain=false`** (see the
> [single-node warning](#upgrade-procedure)). `upgrade` does not push a machine
> config: it replaces the OS and leaves the node's stored config untouched, so
> the node comes back on the new Talos version still running the config it
> already had — which it still accepts, per the note above. Only once
> `kubectl get nodes` reports the new Talos version is it safe to push the
> regenerated config — and the flow does push it, as its last step, after the
> workload verification ([Apply the regenerated
> config](#apply-the-regenerated-config)), because the stored config still names
> the old install image until then. This bites hardest across
> the v1.13 → v1.14 boundary, where Talos moved Kubernetes settings into separate
> documents (see #315).

Once a `talosVersion` Renovate PR is merged on `main`:

```bash
git pull
cd infra/talos

# Regenerate clusterconfig from the updated talconfig.yaml
SOPS_AGE_KEY_FILE=../../age.agekey talhelper genconfig

# Build the full image URL (talosImageURL holds only the schematic; the version
# tag comes from talosVersion).
TALOS_IMAGE=$(yq '.nodes[0].talosImageURL' talconfig.yaml)
TALOS_VERSION=$(yq '.talosVersion' talconfig.yaml)

talosctl --talosconfig clusterconfig/talosconfig \
  --endpoints 192.168.0.10 --nodes 192.168.0.10 \
  upgrade --image "${TALOS_IMAGE}:${TALOS_VERSION}" --drain=false --wait
```

> Operating over the tailnet? Replace `192.168.0.10` with the node's tailnet IP
> in both `--endpoints` and `--nodes` (see the note under
> [Prerequisites](#prerequisites)).

After `talosctl` reports `post check passed`, the kube-apiserver still needs a
moment to come back up. Block until ready before running anything else against
the cluster:

```bash
task talos:health      # blocks until Talos and K8s control plane are ready
kubectl get nodes      # node should show the new Talos version
```

#### Verify all workloads recovered

A Talos OS upgrade reboots the node, which means every Cilium agent restarts
and re-attaches its eBPF programs to the new kernel. On a kernel-version bump
(e.g. Talos 1.12 → 1.13) this re-attach can land in an inconsistent state
that breaks pod-to-external SNAT or kubelet → pod liveness probes, even
though `task talos:health` shows the cluster as healthy. Always sweep for
unhealthy pods before walking away:

```bash
kubectl get pods -A | grep -vE 'Running|Completed'
```

After a reboot this is usually **not** empty, and that is normal: the reboot
(especially with `--drain=false`) leaves `Failed`-phase residue — orphaned
Deployment replicas whose Deployment is already back to its full ready count,
plus `Job` pods that fired and failed during the recovery window. These are
harmless leftovers, not an outage. Confirm recovery by the things that actually
matter, not by an empty sweep:

```bash
kubectl get deploy,ds -A     # READY should read N/N for every controller
kubectl get pvc -A | grep -v Bound                       # all volumes Bound? (empty = good)
kubectl get pods -A | grep -E 'audiobookshelf|home-assistant|vikunja'  # user apps Running?
```

Controller ready counts prove the *control plane* recovered; they do not prove
the **datapath** did. The two failures that hurt most on 2026-05-04 — broken
pod-to-external SNAT, and services unreachable over the tailnet — both leave
every Deployment reading N/N. Probe them directly:

```bash
# 1. Pod egress (eBPF SNAT). A reboot re-attaches Cilium's eBPF programs to the
#    new kernel; this is the check that catches a bad re-attach.
kubectl run snat-check --rm -i --restart=Never --image=curlimages/curl:latest --command -- \
  sh -c 'curl -sS -o /dev/null -w "%{http_code}\n" --max-time 25 https://api.github.com'
#    Expect 200. A hang or connection failure means pod egress is broken.

# 2. Tailscale ingress reachability, from a machine on the tailnet.
for h in audiobookshelf home-assistant vikunja paperless outline; do
  printf '%s -> ' "$h"
  curl -sS -o /dev/null -w '%{http_code}\n' --max-time 15 "https://${h}.tail19032f.ts.net"
done
#    Expect 2xx/3xx for all five (paperless answers 302).

# 3. Pod -> tailnet through the node's tailscaled. Outline's logins depend on
#    it (docs/outline.md, "Reaching tsidp from the pod").
kubectl run tailnet-check --rm -i --restart=Never --image=curlimages/curl:latest --command -- \
  curl -sS -o /dev/null -w '%{http_code}\n' --max-time 15 \
  --resolve idp.tail19032f.ts.net:443:100.89.177.82 \
  https://idp.tail19032f.ts.net/.well-known/openid-configuration
#    Expect 200.
```

Cilium's own view of the datapath is worth a look on any reboot or CNI change:

```bash
kubectl -n kube-system exec ds/cilium -c cilium-agent -- cilium-dbg status
```

`Cilium: Ok`, `KubeProxyReplacement: True`, `Masquerading: BPF`, a full
`Controller Status: N/N healthy` and `Cluster health: 1/1 reachable` together
mean the eBPF re-attach landed cleanly.

Once those are healthy, review the residue before clearing it — a blanket
`--field-selector=status.phase=Failed` sweep also deletes anything that failed
moments ago for an unrelated reason, destroying the only evidence (logs, exit
code) before anyone looked at it. Check each pod's age first:

```bash
kubectl get pods -A --field-selector=status.phase=Failed \
  -o custom-columns='NAMESPACE:.metadata.namespace,NAME:.metadata.name,CREATED:.metadata.creationTimestamp'
```

Pods whose `CREATED` timestamp lines up with this reboot are safe to delete —
either by name, or in bulk once you've confirmed nothing unrelated is mixed in:

```bash
kubectl delete pods -A --field-selector=status.phase=Failed
```

If this step is skipped, two safety nets pick it up.

**PodGC bounds the residue.** `infra/talos/talconfig.yaml` patches the
`KubeControllerManagerConfig` document with
`extraArgs.terminated-pod-gc-threshold: "30"`.
kube-controller-manager's PodGC deletes terminated pods (phase `Succeeded` or
`Failed`) once their total count exceeds that threshold, removing the excess
oldest-first. The upstream default of 12500 never fires on a cluster this
small, which is why residue from the 2026-07-02 reboot was still present on
2026-08-30. With the threshold at 30, a reboot's worth of debris pushes the
count over and the oldest pods are collected automatically. Note this covers
`Succeeded`-phase residue too — replaced Deployment replicas that a graceful
node shutdown left as `Completed` are the same debris, and the
`FailedPodResidue` alert never sees them.

**The alert catches what GC leaves behind.** The `FailedPodResidue` alert
(`k8s/infrastructure/grafana-alloy/prometheusrule-failed-pods.yaml`) fires to
`#homelab-alerts` once a pod has sat in `Failed` phase for over 6h. Since
PodGC deletes oldest-first, a *recently* failed pod is the last thing it
touches, so a reboot's own residue is never collected in time. The alert
therefore excludes pods the kubelet terminated during a graceful node shutdown
(`kube_pod_status_disruption_reason{reason="TerminationByKubelet"}`, unless the
pod was `Evicted` for node pressure). Before that exclusion every reboot fired
it 6h later — three times between 2026-09-22 and 2026-11-29, never on a real
failure. Anything it surfaces now is most likely a real failure, and a human
still decides whether to delete it. Reboot residue no longer alerts; it waits
for PodGC or the manual cleanup above.
See [#246](https://github.com/aoshimash/homelab-k8s/issues/246): the alert is
deliberately notify-only, and PodGC was tuned rather than replacing it with a
scheduled sweep, precisely so a fresh crash keeps its logs and exit code.

Because the threshold lives in the Talos machine config, changing it needs a
regenerate-and-apply pass — see
[Applying Configuration Changes](#applying-configuration-changes). It updates
the kube-controller-manager static pod manifest; confirm with
`talosctl get machinestatus --nodes 192.168.0.10` whether a reboot is required.

A pod is a **real** failure only if it stays in `CrashLoopBackOff`,
`Init:CrashLoopBackOff`, or stuck `0/N Ready` while its controller still wants
it (the ready count above never reaches full). In that case:

1. Restart the Cilium DaemonSet so the agent re-attaches eBPF cleanly:
   ```bash
   kubectl -n kube-system rollout restart ds/cilium
   kubectl -n kube-system rollout status ds/cilium
   ```
2. If pods are still flapping after Cilium recovers, check the agent log
   for backend incompatibilities introduced by the new kernel:
   ```bash
   kubectl -n kube-system logs ds/cilium --tail=100 | grep -iE 'error|fail|incompat'
   ```
   On Talos 1.13+, the agent logs `iptables ... (nf_tables): table 'nat'
   is incompatible` every 10 seconds. This is **cosmetic noise** — the
   kernel switched its iptables backend to nftables but Cilium 1.19.x still
   probes the legacy table. Pod-to-external SNAT runs in eBPF via
   `bpf.masquerade=true` and is not affected. The Helm value
   `installIptablesRules: false` silently has no effect in Cilium 1.19.x, so the
   noise is tolerated until upstream Cilium ships a real nf_tables-only
   mode. Treat the line as expected and grep around it when investigating
   real failures.
3. If kubelet liveness probes are timing out for specific Flux / app pods
   under stricter Cilium NetworkPolicy enforcement, confirm no NetworkPolicy
   selects the pod with `from` clauses that exclude the host network
   (`namespaceSelector: {}` or `podSelector: {}` does not match host probes
   in Cilium 1.19+).

> Note: `--drain=false` is required on this single-node cluster — the default
> drain cannot succeed and stalls on blocking PodDisruptionBudgets. Do **not**
> pass the legacy `--preserve` flag; it was removed in `talosctl` 1.13.0+ and now
> errors out. See [Perform the Upgrade](#3-perform-the-upgrade) for the rationale.

#### Apply the regenerated config

The upgrade is not finished when the workloads are back. `talosctl upgrade`
leaves the node's stored machine config untouched, so it still carries the
**previous** `machine.install.image` tag while the node already runs the new
version — after the v1.14.1 → v1.14.2 upgrade on 2026-10-10 (#367),
`talosctl get machineconfig` still reported `…:v1.14.1`. Nothing in the checks
above notices. The drift surfaces later: a reinstall from the stored config is
pointed at the old installer image, and the next unrelated `apply-config` would carry the
image bump inside its diff.

Run this only after `kubectl get nodes` reports the new Talos version **and**
the [workload verification](#verify-all-workloads-recovered) has passed — the
node cannot decode config generated for a newer Talos (see the ordering warning
at the top of this section), and verifying first keeps any failure attributable
to the upgrade alone. It uses the config `talhelper genconfig` already
regenerated at the start of the flow, and continues in `infra/talos` in the same
shell as the upgrade block (from a fresh shell, `cd infra/talos` first).

```bash
NODE=192.168.0.10   # over the tailnet: the node's tailnet IP (see Prerequisites)

# 1. etcd encryption key names must match, or the apply breaks kube-apiserver
#    (see Troubleshooting below). Both lines must show the same name.
talosctl --talosconfig clusterconfig/talosconfig --endpoints "$NODE" --nodes "$NODE" \
  read /system/secrets/kubernetes/kube-apiserver/encryptionconfig.yaml | grep 'name:'
grep -A6 'kind: KubeEtcdEncryptionConfig' clusterconfig/*.yaml | grep 'name:'

# 2. Dry run: review the diff before anything changes on the node.
talosctl --talosconfig clusterconfig/talosconfig --endpoints "$NODE" --nodes "$NODE" \
  apply-config --dry-run --mode=no-reboot \
  -f clusterconfig/homelab-cluster-homelab-node-01.yaml

# 3. Apply, without a reboot.
talosctl --talosconfig clusterconfig/talosconfig --endpoints "$NODE" --nodes "$NODE" \
  apply-config --mode=no-reboot \
  -f clusterconfig/homelab-cluster-homelab-node-01.yaml
```

If the key names disagree, do not apply — follow [kube-apiserver stuck 0/1 after
`apply-config`](#kube-apiserver-stuck-01-after-apply-config-etcd-encryption-key-name)
and rotate first.

**What a normal run looks like.** After a plain `talosVersion` bump the dry-run
diff is exactly one changed line, the `machine.install.image` tag, and the
summary reads `Applied configuration without a reboot (skipped in dry-run)`.
That is what the 2026-10-10 run showed (key names `key1`/`key1`). **Stop and
investigate instead of applying** if the diff touches anything else. The bump
changed one line of `talconfig.yaml`, so a larger diff means the node and Git
had already drifted on something else, and that needs a reviewed change of its
own rather than riding along with the version bump.

`--mode=no-reboot` is passed explicitly so the command states its intent: the
only expected change is the install image, so nothing should need restarting.
On Talos v1.14 the default `auto` mode is resolved to `no-reboot` by the node
itself, so neither mode reboots the node during the apply, and the summary line
reads the same whatever the diff contains — the dry-run diff review above, not
the mode or the summary, is what catches an unexpected change. If a later Talos
version reports that the change needs a reboot, treat that as a larger diff:
stop and investigate.

Afterwards, in the same shell, confirm the stored config caught up and the
control plane is still healthy:

```bash
talosctl --talosconfig clusterconfig/talosconfig --endpoints "$NODE" --nodes "$NODE" \
  get machineconfig -o yaml | grep 'installer/'    # should end in the new version tag
kubectl get --raw='/readyz'                        # ok
kubectl get secrets -A > /dev/null && echo 'Secrets readable'
```

### Manual operation after merge — Kubernetes bump

Once a `kubernetesVersion` Renovate PR is merged on `main`:

```bash
git pull
cd infra/talos

K8S_VERSION=$(yq '.kubernetesVersion' talconfig.yaml)

talosctl --talosconfig clusterconfig/talosconfig \
  --endpoints 192.168.0.10 --nodes 192.168.0.10 \
  upgrade-k8s --to "${K8S_VERSION}"
```

> Operating over the tailnet? Replace `192.168.0.10` with the node's tailnet IP
> in `--endpoints` and `--nodes`, **and** add
> `--endpoint https://<tailnet-ip>:6443` — see the note under
> [Prerequisites](#prerequisites). Adding `--dry-run` first prints the plan:
> the component versions, plus any changes to Talos' bootstrap manifests
> (CoreDNS etc.) that the upgrade will apply alongside.

Verification:

```bash
task talos:health
kubectl get nodes      # node version reflects the new K8s release
kubectl -n kube-system get pods   # control-plane pods all Running
```

> **Important**: Apply promptly after merge to prevent drift between Git and
> cluster state. The longer the desired state in Git diverges from the running
> cluster, the harder it is to reason about subsequent PRs.

## Rollback strategy

This is a **single-node cluster**, so an upgrade failure brings the entire
cluster down. Always plan for rollback before applying a Renovate PR.

### Take an etcd snapshot before upgrading

```bash
mkdir -p ~/.local/share/homelab-k8s/etcd-snapshots
talosctl etcd snapshot ~/.local/share/homelab-k8s/etcd-snapshots/$(date +%Y%m%d)-db.snapshot
```

Store the snapshot off-node. If the upgrade corrupts cluster state beyond what
A/B partition rollback can recover, the snapshot is the last line of defense.

> **Do not write the snapshot into this repository.** An etcd snapshot contains
> every Kubernetes Secret in plaintext, unencrypted. `*.snapshot` is gitignored
> as a backstop, but the path above keeps it out of the working tree entirely.
> Delete the snapshot once the upgrade is verified — a stale snapshot is
> plaintext secret material sitting on disk with no remaining recovery value.

### Immediate rollback (within ~30 min of upgrade)

Talos preserves the previous install image in the secondary A/B partition. If
the new image fails to boot or the node is misbehaving immediately after
upgrade, revert to the previous partition:

```bash
talosctl rollback --nodes 192.168.0.10
```

This is the fastest and safest rollback path. It does **not** require any Git
changes — the running image simply switches back.

### Late rollback (after the previous partition is gone)

Once another upgrade has overwritten the secondary partition, `talosctl
rollback` can no longer recover the prior version. Roll back via Git instead:

1. Revert the merged Renovate PR:
   ```bash
   git revert <merge-commit>
   # or, after the PR was merged, open a revert PR:
   gh pr revert <pr-number>
   ```
2. Re-run the upgrade against the now-restored older version. The
   command is documented in the
   [Manual operation after merge — Talos OS bump](#manual-operation-after-merge--talos-os-bump)
   section above (`talosctl ... upgrade --image ...`).
3. Reboot manually if the node does not pick up the change automatically:
   ```bash
   talosctl reboot --nodes 192.168.0.10
   ```

### Single-node warning

A failed upgrade on this cluster equals **full cluster downtime** — there is no
peer node to keep workloads running. Always:

- Take an etcd snapshot (see
  [Take an etcd snapshot before upgrading](#take-an-etcd-snapshot-before-upgrading))
  before applying a Renovate upgrade PR.
- Schedule upgrades during a maintenance window when downtime is acceptable.
- Keep a console / out-of-band path to the node so a stuck boot can be
  diagnosed without the network.

## Future automation options

The current flow is intentionally manual: Renovate proposes the version bump
in Git, an operator reviews and applies it. The options below are recorded for
future consideration but are **not** implemented today.

- **tuppr controller (multi-node)**: CRD-based rolling Talos upgrades driven
  by an in-cluster controller. Reconsider when the cluster grows beyond a
  single node — rolling upgrades have no benefit on a single-node cluster and
  add operational surface area.
- **Drift detection automation**: A GitHub Actions cron job that compares the
  desired Talos / Kubernetes version in Git against the live cluster and files
  an issue when drift is detected. Estimated setup: ~1–2 hours. Useful as a
  safety net for the "apply promptly after merge" rule above.
- **Full automation**: A `workflow_dispatch` button (or tuppr) that applies
  Renovate-merged upgrades automatically. Considered too risky for a
  single-node cluster — keep the human gate until there is a multi-node
  failure domain.

## Adding System Extensions

### Common Extensions

| Extension | Purpose | Required For |
|-----------|---------|--------------|
| `siderolabs/iscsi-tools` | iSCSI initiator | Nothing since Longhorn was removed ([#305](https://github.com/aoshimash/homelab-k8s/issues/305)); still in the schematic |
| `siderolabs/tailscale` | VPN client | Remote access |
| `siderolabs/util-linux-tools` | Misc utilities | Various tools |

### Procedure

1. Go to [Talos Image Factory](https://factory.talos.dev/)
2. Select current extensions + new extension
3. Copy the new Schematic ID
4. Update `talconfig.yaml` with new `talosImageURL`
5. Follow the [Upgrade Procedure](#upgrade-procedure)

## Applying Configuration Changes

For configuration changes that don't require a new image. This procedure assumes
the node already runs the `talosVersion` declared in `talconfig.yaml` — if that
version itself changed, follow [Manual operation after merge — Talos OS
bump](#manual-operation-after-merge--talos-os-bump) instead, because the node
cannot decode a config generated for a different Talos minor version.

```bash
cd infra/talos

# Regenerate configuration
talhelper genconfig --no-gitignore

# Apply configuration (may require reboot)
talosctl apply-config \
  --nodes 192.168.0.10 \
  --file clusterconfig/homelab-cluster-homelab-node-01.yaml

# Check if reboot is required
talosctl get machinestatus --nodes 192.168.0.10
```

## Rotating the Tailscale Auth Key (Talos)

Tailscale auth keys (`tskey-auth-...`) **cannot be retrieved after creation**.
If the key is lost, revoked, expired, or the node needs to re-authenticate, you must generate a new key and update Talos.

### 1. Create a new Auth Key in the Tailscale Admin Console

Use an auth key appropriate for a long-lived node:
- Prefer **Reusable: ON** and **Ephemeral: OFF**
- Consider **Pre-approved: ON** to avoid manual approval during bootstrap

### 2. Update the SOPS-managed environment file

Update `infra/talos/talenv.sops.yaml` (encrypted) with the new key.

> Tip: Prefer updating via SOPS so plaintext doesn't accidentally land in Git.

### 3. Regenerate and apply Talos configuration

```bash
cd infra/talos

# Regenerate configs (requires SOPS_AGE_KEY_FILE)
talhelper genconfig

# Apply to the node
talosctl apply-config --nodes 192.168.0.10 \
  --file clusterconfig/homelab-cluster-homelab-node-01.yaml
```

### 4. Verify Tailscale is logged in and stable

```bash
# Confirm the tailscale extension is loaded
talosctl get extensions --nodes 192.168.0.10

# Confirm the auth key is injected into the extension service config
talosctl get extensionserviceconfigs --nodes 192.168.0.10 -o yaml

# Restart tailscale extension service (optional, but speeds up troubleshooting)
talosctl service ext-tailscale restart --nodes 192.168.0.10

# Check tailscale logs for "Running" state and assigned 100.x address
talosctl logs ext-tailscale --nodes 192.168.0.10
```

## Image Factory Reference

### Current Schematic

> The Talos version is not part of the schematic. Every version shown in this
> section (the version line, the `version=` parameter of the Image Factory
> link, and the `v<version>` part of both image URLs) follows `talosVersion` in
> `infra/talos/talconfig.yaml`. If they differ, `talosVersion` wins: substitute
> it into the URLs below rather than copying the written version.

- **Schematic ID**: `e2e3b54334c85fdef4d78e88f880d185e0ce0ba0c9b5861bb5daa1cd6574db9b`
- **Talos Version**: v1.14.2
- **Extensions**:
  - `siderolabs/iscsi-tools`
  - `siderolabs/tailscale`
- **Image Factory URL**: [View/Edit Schematic](https://factory.talos.dev/?arch=amd64&bootloader=auto&cmdline-set=true&extensions=-&extensions=siderolabs%2Fiscsi-tools&extensions=siderolabs%2Ftailscale&platform=metal&target=metal&version=1.14.2)

### Image URLs

Both URLs combine the schematic ID with `talosVersion`; replace `v1.14.2` with
the current `talosVersion` if they differ.

| Type | URL |
|------|-----|
| Installer | `factory.talos.dev/installer/e2e3b54334c85fdef4d78e88f880d185e0ce0ba0c9b5861bb5daa1cd6574db9b:v1.14.2` |
| ISO | `https://factory.talos.dev/image/e2e3b54334c85fdef4d78e88f880d185e0ce0ba0c9b5861bb5daa1cd6574db9b/v1.14.2/metal-amd64.iso` |

## Troubleshooting

### Extension Not Working

```bash
# Verify extension is loaded
talosctl get extensions --nodes 192.168.0.10

# Check extension services
talosctl services --nodes 192.168.0.10
```

### Upgrade Stuck

```bash
# Check upgrade status
talosctl upgrade --nodes 192.168.0.10 --stage

# Force reboot if needed
talosctl reboot --nodes 192.168.0.10
```

#### Upgrade fails at image pull after exactly 20 minutes

`talosctl upgrade` gives no progress output while it pulls the installer, and
aborts the pull at Talos's 1200 s cap:

```
machined Unknown [/machine.ImageService/Pull] 20m0.003335875s stream 1 error(s) occurred: timeout
```

**The node is untouched when this happens** — the failure is before staging, so
there is no reboot and nothing to roll back. Do not treat it as a damaged
cluster.

First establish whether the download is advancing at all. containerd writes the
partial blob under its ingest directory, and **keeps it**, so a later attempt
resumes rather than restarting:

```bash
# Find the in-flight blob and watch it grow (SIZE(B) column)
talosctl --nodes 192.168.0.10 \
  list -l -r /var/lib/containerd/io.containerd.content.v1.content/ingest
```

Sample it twice, a minute apart:

- **Growing** — the pull works, it is just too slow to finish inside 20
  minutes. Retrying accumulates progress, since the ingest persists.
- **Flat** — the transfer really is stalled; investigate the node and its
  network.

If it is merely slow, check whether the slowness is upstream rather than local
before touching anything here. Throughput can vary hugely *by byte offset* when
a CDN has only cached the head of an object, so **compare the same byte range**
from another machine:

```bash
# Tail-range fetch of the same blob from your laptop — if this is slow too,
# the problem is upstream, not this cluster.
curl -L -r 157286400-162529279 -o /dev/null -w '%{speed_download} B/s\n' \
  "https://factory.talos.dev/v2/installer/<schematic-id>/blobs/sha256:<layer-digest>"
```

On 2026-09-21 this pattern resolved a three-attempt failure: the node was fine
and the LAN did 85 MB/s to Cloudflare, while the Image Factory served that
object's tail at 0.10 MB/s to both machines that tried it. See
`docs/lessons-learned.md` and #315.
### kube-apiserver stuck 0/1 after `apply-config` (etcd encryption key name)

**Symptom.** `kubectl` still works — it talks to `:6443` directly — but
kube-apiserver sits at 0/1 indefinitely and `readyz` reports exactly one failing
check:

```bash
kubectl get --raw='/readyz?verbose' | grep -v 'ok$'   # [-]informer-sync failed
```

Anything reaching the API through the `10.96.0.1` service VIP fails with
`connection refused`, so Flux controllers, the Tailscale ingress proxy and
kube-controller-manager crash-loop. The cause is in the apiserver log, not the
probe:

```bash
kubectl -n kube-system logs kube-apiserver-homelab-node-01 | grep 'no matching key'
# unable to transform key "/registry/secrets/...": no matching key was found
# for the provided Secretbox transformer
```

**Cause.** Talos's runtime names the secretbox key `key2`; the
`KubeEtcdEncryptionConfig` document it generates for 1.14 names the same key
`key1`. Secretbox stores the key name in every ciphertext, so existing Secrets
become undecryptable. See `docs/lessons-learned.md` and #315.

**Check before applying** a regenerated config on this cluster:

```bash
talosctl --nodes 192.168.0.10 \
  read /system/secrets/kubernetes/kube-apiserver/encryptionconfig.yaml | grep 'name:'
grep -A6 'kind: KubeEtcdEncryptionConfig' infra/talos/clusterconfig/*.yaml | grep 'name:'
```

If those disagree, do not apply — rotate first.

**Recovery / rotation.** The fix is to re-encrypt the data under the name the
generator uses, after which no patch is needed and `talconfig.yaml` stays clean.
The key bytes are unchanged throughout; only the name migrates.

```bash
# 0. Snapshot first — this rewrites every Secret in the cluster.
talosctl --nodes 192.168.0.10 etcd snapshot \
  ~/.local/share/homelab-k8s/etcd-snapshots/$(date +%Y%m%d-%H%M)-pre-keyrotation-db.snapshot
kubectl get secrets -A -o json > /tmp/secrets-backup.json   # keep OFF this repo
kubectl get secrets -A -o json | grep -c '"immutable": true'   # must be 0 (immutable Secrets reject `replace`)
```

1. Hand-edit the generated config so the single secretbox provider lists **both**
   names, `key1` first (it becomes the write key) and `key2` second, with the
   same secret value in each. Apply it with `talosctl apply-config -f ...`.
   Confirm `readyz` is `ok` and Secrets are listable.
2. Re-encrypt everything under the write key:

   ```bash
   kubectl get secrets -A -o json | kubectl replace -f -
   ```

   Verify every object was actually rewritten by diffing `resourceVersion`
   against the backup — a silent no-op here is what leaves the cluster
   half-migrated.
3. Apply the unmodified generated config (`task talos:apply-config`). It carries
   `key1` only, which now matches the data. Re-check `readyz`, Secret
   readability, workloads and the datapath.

Steps 1 and 3 restart kube-apiserver, so kube-controller-manager and kube-scheduler
will crash-loop briefly against the `10.96.0.1` VIP and recover on their own
backoff; do not chase them until the apiserver is 1/1.

### Node Not Coming Back After Upgrade

1. Check physical console for errors
2. Verify network connectivity
3. Try rollback: `talosctl rollback --nodes 192.168.0.10`
