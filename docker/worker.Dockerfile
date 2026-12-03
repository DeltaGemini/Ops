# SPDX-License-Identifier: AGPL-3.0-or-later
# Scanner worker image: the ops-worker binary plus the Trivy scanner, on a
# minimal, non-root base.
#   docker build -f docker/worker.Dockerfile .
#
# Trivy is pinned by digest and never updated automatically: changing it is
# a reviewed edit of the line below. Never use the compromised releases
# v0.69.4, v0.69.5 or v0.69.6 (CVE-2026-33634); ops-worker refuses to run them.
FROM ghcr.io/aquasecurity/trivy:0.76.2@sha256:8f6bb947dbc528902e11f2f5be52f7b519f6a39d5d148f41166f2040499768fb AS trivy

FROM --platform=$BUILDPLATFORM golang:1.27-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS build
ARG TARGETOS
ARG TARGETARCH
ARG VERSION=dev
WORKDIR /src
COPY agent/go.mod agent/go.sum ./
RUN go mod download && go mod verify
COPY agent/ ./
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH \
    go build -trimpath -ldflags "-s -w -X main.version=${VERSION}" -o /out/ops-worker ./cmd/ops-worker \
    && mkdir -p /out/cache

FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
COPY --from=build /out/ops-worker /ops-worker
COPY --from=trivy /usr/local/bin/trivy /usr/local/bin/trivy
# A named volume mounted here starts out owned by the worker's user.
COPY --from=build --chown=65532:65532 /out/cache /cache
COPY LICENSE /LICENSE
COPY docker/licences/Apache-2.0.txt /licences/trivy-Apache-2.0.txt
USER 65532:65532
VOLUME ["/cache"]
ENTRYPOINT ["/ops-worker"]
