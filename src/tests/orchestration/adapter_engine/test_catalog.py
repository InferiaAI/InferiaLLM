from unittest.mock import Mock

import pytest

from orchestration.provisioning.engine import catalog
from providers.worker.worker_adapter import WorkerAdapter


def test_core_imports_only_worker(monkeypatch):
    monkeypatch.delenv("INFERIA_COMPUTE_PROVIDERS", raising=False)
    external = Mock()
    external.name = "other"
    worker = Mock()
    worker.name = "worker"
    worker.load.return_value = WorkerAdapter
    monkeypatch.setattr(catalog, "entry_points", lambda group: [external, worker])
    assert catalog.load_providers() == {"worker": WorkerAdapter, "on_prem": WorkerAdapter}
    external.load.assert_not_called()


@pytest.mark.parametrize("value", ["", "unknown", "worker,", "worker,worker", "x.y", "on_prem", "X"])
def test_bad_configuration_is_rejected(value):
    with pytest.raises(catalog.ProviderConfigError):
        catalog.load_providers(value)


def test_preprovisioned_sites_need_no_provider_sdk(tmp_path, monkeypatch):
    path = tmp_path / "sites.yaml"
    path.write_text("rack-a: Mumbai lab\ncloud-b: Private cloud\n")
    monkeypatch.setenv("INFERIA_WORKER_SITES_FILE", str(path))
    enabled = catalog.load_providers("rack-a")
    assert list(enabled) == ["rack-a"]
    site = enabled["rack-a"]
    assert issubclass(site, WorkerAdapter)
    assert site.DISPLAY_NAME == "Mumbai lab"
    assert site.CREDENTIAL_MODE == "none"
    path.write_text("worker: replacement\n")
    with pytest.raises(catalog.ProviderConfigError, match="conflicts"):
        catalog.load_providers("worker")


def test_ambiguous_or_invalid_extensions_rejected(monkeypatch):
    plugin = Mock()
    plugin.name = "compute"
    plugin.load.return_value = object
    entries = [plugin, plugin]
    monkeypatch.setattr(catalog, "entry_points", lambda group: entries)
    with pytest.raises(catalog.ProviderConfigError, match="ambiguous"):
        catalog.load_providers("compute")
    entries.pop()
    with pytest.raises(catalog.ProviderConfigError, match="Invalid compute adapter"):
        catalog.load_providers("compute")
