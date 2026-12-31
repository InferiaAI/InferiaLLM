"""Verify NosanaAdapter cache attributes are per-instance, not shared."""

from inferia_nosana.nosana_adapter import NosanaAdapter


class TestNosanaInstanceIsolation:
    """_resources_cache and _last_discovery_time must be per-instance."""

    def test_resources_cache_not_shared(self):
        a = NosanaAdapter()
        b = NosanaAdapter()

        a._resources_cache.append({"gpu_type": "A100"})

        assert b._resources_cache == [], (
            "_resources_cache leaked across instances"
        )

    def test_last_discovery_time_not_shared(self):
        a = NosanaAdapter()
        b = NosanaAdapter()

        a._last_discovery_time = 999.0

        assert b._last_discovery_time == 0.0, (
            "_last_discovery_time leaked across instances"
        )

    def test_cache_duration_is_class_constant(self):
        """CACHE_DURATION is an immutable int -- safe to keep class-level."""
        assert NosanaAdapter.CACHE_DURATION == 300
        a = NosanaAdapter()
        assert a.CACHE_DURATION == 300
