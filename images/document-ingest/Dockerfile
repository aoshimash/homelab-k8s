# Image for the document-ingest CronJob (k8s/apps/document-ingest).
# Tools only: the job's script and prompt come from a ConfigMap, so changing
# them needs no rebuild. Built by .github/workflows/document-ingest-image.yaml.
FROM docker.io/library/node:24-bookworm-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202

LABEL org.opencontainers.image.source="https://github.com/aoshimash/homelab-k8s" \
      org.opencontainers.image.description="Claude Code with poppler, git and Python for the document-ingest job"

# poppler-utils: pdftoppm and pdfinfo render PDF pages for the model to read.
# git and openssh-client: push wiki pages to the knowledge-base repository.
# python3-yaml: the job script and the repository's check scripts.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates git openssh-client poppler-utils python3 python3-yaml \
 && rm -rf /var/lib/apt/lists/*

# renovate: datasource=npm depName=@anthropic-ai/claude-code
ARG CLAUDE_CODE_VERSION=2.1.332
RUN npm install -g --no-fund --no-audit "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
 && npm cache clean --force

ENV DISABLE_AUTOUPDATER=1 \
    CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1

# The image's `node` user (uid 1000).
USER node
WORKDIR /work
