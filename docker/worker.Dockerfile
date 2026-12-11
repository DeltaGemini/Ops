# SPDX-License-Identifier: AGPL-3.0-or-later
# Scanner worker image: the ops-worker binary on a minimal, non-root base.
#   docker build -f docker/worker.Dockerfile .
#
# The scanner is not in this image. A helper container from the official
# Trivy image, pinned by digest in your compose file, copies the trivy
# binary into a shared volume mounted read-only at /scanner (see
# docs/deploy.md), so the scanner version is the owner's choice.
FROM --platform=$BUILDPLATFORM golang:1.27-alpine@sha256:cf2fc05a29c7c40e7e14c6528ed5ca016d2b82daa1104c8004d9679589c7ed4d AS build
ARG TARGETOS
ARG TARGETARCH
ARG VERSION=dev
WORKDIR /src
COPY agent/go.mod agent/go.sum ./
RUN go mod download && go mod verify
COPY agent/ ./
RUN CGO_ENABLED=0 GOOS=$TARGETOS GOARCH=$TARGETARCH \
    go build -trimpath -ldflags "-s -w -X main.version=${VERSION}" -o /out/ops-worker ./cmd/ops-worker \
    && mkdir -p /out/cache /out/scanner

FROM gcr.io/distroless/static-debian13:nonroot@sha256:8ce6dd87e9823c5b48dcfb2c8604714ccb351ce59607327bcc4957448da279b5
COPY --from=build /out/ops-worker /ops-worker
# A named volume mounted here starts out owned by the worker's user.
COPY --from=build --chown=65532:65532 /out/cache /cache
COPY --from=build /out/scanner /scanner
COPY LICENSE /LICENSE
USER 65532:65532
VOLUME ["/cache"]
ENTRYPOINT ["/ops-worker"]
