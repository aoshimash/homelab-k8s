# Document Ingest - Verifying an In-Cluster Run

The document-ingest job ([document-ingest.md](document-ingest.md)) runs as a
scheduled task in the Claude desktop app on the owner's Mac, so nothing is
ingested while the Mac is asleep or the app is closed. The plan is to move it
into this cluster as a CronJob. Before porting the job, the suspended CronJob
`drive-ingest-verify` in `k8s/apps/document-ingest/` checks the three things
the move depends on.

| Check | What it proves | Why it is in doubt |
|-------|----------------|--------------------|
| `google-token`, `drive-list` | A stored Google refresh token keeps working, and the Drive API can list `ai_managed/inbox` | Refresh tokens of External OAuth apps in "Testing" status expire after 7 days; Personal mode is documented as exempt, which this confirms |
| `drive-download` | A PDF can be downloaded whole through the Drive API | The Mac was needed only because Claude's Drive connector cannot return a usable PDF ([document-ingest.md](document-ingest.md#why-pdfs-are-read-from-the-synced-copy)) |
| `claude-auth`, `claude-pdf` | Claude Code runs headless on the subscription with a `claude setup-token` token, and reads a PDF without the Mac | Open Claude Code issues report `401 Invalid bearer token` for setup-token tokens in `claude -p` |

The CronJob is suspended and never runs on its schedule. It is started by hand.

## What the job logs

Every pod log in this cluster is shipped to Grafana Cloud by Alloy
([grafana-alloy.md](grafana-alloy.md)). So the job prints only counts, sizes,
versions, costs and fixed error messages: never a file name, a Drive ID, a token,
or any text read from a document. Claude's answer is printed only when it is a bare
`OK` or a line of the form `pages=N chars=N`; anything else is withheld. The PDF
is downloaded into an `emptyDir` and deleted at the end of the run.

## Setup

These steps need a browser once, on the Mac. Everything after them runs in the
cluster.

### 1. Google OAuth client

In the Google Cloud console, with the owner's Google account:

