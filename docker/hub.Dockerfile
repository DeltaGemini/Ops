# SPDX-License-Identifier: AGPL-3.0-or-later
# Hub image: web UI, API and agent endpoint. Build from the repository root:
#   docker build -f docker/hub.Dockerfile .
# Base images are pinned by digest; update them deliberately. Debian
# security updates are applied on top at build time, so a release includes
# fixes the base image doesn't have yet.

# The web UI is the same on every platform, so build it once on the
# builder's own platform.
FROM --platform=$BUILDPLATFORM node:24-alpine@sha256:da569d43a16b0fb87cfd57abdbf55e8bf7175a19683ebca4328bbddb68061a4c AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY web/ ./
RUN npm run build

FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/hub \
    OPS_DATA_DIR=/data \
    OPS_WEB_DIR=/app/web
WORKDIR /app
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/*
COPY hub/requirements.txt hub/requirements.txt
# pip is only needed to install the requirements. Removing it afterwards also
# removes the copies of other packages it bundles (urllib3, msgpack,
# setuptools), which scanners report and the hub never uses.
RUN pip install --require-hashes --only-binary=:all: -r hub/requirements.txt \
 && pip uninstall -y pip \
 && rm -rf /usr/local/lib/python3.13/ensurepip /usr/local/bin/pip*
COPY hub/ops_hub hub/ops_hub
COPY --from=web /src/web/dist web
COPY LICENSE THIRD_PARTY_NOTICES.md PERMISSIONS.md ./
RUN printf '#!/bin/sh\nexec python -m ops_hub "$@"\n' > /usr/local/bin/ops-hub \
 && chmod 0755 /usr/local/bin/ops-hub \
 && useradd --system --uid 10001 --no-create-home --home-dir /data ops \
 && mkdir -p /data && chown ops /data
USER 10001
VOLUME /data
EXPOSE 8080 8443
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s \
  CMD ["python", "-c", "import os, ssl, urllib.request; p = os.environ.get('OPS_HUB_LISTEN', ':8080').rsplit(':', 1)[1]; t = os.environ.get('OPS_WEB_TLS', 'off').strip().lower() not in ('', 'off'); urllib.request.urlopen(f\"{'https' if t else 'http'}://127.0.0.1:{p}/api/v1/health\", timeout=4, context=ssl._create_unverified_context() if t else None)"]
ENTRYPOINT ["ops-hub"]
CMD ["serve"]
