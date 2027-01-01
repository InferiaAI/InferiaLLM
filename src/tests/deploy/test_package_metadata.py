"""The console, worker and optional plugins are released together."""

import json
from pathlib import Path
import tomllib

from packaging.version import Version

from common.version import APP_VERSION


ROOT = Path(__file__).resolve().parents[3]


def test_workspace_packages_match_installed_core():
    license_text = (ROOT / "LICENSE").read_bytes()
    assert (ROOT / "apps/worker/LICENSE").read_bytes() == license_text
    for manifest in [ROOT / "pyproject.toml", *ROOT.glob("plugins/*/pyproject.toml")]:
        package = tomllib.loads(manifest.read_text())["project"]
        assert package["version"] == APP_VERSION, manifest
        assert package["license"] == "Apache-2.0", manifest
        assert manifest.with_name("LICENSE").read_bytes() == license_text, manifest
        if manifest.parent != ROOT:
            assert f"inferiallm=={APP_VERSION}" in package["dependencies"], manifest


def test_node_packages_match_core_and_lockfiles():
    for directory in ("apps/dashboard", "plugins/nosana/inferia_nosana/service"):
        manifest = json.loads((ROOT / directory / "package.json").read_text())
        lock = json.loads((ROOT / directory / "package-lock.json").read_text())
        assert manifest["private"] is True
        assert manifest["license"] == "Apache-2.0"
        assert Version(manifest["version"]) == Version(APP_VERSION)
        for field in ("name", "version", "license"):
            assert lock["packages"][""][field] == manifest[field], directory
        assert lock["version"] == manifest["version"]


def test_independent_customer_and_console_packages_ship_the_same_brand():
    logo = ROOT / "apps/dashboard/public/logo.svg"
    portal = ROOT / "plugins/hosted/inferia_hosted/static/logo.svg"
    assert portal.read_bytes() == logo.read_bytes()
