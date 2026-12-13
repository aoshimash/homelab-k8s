#!/usr/bin/env python3
"""document-ingest: turn PDFs in Google Drive into wiki pages in the knowledge-base repository.

Runs as the CronJob `document-ingest` (docs/document-ingest-in-cluster.md). For each new PDF it
downloads the file through the Drive API, renders the pages with pdftoppm, has Claude Code read
the page images and write the page body, and commits wiki/sources/<year>/<Drive file ID>.md.

The script, not the model, does everything with side effects: Drive calls, git, and the fixed
frontmatter fields. Claude only gets the Read tool, inside the file's own work directory.

MODE=shadow (default) never changes anything in Drive; the Mac job keeps filing. MODE=live also
renames each file to <title>.pdf and moves it into ai_managed/filed/<year>, after its page has
been pushed.

Pod logs go to Grafana Cloud, so this script logs counts, page numbers, kinds and fixed error
messages only: never a file name, a Drive ID, a title, a token or any text from a document.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

JST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime.now(JST).replace(microsecond=0)
WORK = Path(os.environ.get("WORK_DIR", "/work"))
CONFIG = Path(os.environ.get("CONFIG_DIR", "/config"))
KEY_SRC = Path(os.environ.get("GIT_KEY_FILE", "/secrets/git/id_ed25519"))
MODE = os.environ.get("MODE", "shadow")
INCLUDE_FILED = os.environ.get("INCLUDE_FILED", "false") == "true"
MAX_FILES = int(os.environ.get("MAX_FILES", "20"))
MAX_PAGES = int(os.environ.get("MAX_PAGES", "30"))
KB_REPO = os.environ.get("KB_REPO", "git@github.com:aoshimash/knowledge-base.git")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "")
KINDS = ["通知", "請求書", "領収書", "契約書", "証明書", "明細", "申請書", "その他"]
FOLDER = "application/vnd.google-apps.folder"
SECRET_ENV = ["GOOGLE_CLIENT_SECRET", "GOOGLE_REFRESH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"]


def log(msg: str) -> None:
    print(msg, flush=True)


class JobError(Exception):
    """An error whose message is safe to log."""


# ---------------------------------------------------------------- Google Drive

class Drive:
    def __init__(self) -> None:
        body = urllib.parse.urlencode({
            "client_id": need("GOOGLE_CLIENT_ID"),
            "client_secret": need("GOOGLE_CLIENT_SECRET"),
            "refresh_token": need("GOOGLE_REFRESH_TOKEN"),
            "grant_type": "refresh_token",
        }).encode()
        try:
            with urllib.request.urlopen("https://oauth2.googleapis.com/token", body, timeout=30) as r:
                self.token = json.load(r)["access_token"]
        except urllib.error.HTTPError as e:
            code = json.loads(e.read() or b"{}").get("error", "")
            raise JobError(f"google-token: HTTP {e.code} {code}") from None

    def call(self, method: str, path: str, params: dict | None = None, body: dict | None = None,
             raw: bool = False):
        url = "https://www.googleapis.com/drive/v3/" + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("authorization", f"Bearer {self.token}")
        if data is not None:
            req.add_header("content-type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read() if raw else json.load(r)
        except urllib.error.HTTPError as e:
            raise JobError(f"drive {method} {path.split('/')[0]}: HTTP {e.code}") from None

    def children(self, folder: str, extra: str) -> list[dict]:
        out, token = [], None
        while True:
            params = {
                "q": f"'{folder}' in parents and trashed=false and {extra}",
                "orderBy": "createdTime",
                "pageSize": "100",
                "fields": "nextPageToken,files(id,name,mimeType,createdTime,modifiedTime,parents)",
            }
            if token:
                params["pageToken"] = token
            res = self.call("GET", "files", params)
            out += res.get("files", [])
            token = res.get("nextPageToken")
            if not token:
                return out

    def folder_named(self, parent: str, name: str) -> str | None:
        safe = name.replace("\\", "\\\\").replace("'", "\\'")
        found = self.children(parent, f"mimeType='{FOLDER}' and name='{safe}'")
        return found[0]["id"] if found else None


def need(name: str) -> str:
    v = os.environ.get(name, "")
    if not v or v == "REPLACE_ME":
        raise JobError(f"config: {name} is not set")
    return v


def jst(ts: str) -> dt.datetime:
    return dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone(JST).replace(microsecond=0)


# ---------------------------------------------------------------- git

class Repo:
    def __init__(self) -> None:
        ssh_dir = WORK / "ssh"
        ssh_dir.mkdir(mode=0o700, exist_ok=True)
        key = ssh_dir / "id_ed25519"
        shutil.copyfile(KEY_SRC, key)  # the mounted secret is group-readable; ssh refuses that
        key.chmod(0o600)
        self.env = dict(
            os.environ,
            GIT_SSH_COMMAND=(f"ssh -i {key} -o IdentitiesOnly=yes "
                             f"-o UserKnownHostsFile={CONFIG / 'known_hosts'} -o StrictHostKeyChecking=yes"),
        )
        self.dir = WORK / "kb"
        self.git("clone", "--depth", "1", KB_REPO, str(self.dir), cwd=WORK)
        self.git("config", "user.name", "document-ingest")
        self.git("config", "user.email", "document-ingest@homelab.invalid")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        r = subprocess.run(["git", *args], cwd=cwd or self.dir, env=self.env, capture_output=True, text=True)
        if r.returncode != 0:
            raise JobError(f"git {args[0]} failed: {r.stderr.strip().splitlines()[-1][:200] if r.stderr.strip() else r.returncode}")
        return r.stdout

    def page_ids(self) -> dict[str, Path]:
        return {p.stem: p for p in (self.dir / "wiki" / "sources").glob("*/*.md")}

    def push(self, message: str) -> None:
        self.git("add", "-A", "wiki")
        if not self.git("status", "--porcelain", "wiki").strip():
            return
        self.git("commit", "-q", "-m", message)
        for attempt in range(3):
            try:
                self.git("push", "-q", "origin", "HEAD")
                return
            except JobError:
                if attempt == 2:
                    raise
                self.git("pull", "-q", "--rebase", "--depth", "50", "origin", "main")


# ---------------------------------------------------------------- one document

def read_document(drive: Drive, f: dict, n: int) -> dict:
    """Download, render and have Claude write the page. Returns the parsed answer."""
    job = Path(tempfile.mkdtemp(prefix=f"doc{n}-", dir=WORK))
    try:
        pdf = job / "document.pdf"
        pdf.write_bytes(drive.call("GET", f"files/{f['id']}", {"alt": "media"}, raw=True))
        info = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True)
        m = re.search(r"^Pages:\s+(\d+)", info.stdout, re.M)
        if not m:
            raise JobError("pdfinfo could not read the PDF")
        pages = int(m.group(1))
        read = min(pages, MAX_PAGES)
        r = subprocess.run(["pdftoppm", "-r", "150", "-png", "-l", str(read), str(pdf), str(job / "p")],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise JobError("pdftoppm failed")
        images = sorted(p.name for p in job.glob("p-*.png"))
        pdf.unlink()  # the model reads the images only

        prompt = (CONFIG / "prompt.md").read_text(encoding="utf-8")
        prompt = (prompt.replace("{{ACQUIRED_AT}}", jst(f["createdTime"]).isoformat())
                        .replace("{{ORIGINAL_NAME}}", f["name"])
                        .replace("{{PAGES}}", str(pages))
                        .replace("{{PAGES_READ}}", str(read))
                        .replace("{{IMAGES}}", "\n".join(f"- {job / i}" for i in images)))
        # Claude gets only its own token, not the Google credentials.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GOOGLE_")}
        env["HOME"] = str(WORK / "home")
        cmd = ["claude", "-p", prompt, "--output-format", "json",
               "--allowedTools", f"Read(/{job}/**)",
               "--disallowedTools", "Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch",
               "Task", "Read(//secrets/**)", "Read(//proc/**)", "Read(//config/**)", f"Read(/{WORK}/ssh/**)",
               f"Read(/{WORK}/kb/**)"]
        if CLAUDE_MODEL:
            cmd += ["--model", CLAUDE_MODEL]
        r = subprocess.run(cmd, cwd=job, env=env, capture_output=True, text=True, timeout=1200)
        try:
            res = json.loads(r.stdout)
        except json.JSONDecodeError:
            raise JobError(f"claude: no JSON result (exit {r.returncode})") from None
        if res.get("is_error"):
            raise JobError(f"claude: {res.get('subtype')} {json.dumps(res.get('errors') or [])[:300]}")
        return {
            "answer": str(res.get("result") or ""),
            "pages": pages,
            "read": read,
            "model": next(iter(res.get("modelUsage") or {}), "unknown"),
            "cost": res.get("total_cost_usd"),
            "turns": res.get("num_turns"),
        }
    finally:
        shutil.rmtree(job, ignore_errors=True)


def build_page(f: dict, got: dict) -> tuple[dict, str, str]:
    """Combine the model's answer with the fixed fields. Returns (frontmatter, body, title)."""
    text = got["answer"].strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-z]*\n|\n```$", "", text)
    if not text.startswith("---\n"):
        raise JobError("answer does not start with frontmatter")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise JobError("answer frontmatter is not closed")
    try:
        a = yaml.safe_load(text[4:end]) or {}
    except yaml.YAMLError:
        raise JobError("answer frontmatter is not valid YAML") from None
    body = text[end + 5:].strip() + "\n"
    if not isinstance(a, dict):
        raise JobError("answer frontmatter is not a mapping")

    acquired = jst(f["createdTime"])
    date = a.get("document_date")
    if isinstance(date, str):
        try:
            date = dt.date.fromisoformat(date)
        except ValueError:
            date = None
    from_acquired = not isinstance(date, dt.date) or bool(a.get("document_date_is_acquired"))
    if not isinstance(date, dt.date):
        date = acquired.date()
    name = re.sub(r'[\\/:*?"<>|\n\r\t]', "_", str(a.get("title_name") or "名称不明")).strip()[:80]
    title = f"{date:%Y%m%d}_{name}"
    kind = a.get("kind") if a.get("kind") in KINDS else "その他"
    tags = [str(t) for t in (a.get("tags") or []) if str(t).strip()][:8]
    manual = bool(a.get("needs_manual_filing"))
    if manual and "要振り分け" not in tags:
        tags.append("要振り分け")
    drive_url = f"https://drive.google.com/file/d/{f['id']}/view"

    fm: dict = {
        "type": "Source Document",
        "title": title,
        "description": str(a.get("description") or "").strip()[:200],
        "resource": drive_url,
        "tags": tags or [kind],
        "sources": [{
            "id": "original",
            "resource": drive_url,
            "title": f"{title}.pdf",
            "last_modified": jst(f["modifiedTime"]).isoformat(),
        }],
        "generated": {"by": f"document-ingest/{got['model']}", "at": NOW.isoformat()},
        "status": "draft" if manual else "stable",
    }
    review = a.get("review_by")
    if isinstance(review, str):
        try:
            review = dt.date.fromisoformat(review)
        except ValueError:
            review = None
    if isinstance(review, dt.date):
        fm["stale_after"] = dt.datetime.combine(review + dt.timedelta(days=1), dt.time(), JST).isoformat()
    fm["drive_file_id"] = f["id"]
    fm["document_date"] = date.isoformat()
    if from_acquired:
        fm["document_date_is_acquired"] = True
    fm["issuer"] = str(a.get("issuer") or "不明").strip()[:100]
    fm["kind"] = kind
    fm["acquired_at"] = acquired.isoformat()
    if got["read"] < got["pages"]:
        fm["pages_read"] = f"{got['read']}/{got['pages']}"
    if manual:
        fm["manual_filing_reason"] = str(a.get("needs_manual_filing_reason") or "").strip()[:200]

    for name in SECRET_ENV:  # defence in depth: never write a credential into the wiki
        v = os.environ.get(name, "")
        if len(v) >= 8 and v in text:
            raise JobError("answer contains a credential")
    if "PRIVATE KEY" in text:
        raise JobError("answer contains a private key")
    return fm, body, title


def render(fm: dict, body: str) -> str:
    head = yaml.safe_dump(fm, allow_unicode=True, sort_keys=False, width=1000)
    return f"---\n{head}---\n\n{body}"


def check_page(repo: Repo, path: Path) -> list[str]:
    """Run the repository's own checker; return the rule messages for this page (no IDs)."""
    r = subprocess.run([sys.executable, "scripts/check_okf.py"], cwd=repo.dir, capture_output=True, text=True)
    rel = "/" + path.relative_to(repo.dir / "wiki").as_posix()
    return [line.split(": ", 1)[1] for line in r.stdout.splitlines()
            if line.startswith("ERROR ") and f" {rel}:" in line]


def add_log(repo: Repo, lines: list[str]) -> None:
    if not lines:
        return
    path = repo.dir / "wiki" / "log.md"
    text = path.read_text(encoding="utf-8")
    head = f"## {NOW:%Y-%m-%d}"
    block = "\n".join(lines)
    if f"\n{head}\n" in text:
        text = text.replace(f"\n{head}\n", f"\n{head}\n{block}\n", 1)
    else:
        text = text.replace("# Directory Update Log\n", f"# Directory Update Log\n\n{head}\n{block}\n", 1)
    path.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- main

def main() -> int:
    if MODE not in ("shadow", "live"):
        raise JobError("config: MODE must be shadow or live")
    for d in ("home",):
        (WORK / d).mkdir(parents=True, exist_ok=True)
    drive = Drive()
    log(f"ok   google-token (mode={MODE}, include_filed={INCLUDE_FILED}, max_files={MAX_FILES})")
    inbox = need("DRIVE_INBOX_FOLDER_ID")
    repo = Repo()
    pages = repo.page_ids()
    log(f"ok   knowledge-base cloned: {len(pages)} source page(s)")

    pdf = "mimeType='application/pdf'"
    candidates = [dict(f, where="inbox") for f in drive.children(inbox, pdf)]
    filed = year_folders = None
    if MODE == "live" or INCLUDE_FILED:
        parent = drive.call("GET", f"files/{inbox}", {"fields": "parents"})["parents"][0]
        filed = drive.folder_named(parent, "filed")
        if not filed:
            raise JobError("drive: ai_managed/filed not found next to the inbox")
        year_folders = {y["name"]: y["id"] for y in drive.children(filed, f"mimeType='{FOLDER}'")}
    if INCLUDE_FILED:
        for name in sorted(year_folders):
            candidates += [dict(f, where="filed") for f in drive.children(year_folders[name], pdf)]
    others = len(drive.children(inbox, f"mimeType!='application/pdf' and mimeType!='{FOLDER}'"))

    todo = [f for f in candidates if f["id"] not in pages]
    pending_moves = [f for f in candidates if f["where"] == "inbox" and f["id"] in pages]
    log(f"ok   drive: {sum(f['where'] == 'inbox' for f in candidates)} PDF(s) in inbox, "
        f"{sum(f['where'] == 'filed' for f in candidates)} filed, {len(todo)} without a page, "
        f"{others} non-PDF file(s) ignored")

    created, failed, log_lines, moves = 0, 0, [], []
    for n, f in enumerate(todo[:MAX_FILES], 1):
        try:
            got = read_document(drive, f, n)
            fm, body, title = build_page(f, got)
            year = f"{jst(f['createdTime']).year}"
            path = repo.dir / "wiki" / "sources" / year / f"{f['id']}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(render(fm, body), encoding="utf-8")
            problems = check_page(repo, path)
            if problems:
                path.unlink()
                raise JobError("page failed scripts/check_okf.py: " + "; ".join(problems)[:300])
            created += 1
            uncertain = body.count("（要確認") + body.count("（判読不能）")
            log(f"ok   #{n}: pages={got['read']}/{got['pages']} kind={fm['kind']} uncertain={uncertain} "
                f"manual={fm['status'] == 'draft'} turns={got['turns']} cost_usd={got['cost']}")
            log_lines.append(f"* **Creation**: [{title}](/sources/{year}/{f['id']}.md)")
            if f["where"] == "inbox" and fm["status"] != "draft":
                moves.append((f, title, year))
        except JobError as e:
            failed += 1
            log(f"FAIL #{n}: {e}")
    if len(todo) > MAX_FILES:
        log(f"info {len(todo) - MAX_FILES} file(s) left for the next run")

    add_log(repo, log_lines)
    if log_lines:
        subprocess.run([sys.executable, "scripts/build_index.py"], cwd=repo.dir, check=True, capture_output=True)
        repo.push(f"ingest: add {created} source page(s)")
        log(f"ok   pushed {created} page(s)")

    moved = 0
    if MODE == "live":
        # Files whose page exists from an earlier run but which are still in the inbox.
        for f in pending_moves:
            fm_text = pages[f["id"]].read_text(encoding="utf-8")
            m = re.search(r"^title: (.+)$", fm_text, re.M)
            if m and "\nstatus: draft\n" not in fm_text:
                moves.append((f, yaml.safe_load(m.group(1)), f"{jst(f['createdTime']).year}"))
        for f, title, year in moves:
            try:
                folder = year_folders.get(year)
                if not folder:
                    folder = drive.call("POST", "files", {"fields": "id"},
                                        {"name": year, "mimeType": FOLDER, "parents": [filed]})["id"]
                    year_folders[year] = folder
                drive.call("PATCH", f"files/{f['id']}",
                           {"addParents": folder, "removeParents": ",".join(f["parents"]), "fields": "id,parents"},
                           {"name": f"{title}.pdf"})
                moved += 1
            except JobError as e:
                log(f"FAIL move: {e}")
                failed += 1

    log(f"RESULT: created={created} moved={moved} failed={failed} mode={MODE}")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except JobError as e:
        log(f"FAIL {e}")
        sys.exit(1)
