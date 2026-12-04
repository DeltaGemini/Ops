# SPDX-License-Identifier: AGPL-3.0-or-later
# Scanner worker image: the ops-worker binary on a minimal, non-root base.
#   docker build -f docker/worker.Dockerfile .
#
# The scanner is not in this image. A helper container from the official
# Trivy image, pinned by digest in your compose file, copies the trivy
# binary into a shared volume mounted read-only at /scanner (see
# docs/deploy.md), so the scanner version is the owner's choice.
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
    && mkdir -p /out/cache /out/scanner

FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
COPY --from=build /out/ops-worker /ops-worker
# A named volume mounted here starts out owned by the worker's user.
COPY --from=build --chown=65532:65532 /out/cache /cache
COPY --from=build /out/scanner /scanner
COPY LICENSE /LICENSE
USER 65532:65532
VOLUME ["/cache"]
ENTRYPOINT ["/ops-worker"]
