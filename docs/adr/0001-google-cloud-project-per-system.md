# 0001. One Google Cloud project per system

- **Date**: 2026-12-13
- **Status**: Accepted

## Context

The knowledge base reads and files documents in Google Drive, so its nightly job
needs a Google OAuth client, and an OAuth client lives in a Google Cloud project.
It is the first part of this homelab to need one. Later systems (a calendar
integration, for example) may need their own, so the question is how much one
project should cover.

Some settings belong to the project and not to the OAuth client:

- The consent screen: app name, audience and publishing status. An External app
  in "Testing" gets refresh tokens that expire after 7 days
  ([Using OAuth 2.0](https://developers.google.com/identity/protocols/oauth2)),
  so this setting decides whether an unattended job keeps working.
- The cap of 100 users for unverified apps, which lasts for the life of the
  project and cannot be reset
  ([Manage App Audience](https://support.google.com/cloud/answer/15549945)).
- The set of enabled APIs.

A project ID is permanent. The display name can be changed at any time
([Creating and managing projects](https://docs.cloud.google.com/resource-manager/docs/creating-managing-projects)).

## Options

1. **One project for the whole homelab**, with one OAuth client per use.
2. **One project per system**, where a system is a set of jobs that work on the
   same data with the same permissions and are retired together.
3. **One project per job** (ingest, update, check, ...).

## Decision

Option 2. The knowledge base is one system, so all its jobs share one project.

- **Name**: `homelab-<system>`, in lowercase with hyphens and no spaces, for both
  the project ID and the display name. The knowledge base is
  `homelab-knowledge-base`. Where Google generates the ID, only the display name
  follows this rule.
- **OAuth clients** are named after the job that uses them, e.g. `document-ingest`.

Why not the others:

- **Option 1** works, and needs the least setup: what a token can do is limited by
  the scopes it was granted, not by the project, so a calendar token could not read
  Drive even in a shared project. It was rejected because the project-level settings
  above would be shared. Changing the audience or publishing status for one system
  would change it for all of them, and a system could not be retired by deleting its
  project.
- **Option 3** adds a consent and a token for every job without separating anything:
  the jobs use the same Drive data with the same scope. The first project was named
  `homelab-document-ingest` after one job, which did not describe the updating and
  checking the same system does.

This matches the rule for Cloudflare R2 in `AGENTS.md`, where each component has its
own bucket and token so that removing one never affects another.

## Consequences

- Each new system that needs a Google API costs one more project and one more
  consent screen setup, done by hand in the console.
- Before adding an OAuth client to an existing project, check that it belongs to the
  same system. If it works on other data or needs other permissions, create a project.
- Removing a system includes deleting its project.
