# syntax=docker/dockerfile:1
# Accept the legacy build argument for existing installations.
ARG INFERIA_WITH_DEPIN=0
ARG INFERIA_WITH_NOSANA=${INFERIA_WITH_DEPIN}

FROM node:26-bookworm-slim@sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214 AS dashboard-build
WORKDIR /dashboard
COPY apps/dashboard/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY apps/dashboard/ ./
RUN npm run build && test -s dist/index.html

FROM node:26-bookworm-slim@sha256:91800df00693b328158b9ed5ed77eb28d63afdba500fed37789eed57dc17e214 AS nosana-build
WORKDIR /sidecar
COPY plugins/nosana/inferia_nosana/service/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY plugins/nosana/inferia_nosana/service/ ./
RUN npm run build && npm prune --omit=dev --no-audit --no-fund && test -s dist/server.js

FROM python:3.15-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017 AS python-build
WORKDIR /build
COPY --from=ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/inferia UV_PYTHON=/usr/local/bin/python UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY pyproject.toml uv.lock MANIFEST.in README.md LICENSE ./
COPY src/ src/
COPY plugins/hosted/ plugins/hosted/
COPY plugins/managed-endpoints/ plugins/managed-endpoints/
COPY plugins/nosana/ plugins/nosana/
COPY --from=dashboard-build /dashboard/dist/ src/dashboard/
RUN touch src/dashboard/__init__.py

ARG INFERIA_WITH_NOSANA

ARG INFERIA_BUILD_EXTRAS=""
ARG INFERIA_BUILD_PLUGINS=""
# Only allow local packages and published runtime extras. Never pass arbitrary
# URLs, paths, pip flags or shell commands from the Compose environment.
RUN --mount=type=cache,target=/root/.cache/uv python - <<'PY'
import os
import subprocess

def select(key, allowed):
    values = {v.strip() for v in os.getenv(key, "").split(",") if v.strip()}
    unknown = values - allowed
    if unknown:
        raise SystemExit(f"Unknown {key}: {sorted(unknown)}")
    return sorted(values)

extras = select("INFERIA_BUILD_EXTRAS", {"k8s", "aws", "gcp", "azure", "all-providers"})
plugins = select("INFERIA_BUILD_PLUGINS", {"hosted", "managed-endpoints"})
with_nosana = os.environ.get("INFERIA_WITH_NOSANA", "0")
if with_nosana not in {"0", "1"}:
    raise SystemExit("INFERIA_WITH_NOSANA must be 0 or 1")
if with_nosana == "1":
    plugins.append("nosana")
run = subprocess.check_call
# Build with the pinned tools, then remove them from the runtime environment.
run(["uv", "sync", "--locked", "--no-install-workspace", "--only-group", "build"])
options = ["--package", "inferiallm"]
for plugin in plugins:
    options.extend(["--package", "inferia-" + plugin])
for extra in extras:
    options.extend(["--extra", extra])
run(["uv", "sync", "--locked", "--no-editable", "--no-build-isolation",
     "--no-default-groups", *options])
run(["uv", "pip", "check", "--python", "/opt/inferia/bin/python"])
if set(extras) - {"k8s"}:
    # Install the CLI matching the SDK only for Pulumi-backed adapters.
    run(["apt-get", "update"])
    run(["apt-get", "install", "-y", "--no-install-recommends", "curl"])
    run(["/opt/inferia/bin/python", "-c",
         "from pulumi.automation import PulumiCommand; PulumiCommand.install(root='/opt/inferia/pulumi')"])
PY

FROM python:3.15-slim-bookworm@sha256:d774b04182cb28e408cc2857045ca7de23fcd4e813e901ea7c7038c0f43c8017 AS runtime-0
LABEL org.opencontainers.image.licenses="Apache-2.0"
COPY LICENSE /usr/share/doc/inferiallm/LICENSE
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 INFERIA_ENV=container \
    PATH="/opt/inferia/bin:/opt/inferia/pulumi/bin:${PATH}"
WORKDIR /app
COPY --from=python-build /opt/inferia /opt/inferia
COPY --chmod=755 deploy/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN ln -s "$(/opt/inferia/bin/python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')" /opt/inferia/site-packages \
    && useradd --uid 10001 --create-home inferia \
    && install -d -m 0700 -o inferia -g inferia /home/inferia/.kube \
    && install -d -o inferia -g inferia /data /var/lib/inferia/models /var/lib/inferia/pulumi-state \
    && test -s /opt/inferia/site-packages/dashboard/index.html \
    && chown inferia /opt/inferia/site-packages/dashboard/config.js
ENTRYPOINT ["entrypoint.sh"]

FROM runtime-0 AS runtime-1
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 libatomic1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=nosana-build /usr/local/bin/node /usr/local/bin/node
RUN node --version
WORKDIR /opt/inferia/site-packages/inferia_nosana/service
COPY --from=nosana-build /sidecar/package.json ./
COPY --from=nosana-build /sidecar/dist ./dist
COPY --from=nosana-build /sidecar/node_modules ./node_modules
WORKDIR /app

FROM runtime-${INFERIA_WITH_NOSANA} AS runtime
USER inferia

FROM runtime AS api-gateway
LABEL service="api-gateway"
ENV SERVICE_TYPE=api-gateway
EXPOSE 8000

FROM runtime AS inference
LABEL service="inference"
ENV SERVICE_TYPE=inference
EXPOSE 8001

FROM runtime AS orchestration
LABEL service="orchestration"
ENV SERVICE_TYPE=orchestration
EXPOSE 8080 50051

FROM runtime AS unified
LABEL service="unified"
EXPOSE 8000 8080
