# Incident: grouped container image update, and a revert that broke a healthy app

- **Date**: 2026-12-02 – 2026-12-03 (UTC)
- **Cluster**: homelab-k8s, single-node Talos
- **Trigger**: merging the grouped Renovate PR `chore(deps): update container images` (#412, merge commit `eb260b0`, 2026-12-02 14:17 UTC)
- **User-visible symptom**: paperless-ngx returned 502; after the revert, paperless-ngx and Home Assistant were both down
- **Final outcome**: both apps back on the new versions (#422, merge commit `60edc5d`, 2026-12-03 13:24 UTC). The other members of #412 stayed on their old versions and come back through new Renovate PRs. No data was restored from backup and none was lost.

## TL;DR

#412 updated 15 images and charts at once, including four apps that migrate
their data one way on first start (Home Assistant, paperless-ngx, Outline,
Vikunja). Pre-merge backups were taken for all four.

1. **The direct failure.** paperless-ngx 3.5.0 started enforcing
   `ALLOWED_HOSTS`. kubelet sends the pod IP as the `Host` header of an HTTP
   probe, Django answered 400, and the liveness probe restarted the container
   in a loop. Fixed by sending `Host: localhost` on both probes (`5184cdb`).
2. **The revert made it worse.** Post-merge verification failed, so the
   whole PR was reverted (#421, merge commit `a0179e7`, 14:37 UTC). A revert
   restores the image, not the data. Two apps could not run their old image
   on data the new version had already rewritten:
   - paperless-ngx 3.3.2 failed in `init-migrations` on a column the 3.5
     migrations had dropped (`documents_tag.tn_ancestors_pks`).
   - Home Assistant 2026.10 refused `.storage/http` version 3, written by
     2026.11. **Home Assistant had passed verification on 2026.11**: it went
     down only because it shared a PR, and therefore a revert, with
     paperless-ngx.
3. **Recovery** moved those two apps forward again to the exact images #412
   ran, with the probe fix (#422). Outline and Vikunja happened to start on
   their old images after the revert; nothing guarantees that next time.

## Root causes

| # | Cause | Fix |
|---|-------|-----|
| 1 | paperless-ngx probes sent no `Host` header, so the 3.5.0 host check rejected them | `Host: localhost` on both probes (`5184cdb`, kept in #422) |
| 2 | One-way-migrating apps shared the `container images` group, so one app's failure reverted every app in it | Each of the four apps gets its own PR (`renovate.json5`, rule after the `container images` group) |
| 3 | The rollback plan for these apps was "revert the PR", but a revert cannot undo a migration that has run | Documented: the rollback for a one-way-migrating app is revert **plus** restoring its pre-merge backup pair, or a roll-forward fix — see [renovate.md](../renovate.md#apps-with-one-way-migrations) |

Cause 2 is what turned a one-app outage into a two-app outage. Cause 3 is why
the revert, the step that is supposed to be the safe one, caused damage.

## Why the pre-merge review did not catch cause 1

The 3.5.0 release notes carry a note that some users may need to adjust
`PAPERLESS_ALLOWED_HOSTS` (the change is upstream PR
paperless-ngx/paperless-ngx#14735, "fix allowed_hosts default"). The note does
not say who: a client that reaches the app by an address outside the allowed
hosts is affected, and kubelet probes, which use the pod IP and never pass
through the ingress, are such a client. The review did not trace the note to
the probes. See
[lessons-learned.md](../lessons-learned.md#a-host-check-change-applies-to-kubelet-probes-too).

## Timeline (UTC)

- 2026-12-02 14:16 — pre-merge backups: CNPG `manual-backup-20261202-141627`, K8up manual backups for `home-assistant-config`, `paperless-data`, `paperless-media`, `outline-data`
- 14:17 — #412 merged; Flux rolls out all members
- paperless-ngx enters a liveness-restart loop; ingress returns 502. Every other member verifies healthy
- 14:37 — revert #421 merged
- paperless-ngx 3.3.2 and Home Assistant 2026.10 fail to start on the migrated data
- 2026-12-03 13:24 — #422 merged: paperless-ngx 3.5.1 with the probe fix and Home Assistant 2026.11; all Deployments Ready, all app ingresses answer 2xx/3xx
