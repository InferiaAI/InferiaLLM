#!/bin/bash
set -euo pipefail

TYPE=${SERVICE_TYPE:-unified}
case "$TYPE" in
  unified|api-gateway|inference|orchestration) ;;
  *) echo "Unsupported SERVICE_TYPE: $TYPE" >&2; exit 64 ;;
esac

inferiallm write-dashboard-config

# Use the same credentials and DATABASE_URL fallback as init and migrate.
# A missing schema is expected on first boot. A failed connection or a denied
# query must stop startup instead of silently attempting a privileged init.
python - <<'PY'
import asyncio
import os
from importlib.metadata import entry_points
from pathlib import Path

import asyncpg
from cli.init import _require_env
from orchestration.provisioning.engine.registry import ADAPTER_REGISTRY

if any(cls.CAPABILITIES.requires_sidecar for cls in ADAPTER_REGISTRY.values()):
    import orchestration
    sidecar = Path(orchestration.__file__).parent / "services/depin-sidecar/dist/server.js"
    if not sidecar.is_file():
        raise SystemExit("Rebuild the image with INFERIA_WITH_DEPIN=1 for the selected provider")
extensions = os.getenv("INFERIA_EXTENSIONS")
hosted = extensions is None or "hosted" in (name.strip() for name in extensions.split(","))
if hosted and os.getenv("INFERIA_HOSTED_ENABLED", "").strip().lower() == "true":
    if not entry_points(group="inferia.extensions", name="hosted"):
        raise SystemExit("Include hosted in INFERIA_BUILD_PLUGINS and rebuild the image")

async def schema_present():
    try:
        conn = await asyncpg.connect(
            host=_require_env("PG_HOST"),
            port=int(_require_env("PG_PORT")),
            user=_require_env("INFERIA_DB_USER"),
            password=_require_env("INFERIA_DB_PASSWORD"),
            database=_require_env("INFERIA_DB", allow_empty=True) or "inferia",
            timeout=15,
        )
    except asyncpg.InvalidCatalogNameError:
        return False
    try:
        return await conn.fetchval(
            "SELECT to_regclass('public.organizations') IS NOT NULL", timeout=15
        )
    finally:
        await conn.close()

# Keep provider log output separate from the decision about which CLI to call.
action = "migrate" if asyncio.run(schema_present()) else "init"
os.execlp("inferiallm", "inferiallm", action)
PY

if [[ "$TYPE" == unified ]]; then
    exec inferiallm start
fi
exec inferiallm start "$TYPE"
