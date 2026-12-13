# Document Ingest - In-Cluster Job

The CronJob `document-ingest` in `k8s/apps/document-ingest/` is the port of the
Mac-based job ([document-ingest.md](document-ingest.md)) to this cluster, so that
ingesting no longer depends on the Mac being awake. Instead of Outline documents it
writes wiki pages to the private repository `aoshimash/knowledge-base`, whose
`AGENTS.md` defines the page format (an
[OKF v0.2](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/main/SPEC.md)
bundle under `wiki/`). The prerequisites were checked first with
`drive-ingest-verify` ([document-ingest-in-cluster.md](document-ingest-in-cluster.md)).

```
ScanSnap ──> Drive "ai_managed/inbox"
                 │  nightly, CronJob document-ingest (20:13 JST)
                 ├──> knowledge-base: wiki/sources/<year>/<Drive file ID>.md (git push)
                 └──> Drive: renamed and moved into ai_managed/filed/<year>   (MODE=live only)
```

## How a run works

`ingest/ingest.py` does everything with side effects; Claude only reads.

1. Gets a Google access token from the stored refresh token and clones
   `knowledge-base` over SSH with the deploy key.
2. Lists the PDFs in `ai_managed/inbox` (and, with `INCLUDE_FILED=true`, in every
   `ai_managed/filed/<year>`). A file is new when the repository has no
   `wiki/sources/*/<Drive file ID>.md`. The ID never changes when a file is renamed
   or moved, so it is the key, as in the Mac job.
3. For each new file, up to `MAX_FILES` (20): downloads it through the Drive API,
   renders the first 30 pages at 150 dpi with `pdftoppm`, deletes the PDF, and runs
   `claude -p` with `ingest/prompt.md`. Claude has only the Read tool, limited to that
   file's own work directory; `/secrets`, `/proc`, `/config`, the SSH key and the
   repository clone are explicitly denied, and the Google credentials are removed
   from its environment.
4. Combines Claude's answer (title, date, kind, issuer, deadline, the four body
   sections) with the fields the script fixes itself (`resource`, `sources`,
   `drive_file_id`, `generated`, `acquired_at`, `stale_after` from the deadline).
   The page is rejected if it contains a stored credential, a private key, or fails
   the repository's `scripts/check_okf.py` (which also catches unmasked runs of 12
   or more digits). A rejected file is retried on the next run.
5. Appends the new pages to `wiki/log.md`, rebuilds the indexes, commits and pushes.
6. `MODE=live` only: renames each file to `<title>.pdf` and moves it into
   `ai_managed/filed/<year>` (creating the year folder), after its page has been
   pushed. A file that is still in the inbox but already has a page (a run that
   died between push and move) is moved on the next run. Files Claude marks as
   needing manual filing get `status: draft` and the tag `要振り分け`, and stay in
   the inbox.

Nothing in Drive or the repository is ever deleted.

## Modes

| Setting | Value | Effect |
|---------|-------|--------|
| `MODE` | `shadow` (current) | Writes wiki pages only. Drive is not changed, so the Mac job (21:00) keeps filing and writing Outline |
| | `live` | Also renames and moves the PDFs. Switch only after the Mac task is stopped, or both jobs file the same files |
| `INCLUDE_FILED` | `false` (current) | Only the inbox |
| | `true` | Also writes pages for PDFs already in `ai_managed/filed/<year>`, `MAX_FILES` per run: the backfill from the Mac era |

## Logs

Pod logs are shipped to Grafana Cloud, so the job logs counts, page numbers,
document kinds, costs and fixed error messages only: never a file name, a Drive
ID, a title or document text. One line per file, then a summary:

```text
ok   #1: pages=2/2 kind=通知 uncertain=1 manual=False turns=4 cost_usd=0.08
FAIL #2: page failed scripts/check_okf.py: line 31: a long digit run looks like an unmasked number; mask it as ****1234
RESULT: created=1 moved=0 failed=1 mode=shadow
```

What was created is in `wiki/log.md` and the commit history of `knowledge-base`.

## Differences from the Mac job

- **No OCR cross-check.** The Mac job checks each value against macOS Vision OCR,
  which does not run on Linux; Tesseract found 47 of 70 values in the comparison of
  2026-10-20 and is not a usable substitute. Until a Linux OCR is evaluated, pages
  rely on the model's own `（要確認）` and `（判読不能）` marks. Compare shadow-mode
  pages with the Mac job's Outline documents before going live.
- **Wiki instead of Outline.** One page per original at
  `wiki/sources/<year>/<Drive file ID>.md` instead of an Outline document under a
  category; categories become `kind` and `tags`.

## Deploying and changing it

- **Image:** `images/document-ingest/Dockerfile` (Node, Claude Code, poppler, git,
  Python). `.github/workflows/document-ingest-image.yaml` builds it on every change
  merged to main and prints the `tag@digest` to pin in `cronjob-ingest.yaml`.
  Renovate updates the base image and the `CLAUDE_CODE_VERSION` ARG.
  The package `ghcr.io/aoshimash/document-ingest` must be public, or the pod needs
  an image pull secret as `home-control` has.
- **Script and prompt:** `ingest/ingest.py` and `ingest/prompt.md` are mounted from a
  generated ConfigMap, so changing them needs no image build.
- **Deploy key:** `secret-document-ingest-git.sops.yaml` holds the private half of a
  write deploy key on `aoshimash/knowledge-base`, titled
  `document-ingest (homelab CronJob)`. To rotate it, generate a new key, replace the
  secret with `sops`, add the new public key in the repository's deploy key
  settings, and remove the old one.

### Run it by hand

```bash
kubectl -n document-ingest create job --from=cronjob/document-ingest ingest-$(date +%s)
kubectl -n document-ingest logs -f job/<name printed above>
```

## Going live

1. Pin the built image in `cronjob-ingest.yaml`, set `suspend: false`, and let it
   run in shadow mode for a while. Compare its pages with the Mac job's Outline
   documents for the same files.
2. Optionally backfill: `INCLUDE_FILED=true` until the run reports nothing left.
3. Stop the Mac task `document-ingest`, then set `MODE=live` in one change.