1. Open the [Personal mode onboarding page](https://console.cloud.google.com/auth/overview/personal)
   and choose to create a new project, application type **Desktop app**, client name
   `document-ingest`. Leave "Use this client for an AI-powered agent" off: the job
   calls the Drive API directly. Continue, and keep the dialog with the client ID and
   secret open until step 2 is done; the secret is not shown again.
2. Google names the project `personal-mode-app` and generates its ID. Change the
   display name to `homelab-knowledge-base` (one project per system, see
   [ADR 0001](adr/0001-google-cloud-project-per-system.md)) and enable the Drive API:

   ```bash
   gcloud projects update <project ID> --name=homelab-knowledge-base
   gcloud services enable drive.googleapis.com --project=<project ID>
   ```

Personal mode is used because only the owner's account needs access. It needs no
app verification, and the 7-day expiry of test users' tokens does not apply to it
([Manage App Audience](https://support.google.com/cloud/answer/15549945)). An
**External** app would have to be published to avoid that expiry, and Google requires
a home page, privacy policy and terms of service link for that
([Manage OAuth App Branding](https://support.google.com/cloud/answer/15549049)).
The choice is permanent: a project cannot be switched to or from Personal mode
([Get started](https://support.google.com/cloud/answer/15544987)).

The full `drive` scope is needed: `drive.file` covers only files the app created,
and the inbox holds files uploaded by ScanSnap.

### 2. Refresh token

Run this on the Mac with `python3 -I google-refresh-token.py`. It asks for the
client ID and secret, opens the consent page, and prints the refresh token. It
writes nothing to disk.

```python
"""Get a Google OAuth refresh token for the Drive scope (loopback flow).

Usage: python3 -I google-refresh-token.py
Asks for the OAuth client ID and secret (Desktop app type), opens the consent
page in the browser, and prints the refresh token. Nothing is written to disk.
"""
import base64
import getpass
import hashlib
import http.server
import json
import secrets
import urllib.parse
import urllib.request
import webbrowser

SCOPE = "https://www.googleapis.com/auth/drive"

client_id = input("OAuth client ID: ").strip()
client_secret = getpass.getpass("OAuth client secret: ").strip()
verifier = secrets.token_urlsafe(64)
challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
state = secrets.token_urlsafe(16)
result = {}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if q.get("state", [""])[0] != state:
            self.send_response(400)
            self.end_headers()
            return
        result.update({k: v[0] for k, v in q.items()})
        self.send_response(200)
        self.send_header("content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write("Done. You can close this tab.\n".encode())

    def log_message(self, *args):
        pass


server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
redirect_uri = f"http://127.0.0.1:{server.server_port}"
url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
    "client_id": client_id,
    "redirect_uri": redirect_uri,
    "response_type": "code",
    "scope": SCOPE,
    "access_type": "offline",
    "prompt": "consent",
    "state": state,
    "code_challenge": challenge,
    "code_challenge_method": "S256",
})
print("Opening the consent page. If no browser opens, visit:\n" + url)
webbrowser.open(url)
while "code" not in result and "error" not in result:
    server.handle_request()
if "error" in result:
    raise SystemExit(f"Consent failed: {result['error']}")

body = urllib.parse.urlencode({
    "code": result["code"],
    "client_id": client_id,
    "client_secret": client_secret,
    "redirect_uri": redirect_uri,
    "grant_type": "authorization_code",
    "code_verifier": verifier,
}).encode()
with urllib.request.urlopen("https://oauth2.googleapis.com/token", body) as res:
    tok = json.load(res)
if "refresh_token" not in tok:
    raise SystemExit("No refresh token returned; remove the app's access at "
                     "https://myaccount.google.com/permissions and run again.")
print(f"scope: {tok.get('scope')}")
print("refresh token (paste it into the secret with sops; do not save it elsewhere):")
print(tok["refresh_token"])
```

### 3. Claude token

On the Mac, run `claude setup-token` and copy the token it prints (valid for one
year, used against the subscription).

### 4. Fill in the secret

```bash
SOPS_AGE_KEY_FILE=age.agekey sops k8s/apps/document-ingest/secret-document-ingest.sops.yaml
```

Replace every `REPLACE_ME`. `DRIVE_INBOX_FOLDER_ID` is the ID of
`ai_managed/inbox` (the last part of the folder's URL). Commit and merge; Flux
applies the secret.

## Run the verification

Put at least one PDF in `ai_managed/inbox`, then:

```bash
kubectl -n document-ingest create job --from=cronjob/drive-ingest-verify verify-$(date +%s)
kubectl -n document-ingest logs -f job/<name printed above>
```

A passing run looks like this:

```text
ok   google-token: scope=https://www.googleapis.com/auth/drive
ok   drive-list: 3 PDF(s) in inbox
ok   drive-download: 812345 bytes, complete=true
ok   claude-install: 2.1.332 (Claude Code)
ok   claude-auth: headless call with CLAUDE_CODE_OAUTH_TOKEN succeeded; turns=1 ...
ok   claude-pdf: pages=2 chars=1830; turns=2 duration=31s cost_usd=... models=...
RESULT: all checks passed
```

| Failure | Meaning |
|---------|---------|
| `FAIL config: X is not set` | The secret still holds `REPLACE_ME` for X |
| `FAIL google-token: HTTP 400 invalid_grant` | Refresh token expired or revoked. If it worked a week ago, the 7-day expiry applies after all; check that the project's audience is Personal |
| `FAIL google-token: HTTP 401 invalid_client` | Client ID or secret is wrong |
| `FAIL drive-list: HTTP 404` | Wrong inbox folder ID, or the token's account cannot see it |
| `FAIL claude-auth: ...` | The setup-token token does not work headless; the message is the CLI's own |
| `FAIL claude-pdf: ...` | Claude Code could not read the PDF in this image (e.g. a missing PDF tool) |

**Run it again 8 or more days later.** A pass on day one does not prove the refresh
token survives the 7-day limit. The verification is complete only when the
second run passes too.

The job finishes within 15 minutes (`activeDeadlineSeconds`) and is deleted a
day after it ends (`ttlSecondsAfterFinished`). Claude Code is installed from npm
on every run (`CLAUDE_CODE_VERSION`); this is for the verification only, and
Renovate does not track that version.

## After the verification

When both runs pass, the ingest job is ported into this namespace as a real
CronJob, with an image that has Claude Code and poppler built in: see
[document-ingest-cluster-job.md](document-ingest-cluster-job.md). If
`claude-auth` fails, the fallback is an Anthropic API key (usage-billed). If the
Google token expires despite Personal mode, Drive access has to be reconsidered
before porting.
