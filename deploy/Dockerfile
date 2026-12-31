# syntax=docker/dockerfile:1
# BuildKit skips the sidecar stages unless explicitly selected.
ARG INFERIA_WITH_DEPIN=0

FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS dashboard-build
WORKDIR /dashboard
COPY apps/dashboard/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY apps/dashboard/ ./
RUN npm run build && test -s dist/index.html

FROM node:22-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e AS sidecar-build
WORKDIR /sidecar
COPY src/orchestration/services/depin-sidecar/package*.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY src/orchestration/services/depin-sidecar/ ./
RUN npm run build && npm prune --omit=dev --no-audit --no-fund && test -s dist/server.js

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS python-build
WORKDIR /build
COPY --from=ghcr.io/astral-sh/uv:0.13.8@sha256:5cc1805e2426484abca4ad46ea783bab281fdb225fd82d8ce6d66a81254bac85 /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/opt/inferia UV_PYTHON=3.12 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
COPY pyproject.toml uv.lock MANIFEST.in README.md LICENSE ./
COPY src/ src/
COPY plugins/hosted/ plugins/hosted/
COPY plugins/managed-endpoints/ plugins/managed-endpoints/
COPY --from=dashboard-build /dashboard/dist/ src/dashboard/
RUN rm -rf src/orchestration/services/depin-sidecar && touch src/dashboard/__init__.py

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

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS runtime-0
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 INFERIA_ENV=container \
    PATH="/opt/inferia/bin:/opt/inferia/pulumi/bin:${PATH}"
WORKDIR /app
COPY --from=python-build /opt/inferia /opt/inferia
COPY --chmod=755 deploy/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN useradd --uid 10001 --create-home inferia \
    && install -d -m 0700 -o inferia -g inferia /home/inferia/.kube \
    && install -d -o inferia -g inferia /data /var/lib/inferia/models /var/lib/inferia/pulumi-state \
    && test -s /opt/inferia/lib/python3.12/site-packages/dashboard/index.html \
    && chown inferia /opt/inferia/lib/python3.12/site-packages/dashboard/config.js
ENTRYPOINT ["entrypoint.sh"]

FROM runtime-0 AS runtime-1
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 libatomic1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=sidecar-build /usr/local/bin/node /usr/local/bin/node
COPY --from=sidecar-build /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm && npm --version
WORKDIR /opt/inferia/lib/python3.12/site-packages/orchestration/services/depin-sidecar
COPY --from=sidecar-build /sidecar/package.json ./
COPY --from=sidecar-build /sidecar/dist ./dist
COPY --from=sidecar-build /sidecar/node_modules ./node_modules
WORKDIR /app

FROM runtime-${INFERIA_WITH_DEPIN} AS runtime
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
