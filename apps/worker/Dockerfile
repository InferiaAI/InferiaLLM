# syntax=docker/dockerfile:1.6

# ----- builder -----
FROM golang:1.27.5-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS builder

WORKDIR /src
ENV GOTOOLCHAIN=local

# Cache go mod deps.
COPY go.mod go.sum ./
RUN go mod download && go mod verify

# Source.
COPY . .

ARG TARGETARCH=amd64
RUN sh package.sh "$TARGETARCH" /out

# ----- runtime -----
# The NVIDIA runtime injects a dynamically linked nvidia-smi and driver
# libraries. The Go worker itself is static. Model containers run CUDA.
FROM gcr.io/distroless/cc-debian13:latest@sha256:d3060f1f46d2e4b2e11b5dfc1244df4402ec9f3e3cc2ecca5eae6bd1ee76890a
ENV NVIDIA_DRIVER_CAPABILITIES=utility
LABEL org.opencontainers.image.licenses="Apache-2.0"

# The worker needs:
#   - read access to /var/run/docker.sock (mounted at runtime; the socket on
#     the host is typically owned by root:docker, gid varies by distro)
#   - write access to /var/lib/inferia-worker for the persisted token
#
# We run as root so the worker can read the docker.sock without operators
# having to figure out the host docker-group GID. This is acceptable because
# the worker container's sole purpose is to manage other Docker containers —
# anything that compromises the worker already has full docker socket access.
# Use Docker's userns-remap or rootless Docker to get host-side isolation.

WORKDIR /app
COPY --from=builder /out/ /app/

# Token persistence volume mount target.
VOLUME ["/var/lib/inferia-worker"]

EXPOSE 8080

ENTRYPOINT ["/app/worker"]
