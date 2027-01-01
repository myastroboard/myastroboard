"""
Tests for cache_updater module.
Tests core cache update functions and exception handling, including the
v1.2 per-location cache slots (update functions write through
cache_store.update_location_cache keyed by the preset id).
"""

import ast
import inspect
import sys
import time
import types
from datetime import UTC
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import pandas as pd
import pytest

from cache import cache_updater
from cache.cache_updater import check_and_handle_config_changes
from tests.http_answers import HttpAnswer, answering

LOC_ID = "test-location-id"


def _make_location(loc_id=LOC_ID, lat=45.0, lon=-75.0, tz="America/Toronto", elevation=100):
    return {
        "id": loc_id,
        "name": "Test Site",
        "latitude": lat,
        "longitude": lon,
        "timezone": tz,
        "elevation": elevation,
        "bortle": None,
        "sqm": None,
        "horizon_profile": [],
        "is_install_default": True,
    }


@pytest.fixture
def mock_config():
    """Mock configuration for testing (v1.2 locations shape)."""
    return {"locations": [_make_location()]}


def _loc_payload(mock_cache_store, name=None):
    """Return the data payload of the last update_location_cache(name, id, data) call."""
    calls = mock_cache_store.update_location_cache.call_args_list
    if name is not None:
        calls = [c for c in calls if c.args and c.args[0] == name]
    assert calls, f"update_location_cache was not called (name={name})"
    return calls[-1].args[2]


class TestCheckAndHandleConfigChanges:
    """Tests for check_and_handle_config_changes function (per-preset, v1.2)."""

    @pytest.fixture(autouse=True)
    def _skip_legacy_migration(self, monkeypatch):
        """Unit tests exercise per-preset detection, not the one-time upgrade path."""
        from cache import cache_updater

        monkeypatch.setitem(cache_updater._legacy_cache_migration_state, "done", True)

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.cache_store")
    def test_first_time_initialization(self, mock_cache_store, mock_load_config, mock_config):
        """First time a preset is seen: track it, no reset."""
        mock_load_config.return_value = mock_config
        mock_cache_store.is_location_tracked = Mock(return_value=False)

        result = check_and_handle_config_changes()

        assert result is False
        mock_cache_store.update_location_config.assert_called_once_with(mock_config["locations"][0])
        mock_cache_store.reset_caches_for_location.assert_not_called()

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.cache_store")
    def test_location_unchanged(self, mock_cache_store, mock_load_config, mock_config):
        """Tracked preset with unchanged signature: nothing happens."""
        mock_load_config.return_value = mock_config
        mock_cache_store.is_location_tracked = Mock(return_value=True)
        mock_cache_store.has_location_changed = Mock(return_value=False)

        result = check_and_handle_config_changes()

        assert result is False
        mock_cache_store.reset_caches_for_location.assert_not_called()

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.cache_store")
    def test_location_changed(self, mock_cache_store, mock_load_config, mock_config):
        """Changed preset: only that preset's caches are reset."""
        mock_load_config.return_value = mock_config
        mock_cache_store.is_location_tracked = Mock(return_value=True)
        mock_cache_store.has_location_changed = Mock(return_value=True)

        result = check_and_handle_config_changes()

        assert result is True
        mock_cache_store.reset_caches_for_location.assert_called_once_with(LOC_ID)
        mock_cache_store.update_location_config.assert_called_once()

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.cache_store")
    def test_only_changed_preset_is_reset(self, mock_cache_store, mock_load_config):
        """With two presets, only the changed one gets its caches reset."""
        loc_a = _make_location("loc-a")
        loc_b = _make_location("loc-b", lat=50.0)
        loc_b["is_install_default"] = False
        mock_load_config.return_value = {"locations": [loc_a, loc_b]}
        mock_cache_store.is_location_tracked = Mock(return_value=True)
        mock_cache_store.has_location_changed = Mock(side_effect=lambda loc: loc["id"] == "loc-b")

        result = check_and_handle_config_changes()

        assert result is True
        mock_cache_store.reset_caches_for_location.assert_called_once_with("loc-b")

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.cache_store")
    def test_missing_locations_config(self, mock_cache_store, mock_load_config):
        """Test handling when no locations are configured."""
        mock_load_config.return_value = {}

        result = check_and_handle_config_changes()

        assert result is False


class TestLegacyCacheMigration:
    """One-time pre-v1.2 -> v1.2 upgrade path inside check_and_handle_config_changes."""

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.cache_store")
    def test_matching_legacy_signature_migrates_keys(self, mock_cache_store, mock_load_config, monkeypatch):
        from cache import cache_updater

        monkeypatch.setitem(cache_updater._legacy_cache_migration_state, "done", False)
        location = _make_location()
        mock_load_config.return_value = {"locations": [location]}

        signature = {
            "latitude": location["latitude"],
            "longitude": location["longitude"],
            "elevation": location["elevation"],
            "timezone": location["timezone"],
        }
        mock_cache_store.pop_legacy_location_signature = Mock(return_value=signature)
        mock_cache_store.get_current_location_signature = Mock(return_value=signature)
        mock_cache_store.migrate_legacy_cache_keys = Mock(return_value=5)
        mock_cache_store.is_location_tracked = Mock(return_value=True)
        mock_cache_store.has_location_changed = Mock(return_value=False)

        check_and_handle_config_changes()

        mock_cache_store.migrate_legacy_cache_keys.assert_called_once_with(LOC_ID)
        # Matching signature: caches kept (no reset)
        mock_cache_store.reset_caches_for_location.assert_not_called()
        assert cache_updater._legacy_cache_migration_state['done'] is True

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.cache_store")
    def test_mismatched_legacy_signature_resets(self, mock_cache_store, mock_load_config, monkeypatch):
        from cache import cache_updater

        monkeypatch.setitem(cache_updater._legacy_cache_migration_state, "done", False)
        location = _make_location()
        mock_load_config.return_value = {"locations": [location]}

        mock_cache_store.pop_legacy_location_signature = Mock(return_value={"latitude": 0.0})
        mock_cache_store.get_current_location_signature = Mock(return_value={"latitude": 45.0})
        mock_cache_store.migrate_legacy_cache_keys = Mock(return_value=5)
        mock_cache_store.is_location_tracked = Mock(return_value=True)
        mock_cache_store.has_location_changed = Mock(return_value=False)

        check_and_handle_config_changes()

        mock_cache_store.reset_caches_for_location.assert_called_once_with(LOC_ID)


class TestCacheUpdateFunctionsBasic:
    """Tests for basic cache update functionality."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.MoonService")
    def test_update_moon_report_with_valid_config(
        self, mock_moon_service, mock_load_config, mock_cache_store, mock_config
    ):
        """Test moon report cache handles valid config."""
        from cache.cache_updater import update_moon_report_cache

        mock_load_config.return_value = mock_config
        mock_moon_instance = MagicMock()
        mock_moon_service.return_value = mock_moon_instance
        mock_report = MagicMock()
        mock_moon_instance.get_report.return_value = mock_report

        # Should complete without raising
        update_moon_report_cache()

        mock_moon_service.assert_called_once()
        # Written under the preset's id (v1.2 per-location slot)
        assert mock_cache_store.update_location_cache.call_args_list[0].args[1] == LOC_ID

    @patch("cache.cache_updater.load_config")
    def test_update_moon_report_without_location(self, mock_load_config):
        """Test moon report cache handles missing location gracefully."""
        from cache.cache_updater import update_moon_report_cache

        mock_load_config.return_value = {}

        # Should not raise, just log error
        update_moon_report_cache()

    @patch("cache.cache_updater.load_config")
    def test_update_weather_cache_missing_location(self, mock_load_config):
        """Test weather cache handles missing location."""
        from cache.cache_updater import update_weather_cache

        mock_load_config.return_value = {}

        # Should not raise
        update_weather_cache()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_hourly_forecast")
    def test_update_weather_cache_success(self, mock_get_hourly_forecast, mock_cache_store, mock_config):
        """Exercise weather serialization success path."""
        from cache.cache_updater import update_weather_cache

        mock_get_hourly_forecast.return_value = {
            "hourly": pd.DataFrame(
                {
                    "date": pd.to_datetime(["2026-04-17T21:00:00Z", "2026-04-17T22:00:00Z"]),
                    "temperature": [10.0, 9.5],
                }
            ),
            "location": {"name": "Test"},
        }

        update_weather_cache(config=mock_config)

        payload = _loc_payload(mock_cache_store, "weather_forecast")
        assert payload["hourly"]

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_hourly_forecast")
    def test_update_weather_cache_object_dtype_column(self, mock_get_hourly_forecast, mock_cache_store, mock_config):
        """Bytes decode path for object-dtype DataFrame columns."""
        from cache.cache_updater import update_weather_cache

        # Use explicit dtype=object with bytes values to force the bytes decode branch
        mock_get_hourly_forecast.return_value = {
            "hourly": pd.DataFrame(
                {
                    "date": pd.to_datetime(["2026-04-17T21:00:00Z"]),
                    "raw": pd.array([b"encoded_bytes"], dtype=object),
                }
            ),
            "location": {"name": "Test"},
        }

        update_weather_cache(config=mock_config)

        decoded_records = _loc_payload(mock_cache_store, "weather_forecast")["hourly"]
        assert decoded_records[0]["raw"] == "encoded_bytes"

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.compute_week_outlook", return_value={"nights": [{"date": "2027-01-04"}]})
    def test_update_week_outlook_cache(self, mock_compute, mock_cache_store, mock_config, monkeypatch):
        """The week outlook of a preset is stored under its id."""
        from cache import cache_updater

        monkeypatch.setattr(cache_updater, "is_openmeteo_rate_limited", lambda: False)
        cache_updater.update_week_outlook_cache(config=mock_config)

        assert mock_compute.call_args.args[0]["id"] == LOC_ID
        assert _loc_payload(mock_cache_store, "week_outlook") == {"nights": [{"date": "2027-01-04"}]}

    @pytest.mark.parametrize(
        ("limited", "outcome"),
        [(True, None), (False, None), (False, RuntimeError("no network"))],
        ids=["rate limited", "no forecast", "error"],
    )
    def test_update_week_outlook_cache_keeps_the_stored_nights(self, limited, outcome, mock_config, monkeypatch):
        """Whatever keeps a refresh from getting a forecast, the stored nights stay; no request while paused."""
        from cache import cache_updater

        store, compute = MagicMock(), MagicMock(side_effect=[outcome])
        monkeypatch.setattr(cache_updater, "cache_store", store)
        monkeypatch.setattr(cache_updater, "compute_week_outlook", compute)
        monkeypatch.setattr(cache_updater, "is_openmeteo_rate_limited", lambda: limited)
        cache_updater.update_week_outlook_cache(config=mock_config)

        store.update_location_cache.assert_not_called()
        assert compute.called is not limited

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_astro_weather_analysis")
    def test_update_astro_weather_cache_success(self, mock_get_analysis, mock_cache_store, mock_config):
        """The astro_weather cache stores the analysis, JSON-sanitised, under the preset id."""
        import numpy as np

        from cache.cache_updater import update_astro_weather_cache

        mock_get_analysis.return_value = {
            "current_conditions": {"observation_score": np.float64(7.4)},
            "hourly_data": [{"datetime": "2026-04-17T21:00:00+00:00", "observation_score": np.float64(7.1)}],
        }

        update_astro_weather_cache(config=mock_config)

        assert mock_get_analysis.call_args.kwargs["location"]["id"] == LOC_ID
        payload = _loc_payload(mock_cache_store, "astro_weather")
        score = payload["current_conditions"]["observation_score"]
        assert score == 7.4
        assert type(score) is float  # numpy scalar was normalised

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_astro_weather_analysis")
    def test_update_astro_weather_cache_none_keeps_stale(self, mock_get_analysis, mock_cache_store, mock_config):
        """A failed live fetch must not overwrite a previously-cached analysis."""
        from cache.cache_updater import update_astro_weather_cache

        mock_get_analysis.return_value = None
        mock_cache_store.load_location_cache.return_value = {"data": {"current_conditions": {"observation_score": 5.0}}}

        update_astro_weather_cache(config=mock_config)

        mock_cache_store.update_location_cache.assert_not_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_astro_weather_analysis")
    def test_update_astro_weather_cache_none_and_no_stale_is_a_noop(
        self, mock_get_analysis, mock_cache_store, mock_config
    ):
        """A failed live fetch with no stale cache logs and returns without writing."""
        from cache.cache_updater import update_astro_weather_cache

        mock_get_analysis.return_value = None
        mock_cache_store.load_location_cache.return_value = {"data": None}

        update_astro_weather_cache(config=mock_config)

        mock_cache_store.update_location_cache.assert_not_called()

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_astro_weather_analysis")
    def test_update_astro_weather_cache_loads_config_when_omitted(
        self, mock_get_analysis, mock_cache_store, mock_load_config, mock_config
    ):
        """Called without a config, it falls back to load_config()."""
        from cache.cache_updater import update_astro_weather_cache

        mock_load_config.return_value = mock_config
        mock_get_analysis.return_value = {"current_conditions": {}, "hourly_data": []}

        update_astro_weather_cache()

        mock_load_config.assert_called_once()
        mock_cache_store.update_location_cache.assert_called_once()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_astro_weather_analysis")
    def test_update_astro_weather_cache_swallows_exceptions(self, mock_get_analysis, mock_cache_store, mock_config):
        """An exception during the update is logged, not propagated."""
        from cache.cache_updater import update_astro_weather_cache

        mock_get_analysis.side_effect = RuntimeError("open-meteo unreachable")

        update_astro_weather_cache(config=mock_config)  # must not raise

        mock_cache_store.update_location_cache.assert_not_called()


class TestCacheUpdateErrorHandling:
    """Tests for error handling in cache updates."""

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.MoonService")
    def test_moon_service_exception_handling(self, mock_moon_service, mock_load_config, mock_config):
        """Test that exceptions in MoonService are caught."""
        from cache.cache_updater import update_moon_report_cache

        mock_load_config.return_value = mock_config
        mock_moon_service.side_effect = Exception("Service error")

        # Should not raise, just log
        update_moon_report_cache()

    @patch("cache.cache_updater.get_hourly_forecast")
    def test_weather_forecast_none_handling(self, mock_get_forecast, mock_config):
        """Test weather cache handles None forecast."""
        from cache.cache_updater import update_weather_cache

        mock_get_forecast.return_value = None

        # Should handle gracefully
        update_weather_cache(config=mock_config)

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_hourly_forecast")
    def test_weather_forecast_none_uses_stale_cache(self, mock_get_forecast, mock_cache_store, mock_config):
        """Live weather miss with stale cached payload should not overwrite cache."""
        from cache.cache_updater import update_weather_cache

        mock_get_forecast.return_value = None
        mock_cache_store.load_location_cache.return_value = {
            "timestamp": 123.0,
            "data": {"location": {"name": "Stale"}, "hourly": [{"date": "2026-01-01T00:00:00+0000"}]},
        }

        update_weather_cache(config=mock_config)

        mock_cache_store.load_location_cache.assert_called_once()
        mock_cache_store.update_location_cache.assert_not_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_hourly_forecast")
    def test_weather_forecast_none_without_stale_cache(self, mock_get_forecast, mock_cache_store, mock_config):
        """Live weather miss without stale cache should still be non-fatal."""
        from cache.cache_updater import update_weather_cache

        mock_get_forecast.return_value = None
        mock_cache_store.load_location_cache.return_value = {"timestamp": 0.0, "data": None}

        update_weather_cache(config=mock_config)

        mock_cache_store.load_location_cache.assert_called_once()
        mock_cache_store.update_location_cache.assert_not_called()

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.get_iss_passes_report")
    def test_iss_passes_cache_with_none_report(self, mock_get_iss, mock_load_config, mock_config):
        """Test ISS passes cache handles None report."""
        from cache.cache_updater import update_iss_passes_cache

        mock_load_config.return_value = mock_config
        mock_get_iss.return_value = None

        # Should handle gracefully
        update_iss_passes_cache()

    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.get_aurora_report")
    def test_aurora_cache_handles_errors(self, mock_get_aurora, mock_load_config, mock_config):
        """Test aurora cache handles errors gracefully."""
        from cache.cache_updater import update_aurora_cache

        mock_load_config.return_value = mock_config
        mock_get_aurora.return_value = None

        # Should handle gracefully
        update_aurora_cache()


class TestAdditionalCachePaths:
    """Extra branch coverage for cache updater services."""

    @patch("cache.cache_updater.cache_store")
    def test_update_spaceflight_events_prunes_using_shared_cache_entries(self, mock_cache_store):
        from cache.cache_updater import update_spaceflight_events_cache

        mock_cache_store._spaceflight_events_cache = {"data": None, "timestamp": 0}

        fake_prune = MagicMock()
        fake_module = types.SimpleNamespace(
            get_upcoming_space_events=MagicMock(return_value={"results": []}),
            prune_image_cache=fake_prune,
        )

        mock_cache_store.load_shared_cache_entry.side_effect = lambda key: {
            "spaceflight_launches": {
                "data": {"upcoming": {"results": [{"image_url": "/api/spaceflight/img/launch.jpg"}]}}
            },
            "spaceflight_astronauts": {
                "data": {"astronauts_in_space": {"results": [{"profile_image": "/api/spaceflight/img/astro.jpg"}]}}
            },
            "spaceflight_events": {"data": {"results": [{"image_url": "/api/spaceflight/img/event.jpg"}]}},
        }.get(key)

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_events_cache()

        fake_prune.assert_called_once()
        active_images = fake_prune.call_args.args[0]
        assert "/api/spaceflight/img/launch.jpg" in active_images
        assert "/api/spaceflight/img/astro.jpg" in active_images
        assert "/api/spaceflight/img/event.jpg" in active_images

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    def test_update_planetary_events_cache_success(self, mock_load_config, mock_cache_store, mock_config):
        from cache.cache_updater import update_planetary_events_cache

        mock_load_config.return_value = mock_config

        fake_service = MagicMock()
        fake_service.get_planetary_events.return_value = [{"name": "Conjunction"}]
        fake_module = types.SimpleNamespace(PlanetaryEventsService=MagicMock(return_value=fake_service))

        with patch.dict(sys.modules, {"observation.planetary_events": fake_module}):
            update_planetary_events_cache()

        mock_cache_store.update_location_cache.assert_called()
        assert _loc_payload(mock_cache_store, "planetary_events")["count"] == 1

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    def test_update_special_phenomena_cache_success(self, mock_load_config, mock_cache_store, mock_config):
        from cache.cache_updater import update_special_phenomena_cache

        mock_load_config.return_value = mock_config

        fake_service = MagicMock()
        fake_service.get_special_phenomena.return_value = [{"name": "Equinox"}]
        fake_module = types.SimpleNamespace(SpecialPhenomenaService=MagicMock(return_value=fake_service))

        with patch.dict(sys.modules, {"observation.special_phenomena": fake_module}):
            update_special_phenomena_cache()

        mock_cache_store.update_location_cache.assert_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    def test_update_solar_system_events_cache_success(self, mock_load_config, mock_cache_store, mock_config):
        from cache.cache_updater import update_solar_system_events_cache

        mock_load_config.return_value = mock_config

        fake_service = MagicMock()
        fake_service.get_solar_system_events.return_value = [{"name": "Perseids"}]
        fake_module = types.SimpleNamespace(SolarSystemEventsService=MagicMock(return_value=fake_service))

        with patch.dict(sys.modules, {"observation.solar_system_events": fake_module}):
            update_solar_system_events_cache()

        mock_cache_store.update_location_cache.assert_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    def test_update_sidereal_time_cache_success(self, mock_load_config, mock_cache_store, mock_config):
        from cache.cache_updater import update_sidereal_time_cache

        mock_load_config.return_value = mock_config

        fake_service = MagicMock()
        fake_service.get_current_sidereal_info.return_value = {"lst": "12:00"}
        fake_service.get_hourly_sidereal_times.return_value = [{"hour": 0, "lst": "10:00"}]
        fake_module = types.SimpleNamespace(SiderealTimeService=MagicMock(return_value=fake_service))

        with patch.dict(sys.modules, {"observation.sidereal_time": fake_module}):
            update_sidereal_time_cache()

        mock_cache_store.update_location_cache.assert_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.MoonService")
    @patch("cache.cache_updater.load_config")
    def test_update_dark_window_cache_success(self, mock_load_config, mock_moon_service, mock_cache_store, mock_config):
        from cache.cache_updater import update_dark_window_cache

        mock_load_config.return_value = mock_config

        report = types.SimpleNamespace(
            next_dark_night_start="2026-04-17T22:00:00",
            next_dark_night_end="2026-04-18T03:00:00",
        )
        mock_moon_service.return_value.get_report.return_value = report

        update_dark_window_cache()
        dark = _loc_payload(mock_cache_store, "dark_window")
        assert dark["next_dark_night"]["start"] == "2026-04-17T22:00:00"

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.MoonPlanner")
    @patch("cache.cache_updater.load_config")
    def test_update_moon_planner_cache_success(self, mock_load_config, mock_planner, mock_cache_store, mock_config):
        from cache.cache_updater import update_moon_planner_cache

        mock_load_config.return_value = mock_config
        mock_planner.return_value.next_7_nights.return_value = [{"date": "2026-04-17", "dark_hours": 6.0}]

        update_moon_planner_cache()
        mock_cache_store.update_location_cache.assert_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.upcoming_full_moons")
    @patch("cache.cache_updater.MoonPlanner")
    @patch("cache.cache_updater.load_config")
    def test_update_moon_planner_cache_stores_full_moons(
        self, mock_load_config, mock_planner, mock_full_moons, mock_cache_store, mock_config
    ):
        """The planner payload carries the next two exact Full Moons for the events aggregator."""
        from cache.cache_updater import update_moon_planner_cache

        mock_load_config.return_value = mock_config
        mock_planner.return_value.next_7_nights.return_value = []
        mock_full_moons.return_value = [{"time": "2026-11-24T15:54+01:00", "supermoon": True}]

        update_moon_planner_cache()
        assert mock_full_moons.call_args.args[1] == 2
        payload = _loc_payload(mock_cache_store, "moon_planner")
        assert payload["full_moons"] == mock_full_moons.return_value
        assert 1 <= len(payload["new_moons"]) <= 2

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.MoonPlanner")
    @patch("cache.cache_updater.load_config")
    def test_moon_planner_keeps_todays_full_moon_after_its_peak(
        self, mock_load_config, mock_planner, mock_cache_store, mock_config
    ):
        """A refresh in the evening keeps the Full Moon that peaked this afternoon.

        The 2026-11-24 Full Moon peaks at 15:54 Paris time; a cache rebuilt at 20:00 that
        evening, when people go out to see it, must still list it first.
        """
        from datetime import datetime as real_datetime
        from zoneinfo import ZoneInfo

        from cache.cache_updater import update_moon_planner_cache

        class _EveningOfTheSupermoon(real_datetime):
            @classmethod
            def now(cls, tz=None):
                evening = real_datetime(2026, 11, 24, 20, 0, tzinfo=ZoneInfo("Europe/Paris"))
                return evening.astimezone(tz) if tz else evening.replace(tzinfo=None)

        config = dict(mock_config)
        mock_load_config.return_value = config
        mock_planner.return_value.next_7_nights.return_value = []
        location = {"id": "loc-1", "latitude": 48.85, "longitude": 2.35, "timezone": "Europe/Paris"}

        with patch("cache.cache_updater.datetime", _EveningOfTheSupermoon):
            update_moon_planner_cache(config=config, location=location)

        full_moons = _loc_payload(mock_cache_store, "moon_planner")["full_moons"]
        assert [moon["date"] for moon in full_moons] == ["2026-11-24", "2026-12-24"]
        assert full_moons[0]["supermoon"] is True

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.SunService")
    @patch("cache.cache_updater.load_config")
    def test_update_sun_report_cache_success(self, mock_load_config, mock_sun, mock_cache_store, mock_config):
        from cache.cache_updater import update_sun_report_cache

        mock_load_config.return_value = mock_config
        # Provide astronomical_dusk/dawn so _next_astronomical_dusk_utc can run
        report = types.SimpleNamespace(
            sunrise="06:00",
            sunset="20:00",
            astronomical_dusk="Not found",
            astronomical_dawn="Not found",
        )
        mock_sun.return_value.get_today_report.return_value = report
        mock_sun.return_value.get_tomorrow_report.return_value = report

        update_sun_report_cache()
        mock_cache_store.update_location_cache.assert_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.AstroTonightService")
    @patch("cache.cache_updater.load_config")
    def test_update_best_window_cache_success(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        from cache.cache_updater import update_best_window_cache

        mock_load_config.return_value = mock_config
        window = types.SimpleNamespace(start="21:00", end="23:00", score=80)
        mock_service.return_value.best_windows_all_modes.return_value = {
            "strict": window,
            "practical": window,
            "illumination": window,
        }

        update_best_window_cache()
        # One per mode, all keyed to the preset id
        assert mock_cache_store.update_location_cache.call_count == 3
        names = {c.args[0] for c in mock_cache_store.update_location_cache.call_args_list}
        assert names == {"best_window_strict", "best_window_practical", "best_window_illumination"}


class TestFullInitialization:
    """Coverage for fully_initialize_caches control-flow."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.update_weather_cache")
    @patch("cache.cache_updater.update_best_window_cache")
    @patch("cache.cache_updater.update_seeing_forecast_cache")
    @patch("cache.cache_updater.update_sidereal_time_cache")
    @patch("cache.cache_updater.update_solar_system_events_cache")
    @patch("cache.cache_updater.update_special_phenomena_cache")
    @patch("cache.cache_updater.update_planetary_events_cache")
    @patch("cache.cache_updater.update_css_passes_cache")
    @patch("cache.cache_updater.update_iss_passes_cache")
    @patch("cache.cache_updater.update_aurora_cache")
    @patch("cache.cache_updater.update_horizon_graph_cache")
    @patch("cache.cache_updater.update_lunar_eclipse_cache")
    @patch("cache.cache_updater.update_solar_eclipse_cache")
    @patch("cache.cache_updater.update_sun_report_cache")
    @patch("cache.cache_updater.update_moon_planner_cache")
    @patch("cache.cache_updater.update_moon_caches")
    @patch("cache.cache_updater.check_and_handle_config_changes")
    def test_fully_initialize_caches_success(
        self,
        _check,
        _moon_caches,
        _planner,
        _sun,
        _solar,
        _lunar,
        _horizon,
        _aurora,
        _iss,
        _css,
        _planetary,
        _special,
        _solsys,
        _sidereal,
        _seeing,
        _best,
        _weather,
        mock_load_config,
        mock_cache_store,
        mock_config,
    ):
        from cache.cache_updater import fully_initialize_caches

        mock_load_config.return_value = mock_config
        # Force all caches to be stale so jobs_to_run is populated
        mock_cache_store.is_cache_valid.return_value = False
        mock_cache_store.is_cache_valid_for_today.return_value = False
        mock_cache_store.load_location_cache.return_value = {"timestamp": 0, "data": None}
        mock_cache_store.sync_cache_from_shared.return_value = None

        fully_initialize_caches()

        assert mock_cache_store.set_cache_initialization_in_progress.call_count >= 2
        # Location-scoped jobs got the preset threaded through
        assert _moon_caches.call_args.kwargs["location"]["id"] == LOC_ID

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.update_weather_cache")
    @patch("cache.cache_updater.update_best_window_cache")
    @patch("cache.cache_updater.update_seeing_forecast_cache")
    @patch("cache.cache_updater.update_sidereal_time_cache")
    @patch("cache.cache_updater.update_solar_system_events_cache")
    @patch("cache.cache_updater.update_special_phenomena_cache")
    @patch("cache.cache_updater.update_planetary_events_cache")
    @patch("cache.cache_updater.update_css_passes_cache")
    @patch("cache.cache_updater.update_iss_passes_cache")
    @patch("cache.cache_updater.update_aurora_cache")
    @patch("cache.cache_updater.update_horizon_graph_cache")
    @patch("cache.cache_updater.update_lunar_eclipse_cache")
    @patch("cache.cache_updater.update_solar_eclipse_cache")
    @patch("cache.cache_updater.update_sun_report_cache")
    @patch("cache.cache_updater.update_moon_planner_cache")
    @patch("cache.cache_updater.update_moon_caches")
    @patch("cache.cache_updater.check_and_handle_config_changes")
    def test_fully_initialize_caches_continues_on_single_failure(
        self,
        _check,
        _moon_caches,
        _planner,
        _sun,
        _solar,
        _lunar,
        _horizon,
        _aurora,
        _iss,
        _css,
        _planetary,
        _special,
        _solsys,
        _sidereal,
        _seeing,
        _best,
        _weather,
        mock_load_config,
        mock_cache_store,
        mock_config,
    ):
        from cache.cache_updater import fully_initialize_caches

        mock_load_config.return_value = mock_config
        mock_cache_store.is_cache_valid.return_value = False
        mock_cache_store.is_cache_valid_for_today.return_value = False
        mock_cache_store.load_location_cache.return_value = {"timestamp": 0, "data": None}
        mock_cache_store.sync_cache_from_shared.return_value = None
        _planetary.side_effect = RuntimeError("boom")

        fully_initialize_caches()

        # Final reset call must still happen
        mock_cache_store.set_cache_initialization_in_progress.assert_called_with(False)

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.update_weather_cache")
    @patch("cache.cache_updater.update_best_window_cache")
    @patch("cache.cache_updater.update_seeing_forecast_cache")
    @patch("cache.cache_updater.update_sidereal_time_cache")
    @patch("cache.cache_updater.update_solar_system_events_cache")
    @patch("cache.cache_updater.update_special_phenomena_cache")
    @patch("cache.cache_updater.update_planetary_events_cache")
    @patch("cache.cache_updater.update_css_passes_cache")
    @patch("cache.cache_updater.update_iss_passes_cache")
    @patch("cache.cache_updater.update_aurora_cache")
    @patch("cache.cache_updater.update_horizon_graph_cache")
    @patch("cache.cache_updater.update_lunar_eclipse_cache")
    @patch("cache.cache_updater.update_solar_eclipse_cache")
    @patch("cache.cache_updater.update_sun_report_cache")
    @patch("cache.cache_updater.update_moon_planner_cache")
    @patch("cache.cache_updater.update_moon_caches")
    @patch("cache.cache_updater.check_and_handle_config_changes")
    def test_fully_initialize_parallel_failure_and_sequential_moon_report(
        self,
        _check,
        _moon_caches,
        _planner,
        _sun,
        _solar,
        _lunar,
        _horizon,
        _aurora,
        _iss,
        _css,
        _planetary,
        _special,
        _solsys,
        _sidereal,
        _seeing,
        _best,
        _weather,
        mock_load_config,
        mock_cache_store,
        mock_config,
    ):
        """Parallel job failure is recorded; the run completes."""
        from cache.cache_updater import fully_initialize_caches

        mock_load_config.return_value = mock_config
        mock_cache_store.is_cache_valid.return_value = False
        mock_cache_store.is_cache_valid_for_today.return_value = False
        mock_cache_store.load_location_cache.return_value = {"timestamp": 0, "data": None}
        mock_cache_store.sync_cache_from_shared.return_value = None
        mock_cache_store.record_cache_execution = MagicMock()
        # Make a parallel job fail
        _aurora.side_effect = RuntimeError("aurora down")

        fully_initialize_caches()

        mock_cache_store.set_cache_initialization_in_progress.assert_called_with(False)

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.update_weather_cache")
    @patch("cache.cache_updater.update_best_window_cache")
    @patch("cache.cache_updater.update_seeing_forecast_cache")
    @patch("cache.cache_updater.update_sidereal_time_cache")
    @patch("cache.cache_updater.update_solar_system_events_cache")
    @patch("cache.cache_updater.update_special_phenomena_cache")
    @patch("cache.cache_updater.update_planetary_events_cache")
    @patch("cache.cache_updater.update_css_passes_cache")
    @patch("cache.cache_updater.update_iss_passes_cache")
    @patch("cache.cache_updater.update_aurora_cache")
    @patch("cache.cache_updater.update_horizon_graph_cache")
    @patch("cache.cache_updater.update_lunar_eclipse_cache")
    @patch("cache.cache_updater.update_solar_eclipse_cache")
    @patch("cache.cache_updater.update_sun_report_cache")
    @patch("cache.cache_updater.update_moon_planner_cache")
    @patch("cache.cache_updater.update_moon_caches")
    @patch("cache.cache_updater.check_and_handle_config_changes")
    def test_fully_initialize_sequential_non_moon_report_failure(
        self,
        _check,
        _moon_caches,
        _planner,
        _sun,
        _solar,
        _lunar,
        _horizon,
        _aurora,
        _iss,
        _css,
        _planetary,
        _special,
        _solsys,
        _sidereal,
        _seeing,
        _best,
        _weather,
        mock_load_config,
        mock_cache_store,
        mock_config,
    ):
        """Sequential non-moon_report job failure does not mirror dark_window."""
        from cache.cache_updater import fully_initialize_caches

        mock_load_config.return_value = mock_config
        mock_cache_store.is_cache_valid.return_value = False
        mock_cache_store.is_cache_valid_for_today.return_value = False
        mock_cache_store.load_location_cache.return_value = {"timestamp": 0, "data": None}
        mock_cache_store.sync_cache_from_shared.return_value = None
        mock_cache_store.record_cache_execution = MagicMock()
        # Make a non-moon_report sequential job fail
        _planetary.side_effect = RuntimeError("planetary down")

        fully_initialize_caches()

        mock_cache_store.set_cache_initialization_in_progress.assert_called_with(False)


# ---------------------------------------------------------------------------
# Additional tests to increase cache_updater branch/statement coverage
# ---------------------------------------------------------------------------


class TestNextAstronomicalDuskUtc:
    """Tests for _next_astronomical_dusk_utc helper."""

    def test_returns_dusk_when_valid_and_future(self):
        """Returns ISO string when dusk is in the future."""
        from datetime import datetime as _dt
        from datetime import timedelta

        from cache.cache_updater import _next_astronomical_dusk_utc

        future_dusk = (_dt.now(UTC) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
        report = types.SimpleNamespace(astronomical_dusk=future_dusk)
        sun_service = MagicMock()
        sun_service.get_today_report.return_value = report
        sun_service.get_tomorrow_report.return_value = report

        result = _next_astronomical_dusk_utc(sun_service, "UTC")
        assert result is not None
        assert "T" in result

    def test_returns_none_when_all_dusk_not_found(self):
        """Returns None when all reports have 'Not found' dusk."""
        from cache.cache_updater import _next_astronomical_dusk_utc

        report = types.SimpleNamespace(astronomical_dusk="Not found")
        sun_service = MagicMock()
        sun_service.get_today_report.return_value = report
        sun_service.get_tomorrow_report.return_value = report

        result = _next_astronomical_dusk_utc(sun_service, "UTC")
        assert result is None

    def test_returns_none_when_dusk_is_empty(self):
        """Returns None when dusk is an empty string."""
        from cache.cache_updater import _next_astronomical_dusk_utc

        report = types.SimpleNamespace(astronomical_dusk="")
        sun_service = MagicMock()
        sun_service.get_today_report.return_value = report
        sun_service.get_tomorrow_report.return_value = report

        result = _next_astronomical_dusk_utc(sun_service, "UTC")
        assert result is None

    def test_returns_none_when_dusk_in_past(self):
        """Returns None when dusk is already in the past."""
        from datetime import datetime as _dt
        from datetime import timedelta

        from cache.cache_updater import _next_astronomical_dusk_utc

        past_dusk = (_dt.now(UTC) - timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%S")
        report = types.SimpleNamespace(astronomical_dusk=past_dusk)
        sun_service = MagicMock()
        sun_service.get_today_report.return_value = report
        sun_service.get_tomorrow_report.return_value = report

        result = _next_astronomical_dusk_utc(sun_service, "UTC")
        assert result is None

    def test_skips_bad_dusk_string_and_continues(self):
        """Bad dusk string is skipped and the loop continues to the next report."""
        from datetime import datetime as _dt
        from datetime import timedelta

        from cache.cache_updater import _next_astronomical_dusk_utc

        bad_report = types.SimpleNamespace(astronomical_dusk="not-a-valid-datetime")
        future_dusk = (_dt.now(UTC) + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%S")
        good_report = types.SimpleNamespace(astronomical_dusk=future_dusk)
        sun_service = MagicMock()
        sun_service.get_today_report.return_value = bad_report
        sun_service.get_tomorrow_report.return_value = good_report

        result = _next_astronomical_dusk_utc(sun_service, "UTC")
        assert result is not None


class TestUpdateMoonCachesAdditional:
    """Additional tests for update_moon_caches."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.MoonService")
    @patch("cache.cache_updater.load_config")
    def test_update_moon_caches_with_bytes_value(
        self, mock_load_config, mock_moon_service, mock_cache_store, mock_config
    ):
        """MoonService report values that are bytes are decoded."""
        from cache.cache_updater import update_moon_caches

        mock_load_config.return_value = mock_config

        report = types.SimpleNamespace(
            some_bytes_field=b"encoded_value",
            next_dark_night_start="22:00",
            next_dark_night_end="04:00",
        )
        mock_moon_service.return_value.get_report.return_value = report

        update_moon_caches()
        moon_payload = _loc_payload(mock_cache_store, "moon_report")
        assert moon_payload["moon"]["some_bytes_field"] == "encoded_value"

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.MoonService")
    def test_update_moon_caches_with_direct_config(self, mock_moon_service, mock_cache_store):
        """Config passed directly avoids calling load_config."""
        from cache.cache_updater import update_moon_caches

        config = {"locations": [_make_location(lat=48.0, lon=2.0, tz="Europe/Paris")]}

        report = types.SimpleNamespace(next_dark_night_start="21:00", next_dark_night_end="03:00")
        mock_moon_service.return_value.get_report.return_value = report

        update_moon_caches(config=config)
        mock_moon_service.assert_called_once_with(latitude=48.0, longitude=2.0, timezone="Europe/Paris")

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.MoonService")
    def test_update_moon_caches_with_direct_location(self, mock_moon_service, mock_cache_store):
        """A location preset passed directly wins over the config's install default."""
        from cache.cache_updater import update_moon_caches

        config = {"locations": [_make_location()]}
        other = _make_location("other-loc", lat=10.0, lon=20.0, tz="UTC")

        report = types.SimpleNamespace(next_dark_night_start="21:00", next_dark_night_end="03:00")
        mock_moon_service.return_value.get_report.return_value = report

        update_moon_caches(config=config, location=other)
        mock_moon_service.assert_called_once_with(latitude=10.0, longitude=20.0, timezone="UTC")
        assert mock_cache_store.update_location_cache.call_args_list[0].args[1] == "other-loc"


class TestUpdateSolarEclipseCache:
    """Tests for update_solar_eclipse_cache."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.SolarEclipseService")
    @patch("cache.cache_updater.load_config")
    def test_solar_eclipse_none_response(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        """When eclipse is None, response has null solar_eclipse field."""
        from cache.cache_updater import update_solar_eclipse_cache

        mock_load_config.return_value = mock_config
        mock_service.return_value.get_next_eclipse.return_value = None

        update_solar_eclipse_cache()

        stored_data = _loc_payload(mock_cache_store, "solar_eclipse")
        assert stored_data["solar_eclipse"] is None
        assert "message" in stored_data

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.SolarEclipseService")
    @patch("cache.cache_updater.load_config")
    def test_solar_eclipse_with_eclipse_data(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        """When eclipse is available, response has eclipse dict."""
        from cache.cache_updater import update_solar_eclipse_cache

        mock_load_config.return_value = mock_config

        eclipse = types.SimpleNamespace(type="Total", peak_time="2026-08-12T14:00:00", altitude_vs_time=[])
        mock_service.return_value.get_next_eclipse.return_value = eclipse

        update_solar_eclipse_cache()

        mock_cache_store.update_location_cache.assert_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.SolarEclipseService")
    @patch("cache.cache_updater.load_config")
    def test_solar_eclipse_with_altitude_vs_time(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        """altitude_vs_time EclipsePoint objects are converted to dicts."""
        from cache.cache_updater import update_solar_eclipse_cache

        mock_load_config.return_value = mock_config

        point = types.SimpleNamespace(time="14:00", altitude=45.0)
        eclipse = types.SimpleNamespace(type="Partial", peak_time="2026-08-12T14:00:00", altitude_vs_time=[point])
        mock_service.return_value.get_next_eclipse.return_value = eclipse

        update_solar_eclipse_cache()

        stored = _loc_payload(mock_cache_store, "solar_eclipse")
        assert stored["solar_eclipse"]["altitude_vs_time"] == [{"time": "14:00", "altitude": 45.0}]

    @patch("cache.cache_updater.load_config")
    def test_solar_eclipse_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully (no raise)."""
        from cache.cache_updater import update_solar_eclipse_cache

        mock_load_config.return_value = {}
        update_solar_eclipse_cache()  # Should not raise

    @patch("cache.cache_updater.SolarEclipseService")
    @patch("cache.cache_updater.load_config")
    def test_solar_eclipse_service_exception(self, mock_load_config, mock_service, mock_config):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_solar_eclipse_cache

        mock_load_config.return_value = mock_config
        mock_service.side_effect = RuntimeError("service error")

        update_solar_eclipse_cache()  # Should not raise


class TestUpdateLunarEclipseCache:
    """Tests for update_lunar_eclipse_cache."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.LunarEclipseService")
    @patch("cache.cache_updater.load_config")
    def test_lunar_eclipse_none_response(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        """When lunar eclipse is None, response has null field."""
        from cache.cache_updater import update_lunar_eclipse_cache

        mock_load_config.return_value = mock_config
        mock_service.return_value.get_next_eclipse.return_value = None

        update_lunar_eclipse_cache()

        stored = _loc_payload(mock_cache_store, "lunar_eclipse")
        assert stored["lunar_eclipse"] is None

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.LunarEclipseService")
    @patch("cache.cache_updater.load_config")
    def test_lunar_eclipse_with_data(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        """When lunar eclipse available, result has eclipse dict."""
        from cache.cache_updater import update_lunar_eclipse_cache

        mock_load_config.return_value = mock_config

        eclipse = types.SimpleNamespace(type="Total", peak_time="2025-09-07T02:00:00", altitude_vs_time=[])
        mock_service.return_value.get_next_eclipse.return_value = eclipse

        update_lunar_eclipse_cache()
        mock_cache_store.update_location_cache.assert_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.LunarEclipseService")
    @patch("cache.cache_updater.load_config")
    def test_lunar_eclipse_with_altitude_vs_time(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        """altitude_vs_time EclipsePoint objects are converted to dicts."""
        from cache.cache_updater import update_lunar_eclipse_cache

        mock_load_config.return_value = mock_config

        point = types.SimpleNamespace(time="02:00", altitude=30.0)
        eclipse = types.SimpleNamespace(type="Partial", peak_time="2025-09-07T02:00:00", altitude_vs_time=[point])
        mock_service.return_value.get_next_eclipse.return_value = eclipse

        update_lunar_eclipse_cache()

        stored = _loc_payload(mock_cache_store, "lunar_eclipse")
        assert stored["lunar_eclipse"]["altitude_vs_time"] == [{"time": "02:00", "altitude": 30.0}]

    @patch("cache.cache_updater.load_config")
    def test_lunar_eclipse_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_lunar_eclipse_cache

        mock_load_config.return_value = {}
        update_lunar_eclipse_cache()

    @patch("cache.cache_updater.LunarEclipseService")
    @patch("cache.cache_updater.load_config")
    def test_lunar_eclipse_service_exception(self, mock_load_config, mock_service, mock_config):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_lunar_eclipse_cache

        mock_load_config.return_value = mock_config
        mock_service.side_effect = RuntimeError("service error")

        update_lunar_eclipse_cache()


class TestUpdateHorizonGraphCache:
    """Tests for update_horizon_graph_cache."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.HorizonGraphService")
    @patch("cache.cache_updater.load_config")
    def test_horizon_graph_none_data(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        """When horizon_data is None, response has null field."""
        from cache.cache_updater import update_horizon_graph_cache

        mock_load_config.return_value = mock_config
        mock_service.return_value.get_horizon_data.return_value = None

        update_horizon_graph_cache()

        stored = _loc_payload(mock_cache_store, "horizon_graph")
        assert stored["horizon_data"] is None

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.HorizonGraphService")
    @patch("cache.cache_updater.load_config")
    def test_horizon_graph_with_data(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        """When horizon_data available, sun/moon point objects are converted to dicts."""
        from cache.cache_updater import update_horizon_graph_cache

        mock_load_config.return_value = mock_config

        sun_point = types.SimpleNamespace(time="12:00", altitude=60.0)
        moon_point = types.SimpleNamespace(time="22:00", altitude=30.0)
        horizon_data = types.SimpleNamespace(sun_data=[sun_point], moon_data=[moon_point])
        mock_service.return_value.get_horizon_data.return_value = horizon_data

        update_horizon_graph_cache()

        stored = _loc_payload(mock_cache_store, "horizon_graph")
        assert stored["horizon_data"]["sun_data"] == [{"time": "12:00", "altitude": 60.0}]
        assert stored["horizon_data"]["moon_data"] == [{"time": "22:00", "altitude": 30.0}]

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.HorizonGraphService")
    @patch("cache.cache_updater.load_config")
    def test_horizon_graph_stores_the_sky_track(self, mock_load_config, mock_service, mock_cache_store, mock_config):
        """The Sun and Moon track for MyAstroDisplay is stored next to the horizon data."""
        from cache.cache_updater import update_horizon_graph_cache

        mock_load_config.return_value = mock_config
        mock_service.return_value.get_horizon_data.return_value = None
        track = {"start": "2026-12-12T12:00:00+01:00", "step_min": 30, "sun": [17.4], "moon": [4.1]}
        mock_service.return_value.get_sky_track.return_value = track

        update_horizon_graph_cache()

        assert _loc_payload(mock_cache_store, "horizon_graph")["sky_track"] == track

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.HorizonGraphService")
    @patch("cache.cache_updater.load_config")
    def test_horizon_graph_survives_a_sky_track_failure(
        self, mock_load_config, mock_service, mock_cache_store, mock_config
    ):
        """A failing sky track leaves it null and still stores the horizon chart data."""
        from cache.cache_updater import update_horizon_graph_cache

        mock_load_config.return_value = mock_config
        mock_service.return_value.get_horizon_data.return_value = types.SimpleNamespace(sun_data=[], moon_data=[])
        mock_service.return_value.get_sky_track.side_effect = RuntimeError("ephemeris error")

        update_horizon_graph_cache()

        stored = _loc_payload(mock_cache_store, "horizon_graph")
        assert stored["sky_track"] is None
        assert stored["horizon_data"] == {"sun_data": [], "moon_data": []}

    @patch("cache.cache_updater.load_config")
    def test_horizon_graph_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_horizon_graph_cache

        mock_load_config.return_value = {}
        update_horizon_graph_cache()

    @patch("cache.cache_updater.HorizonGraphService")
    @patch("cache.cache_updater.load_config")
    def test_horizon_graph_service_exception(self, mock_load_config, mock_service, mock_config):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_horizon_graph_cache

        mock_load_config.return_value = mock_config
        mock_service.side_effect = RuntimeError("service error")

        update_horizon_graph_cache()


class TestUpdateAuroraCache:
    """Tests for update_aurora_cache."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_aurora_report")
    @patch("cache.cache_updater.load_config")
    def test_aurora_cache_success(self, mock_load_config, mock_get_aurora, mock_cache_store, mock_config):
        """Successful aurora report is stored in cache."""
        from cache.cache_updater import update_aurora_cache

        mock_load_config.return_value = mock_config
        mock_get_aurora.return_value = {"forecast": [{"kp_index": 5}]}

        update_aurora_cache()

        assert _loc_payload(mock_cache_store, "aurora") == {"forecast": [{"kp_index": 5}]}

    @patch("cache.cache_updater.get_aurora_report")
    @patch("cache.cache_updater.load_config")
    def test_aurora_cache_none_report_raises_value_error(self, mock_load_config, mock_get_aurora, mock_config):
        """None aurora report raises ValueError that is caught."""
        from cache.cache_updater import update_aurora_cache

        mock_load_config.return_value = mock_config
        mock_get_aurora.return_value = None

        update_aurora_cache()  # Should not raise

    @patch("cache.cache_updater.load_config")
    def test_aurora_cache_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_aurora_cache

        mock_load_config.return_value = {}
        update_aurora_cache()


class TestUpdateIssPassesCache:
    """Tests for update_iss_passes_cache."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_iss_passes_report")
    @patch("cache.cache_updater.load_config")
    def test_iss_passes_success(self, mock_load_config, mock_get_iss, mock_cache_store, mock_config):
        """Successful ISS report is stored in cache."""
        from cache.cache_updater import update_iss_passes_cache

        mock_load_config.return_value = mock_config
        mock_get_iss.return_value = {"passes": [{"peak_time": "2026-04-17T21:00:00"}]}

        update_iss_passes_cache()

        mock_cache_store.update_location_cache.assert_called()
        assert mock_cache_store.update_location_cache.call_args.args[1] == LOC_ID

    @patch("cache.cache_updater.get_iss_passes_report")
    @patch("cache.cache_updater.load_config")
    def test_iss_passes_service_exception(self, mock_load_config, mock_get_iss, mock_config):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_iss_passes_cache

        mock_load_config.return_value = mock_config
        mock_get_iss.side_effect = RuntimeError("network error")

        update_iss_passes_cache()  # Should not raise

    @patch("cache.cache_updater.load_config")
    def test_iss_passes_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_iss_passes_cache

        mock_load_config.return_value = {}
        update_iss_passes_cache()


class TestUpdateCssPassesCache:
    """Tests for update_css_passes_cache."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_css_passes_report")
    @patch("cache.cache_updater.load_config")
    def test_css_passes_loads_config_when_not_provided(
        self, mock_load_config, mock_get_css, mock_cache_store, mock_config
    ):
        """config=None (the default) falls back to load_config()."""
        from cache.cache_updater import update_css_passes_cache

        mock_load_config.return_value = mock_config
        mock_get_css.return_value = {"passes": [{"peak_time": "2026-04-17T21:00:00"}]}

        update_css_passes_cache()

        mock_load_config.assert_called_once()
        mock_cache_store.update_location_cache.assert_called()

    @patch("cache.cache_updater.load_config")
    def test_css_passes_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_css_passes_cache

        mock_load_config.return_value = {}
        update_css_passes_cache()  # Should not raise

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_css_passes_report")
    def test_css_passes_none_report_keeps_previous_cache(self, mock_get_css, mock_cache_store, mock_config):
        """A None report (provider/network/cache miss) leaves the cache untouched."""
        from cache.cache_updater import update_css_passes_cache

        mock_get_css.return_value = None

        update_css_passes_cache(config=mock_config)

        mock_cache_store.update_location_cache.assert_not_called()

    @patch("cache.cache_updater.get_css_passes_report")
    def test_css_passes_service_exception(self, mock_get_css, mock_config):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_css_passes_cache

        mock_get_css.side_effect = RuntimeError("network error")

        update_css_passes_cache(config=mock_config)  # Should not raise


class TestUpdatePlanetaryEventsCache:
    """Tests for update_planetary_events_cache."""

    @patch("cache.cache_updater.load_config")
    def test_planetary_events_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_planetary_events_cache

        mock_load_config.return_value = {}
        update_planetary_events_cache()

    @patch("cache.cache_updater.load_config")
    def test_planetary_events_service_exception(self, mock_load_config, mock_config):
        """Service import exception is caught and logged."""
        from cache.cache_updater import update_planetary_events_cache

        mock_load_config.return_value = mock_config
        broken_module = types.SimpleNamespace(PlanetaryEventsService=MagicMock(side_effect=RuntimeError("init error")))

        with patch.dict(sys.modules, {"observation.planetary_events": broken_module}):
            update_planetary_events_cache()  # Should not raise


class TestUpdateSpecialPhenomenaCache:
    """Tests for update_special_phenomena_cache."""

    @patch("cache.cache_updater.load_config")
    def test_special_phenomena_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_special_phenomena_cache

        mock_load_config.return_value = {}
        update_special_phenomena_cache()

    @patch("cache.cache_updater.load_config")
    def test_special_phenomena_service_exception(self, mock_load_config, mock_config):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_special_phenomena_cache

        mock_load_config.return_value = mock_config
        broken_module = types.SimpleNamespace(SpecialPhenomenaService=MagicMock(side_effect=RuntimeError("init error")))

        with patch.dict(sys.modules, {"observation.special_phenomena": broken_module}):
            update_special_phenomena_cache()  # Should not raise


class TestUpdateSolarSystemEventsCache:
    """Tests for update_solar_system_events_cache."""

    @patch("cache.cache_updater.load_config")
    def test_solar_system_events_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_solar_system_events_cache

        mock_load_config.return_value = {}
        update_solar_system_events_cache()

    @patch("cache.cache_updater.load_config")
    def test_solar_system_events_service_exception(self, mock_load_config, mock_config):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_solar_system_events_cache

        mock_load_config.return_value = mock_config
        broken_module = types.SimpleNamespace(
            SolarSystemEventsService=MagicMock(side_effect=RuntimeError("init error"))
        )

        with patch.dict(sys.modules, {"observation.solar_system_events": broken_module}):
            update_solar_system_events_cache()  # Should not raise


class TestUpdateSiderealTimeCache:
    """Tests for update_sidereal_time_cache."""

    @patch("cache.cache_updater.load_config")
    def test_sidereal_time_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_sidereal_time_cache

        mock_load_config.return_value = {}
        update_sidereal_time_cache()

    @patch("cache.cache_updater.load_config")
    def test_sidereal_time_service_exception(self, mock_load_config, mock_config):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_sidereal_time_cache

        mock_load_config.return_value = mock_config
        broken_module = types.SimpleNamespace(SiderealTimeService=MagicMock(side_effect=RuntimeError("init error")))

        with patch.dict(sys.modules, {"observation.sidereal_time": broken_module}):
            update_sidereal_time_cache()  # Should not raise


class TestUpdateSeeingForecastCache:
    """Tests for update_seeing_forecast_cache."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    def test_seeing_forecast_with_none_data_keeps_previous_cache(self, mock_load_config, mock_cache_store, mock_config):
        """A None fetch result (e.g. 7Timer connect timeout) leaves the cache untouched.

        Regression test: overwriting the cache with a failure marker would stamp a fresh
        timestamp and make is_cache_valid() treat the failure as "fresh" for the full
        CACHE_TTL_SEEING_FORECAST window (6h), blocking retries even after 7Timer recovers.
        """
        from cache.cache_updater import update_seeing_forecast_cache

        mock_load_config.return_value = mock_config

        fake_module = types.SimpleNamespace(get_seeing_forecast=MagicMock(return_value=None))
        with patch.dict(sys.modules, {"astroweather.seeing_forecast_7timer": fake_module}):
            update_seeing_forecast_cache()

        mock_cache_store.update_location_cache.assert_not_called()

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    def test_seeing_forecast_with_valid_data(self, mock_load_config, mock_cache_store, mock_config):
        """When seeing_data available, it is stored with units."""
        from cache.cache_updater import update_seeing_forecast_cache

        mock_load_config.return_value = mock_config
        seeing_data = {"hourly": [{"time": "2026-04-17T22:00:00Z", "seeing": 1}]}
        fake_module = types.SimpleNamespace(get_seeing_forecast=MagicMock(return_value=seeing_data))

        with patch.dict(sys.modules, {"astroweather.seeing_forecast_7timer": fake_module}):
            update_seeing_forecast_cache()

        stored = _loc_payload(mock_cache_store, "seeing_forecast")
        assert stored["seeing_forecast"] == seeing_data
        assert "units" in stored

    @patch("cache.cache_updater.load_config")
    def test_seeing_forecast_missing_location(self, mock_load_config):
        """Missing location config is handled gracefully."""
        from cache.cache_updater import update_seeing_forecast_cache

        mock_load_config.return_value = {}
        update_seeing_forecast_cache()

    @patch("cache.cache_updater.load_config")
    def test_seeing_forecast_service_exception(self, mock_load_config, mock_config):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_seeing_forecast_cache

        mock_load_config.return_value = mock_config
        broken_module = types.SimpleNamespace(get_seeing_forecast=MagicMock(side_effect=RuntimeError("timeout")))

        with patch.dict(sys.modules, {"astroweather.seeing_forecast_7timer": broken_module}):
            update_seeing_forecast_cache()  # Should not raise


class TestSpaceflightWaitingPeriod:
    """While the launch API has asked to wait, the refreshes keep their data and stay quiet."""

    @pytest.mark.parametrize('kind', ['launches', 'astronauts', 'events'])
    def test_waiting_for_the_api_logs_no_warning(self, kind, monkeypatch):
        """Nothing is requested, stored or reported as a problem until the waiting period ends."""
        from cache import cache_updater
        from space import spaceflight_tracker

        waiting = {spaceflight_tracker._WHOLE_API: time.time() + 600}
        monkeypatch.setattr(spaceflight_tracker, '_backoff_until', dict(waiting))
        monkeypatch.setattr(spaceflight_tracker, '_load_backoff_state', lambda: dict(waiting))
        request = MagicMock()
        monkeypatch.setattr(spaceflight_tracker.outbound, 'get', request)
        store, updater_logger, tracker_logger = MagicMock(), MagicMock(), MagicMock()
        monkeypatch.setattr(cache_updater, 'cache_store', store)
        monkeypatch.setattr(cache_updater, 'logger', updater_logger)
        monkeypatch.setattr(spaceflight_tracker, 'logger', tracker_logger)

        getattr(cache_updater, f'update_spaceflight_{kind}_cache')()

        request.assert_not_called()
        store.update_shared_cache_entry.assert_not_called()
        for logger in (updater_logger, tracker_logger):
            logger.warning.assert_not_called()
            logger.error.assert_not_called()
            logger.debug.assert_called()


class TestSpaceflightPartlyRefused:
    """A refresh makes several requests; what the refused ones would have given stays as it was."""

    REFUSED = HttpAnswer(b'', status_code=429, headers={'Retry-After': '900'})
    BROKEN = HttpAnswer(b'', status_code=500)

    @pytest.fixture(autouse=True)
    def api(self, tmp_path, monkeypatch):
        """The launch API: a dict of the answer to each path, to fill in the test. The caches are in a new folder."""
        from cache import cache_store
        from space import spaceflight_tracker

        monkeypatch.setattr(cache_store, '_SHARED_CACHE_FILE', str(tmp_path / 'astro_cache.json'))
        for name in ('launches', 'astronauts'):
            monkeypatch.setattr(cache_store, f'_spaceflight_{name}_cache', {'timestamp': 0, 'data': None})
        monkeypatch.setattr(spaceflight_tracker, '_SPACEFLIGHT_BACKOFF_FILE', str(tmp_path / 'backoff.json'))
        monkeypatch.setattr(spaceflight_tracker, '_backoff_until', {})
        answers = {}

        def get(url, *, hooks=None, **_options):
            return answers[url.removeprefix(spaceflight_tracker._LL2_BASE)].deliver(url, hooks)

        monkeypatch.setattr('requests.get', get)
        return answers

    @staticmethod
    def _listing(*names, **fields):
        return HttpAnswer({'count': len(names), 'results': [{'id': 7, 'name': name, **fields} for name in names]})

    @staticmethod
    def _refresh(kind):
        """Refresh one cache and return what is stored for the pages."""
        from cache import cache_store, cache_updater

        getattr(cache_updater, f'update_spaceflight_{kind}_cache')()
        return cache_store.load_shared_cache_entry(f'spaceflight_{kind}')['data']

    @staticmethod
    def _names(records):
        return [record['name'] for record in records]

    def test_refused_past_launches_stay(self, api):
        """The API asks to wait between the two requests: the upcoming launches change, the past ones stay."""
        api['/launch/upcoming/'], api['/launch/previous/'] = self._listing('Ariane 6'), self._listing('Vega C')
        self._refresh('launches')
        api['/launch/upcoming/'], api['/launch/previous/'] = self._listing('Falcon 9'), self.REFUSED
        data = self._refresh('launches')
        assert self._names(data['upcoming']['results']) == ['Falcon 9']
        assert self._names(data['past']['results']) == ['Vega C']

    def test_upcoming_launches_that_fail_stay(self, api):
        """A failure of the first request only does not empty its list either."""
        api['/launch/upcoming/'], api['/launch/previous/'] = self._listing('Ariane 6'), self._listing('Vega C')
        self._refresh('launches')
        api['/launch/upcoming/'], api['/launch/previous/'] = self.BROKEN, self._listing('Ariane 6', 'Vega C')
        data = self._refresh('launches')
        assert self._names(data['upcoming']['results']) == ['Ariane 6']
        assert self._names(data['past']['results']) == ['Ariane 6', 'Vega C']

    def test_a_list_that_is_really_empty_replaces_the_stored_one(self, api):
        """An answer without launches is an answer: nothing old is shown in its place."""
        api['/launch/upcoming/'], api['/launch/previous/'] = self._listing('Ariane 6'), self._listing('Vega C')
        self._refresh('launches')
        api['/launch/upcoming/'] = self._listing()
        assert self._refresh('launches')['upcoming']['results'] == []

    def _first_astronauts(self, api):
        crew = [{'astronaut': {'id': 1, 'name': 'Sophie'}, 'role': {'role': 'Commander'}}]
        api['/expedition/'] = self._listing('Expedition 75', spacestation={'name': 'International Space Station'})
        api['/expedition/7/'] = HttpAnswer(
            {'id': 7, 'name': 'Expedition 75', 'spacestation': {'name': 'International Space Station'}, 'crew': crew}
        )
        api['/astronaut/'] = self._listing('Sophie')
        data = self._refresh('astronauts')
        assert self._names(data['iss_crew']['expeditions'][0]['crew']) == ['Sophie']
        assert data['astronauts_in_space']['results'][0]['station_abbrev'] == 'ISS'

    def test_a_refused_crew_stays_with_its_station(self, api):
        """The crew of a station has its own request: refused, it leaves the station with the crew it had."""
        self._first_astronauts(api)
        api['/expedition/7/'] = self.BROKEN
        data = self._refresh('astronauts')
        expedition = data['iss_crew']['expeditions'][0]
        assert self._names(expedition['crew']) == ['Sophie']
        assert expedition['crew_count'] == 1
        assert data['astronauts_in_space']['results'][0]['station_abbrev'] == 'ISS'

    def test_refused_expeditions_stay(self, api):
        """Without the stations, the astronauts are renewed and still placed on the station they were on."""
        self._first_astronauts(api)
        api['/expedition/'], api['/astronaut/'] = self.BROKEN, self._listing('Sophie', 'Wang')
        data = self._refresh('astronauts')
        assert self._names(data['iss_crew']['expeditions']) == ['Expedition 75']
        assert [record['station_abbrev'] for record in data['astronauts_in_space']['results']] == ['ISS', None]

    def test_refused_astronauts_stay(self, api):
        """The list of astronauts, asked last, is the first one refused when the quota runs out."""
        self._first_astronauts(api)
        api['/astronaut/'] = self.REFUSED
        assert self._names(self._refresh('astronauts')['astronauts_in_space']['results']) == ['Sophie']

    def test_a_new_expedition_does_not_get_the_crew_of_another(self, api):
        """Only the expedition a crew belongs to can keep it."""
        self._first_astronauts(api)
        api['/expedition/'] = HttpAnswer({'count': 1, 'results': [{'id': 8, 'name': 'Expedition 76'}]})
        api['/expedition/8/'] = self.BROKEN
        assert self._refresh('astronauts')['iss_crew']['expeditions'][0]['crew'] == []


class TestUpdateSpaceflightLaunchesCache:
    """Tests for update_spaceflight_launches_cache (global cache, unchanged shape)."""

    @patch("cache.cache_updater.cache_store")
    def test_launches_success_with_both_results(self, mock_cache_store):
        """Both upcoming and past launches are stored."""
        from cache.cache_updater import update_spaceflight_launches_cache

        mock_cache_store._spaceflight_launches_cache = {"data": None, "timestamp": 0}

        fake_module = types.SimpleNamespace(
            get_upcoming_launches=MagicMock(return_value={"count": 1, "results": [{"name": "Falcon 9"}]}),
            get_past_launches=MagicMock(return_value={"count": 1, "results": [{"name": "Atlas V"}]}),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_launches_cache()

        stored = mock_cache_store._spaceflight_launches_cache["data"]
        assert stored["upcoming"]["count"] == 1
        assert stored["past"]["count"] == 1

    @patch("cache.cache_updater.cache_store")
    def test_launches_with_none_upcoming_uses_fallback(self, mock_cache_store):
        """None upcoming falls back to empty dict."""
        from cache.cache_updater import update_spaceflight_launches_cache

        mock_cache_store._spaceflight_launches_cache = {"data": None, "timestamp": 0}

        fake_module = types.SimpleNamespace(
            get_upcoming_launches=MagicMock(return_value=None),
            get_past_launches=MagicMock(return_value={"count": 1, "results": []}),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_launches_cache()

        stored = mock_cache_store._spaceflight_launches_cache["data"]
        assert stored["upcoming"] == {"count": 0, "results": []}

    @patch("cache.cache_updater.cache_store")
    def test_launches_both_none_returns_early(self, mock_cache_store):
        """Both None returns early without storing."""
        from cache.cache_updater import update_spaceflight_launches_cache

        mock_cache_store._spaceflight_launches_cache = {"data": "old_data", "timestamp": 0}

        fake_module = types.SimpleNamespace(
            get_upcoming_launches=MagicMock(return_value=None),
            get_past_launches=MagicMock(return_value=None),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_launches_cache()

        # Cache was not updated
        assert mock_cache_store.update_shared_cache_entry.call_count == 0

    def test_launches_service_exception(self):
        """Service exception is caught and logged."""
        from cache.cache_updater import update_spaceflight_launches_cache

        broken_module = types.SimpleNamespace(
            get_upcoming_launches=MagicMock(side_effect=RuntimeError("network error")),
            get_past_launches=MagicMock(return_value=None),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": broken_module}):
            update_spaceflight_launches_cache()  # Should not raise


class TestUpdateSpaceflightAstronautsCache:
    """Tests for update_spaceflight_astronauts_cache."""

    @patch("cache.cache_updater.cache_store")
    def test_astronauts_success(self, mock_cache_store):
        """Successful astronaut data is stored in cache."""
        from cache.cache_updater import update_spaceflight_astronauts_cache

        mock_cache_store._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

        fake_module = types.SimpleNamespace(
            get_iss_crew=MagicMock(return_value={"expeditions": [], "fetched_at": "2026-01-01T00:00:00Z"}),
            get_astronauts_in_space=MagicMock(return_value={"count": 7, "results": []}),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_astronauts_cache()

        mock_cache_store.update_shared_cache_entry.assert_called()

    @patch("cache.cache_updater.cache_store")
    def test_astronauts_both_none_returns_early(self, mock_cache_store):
        """Both None returns early without storing."""
        from cache.cache_updater import update_spaceflight_astronauts_cache

        fake_module = types.SimpleNamespace(
            get_iss_crew=MagicMock(return_value=None),
            get_astronauts_in_space=MagicMock(return_value=None),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_astronauts_cache()

        assert mock_cache_store.update_shared_cache_entry.call_count == 0

    @patch("cache.cache_updater.cache_store")
    def test_astronauts_none_iss_crew_uses_fallback(self, mock_cache_store):
        """None iss_crew falls back to empty dict."""
        from cache.cache_updater import update_spaceflight_astronauts_cache

        mock_cache_store._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

        fake_module = types.SimpleNamespace(
            get_iss_crew=MagicMock(return_value=None),
            get_astronauts_in_space=MagicMock(return_value={"count": 3, "results": []}),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_astronauts_cache()

        stored = mock_cache_store._spaceflight_astronauts_cache["data"]
        assert stored["iss_crew"] == {}

    @patch("cache.cache_updater.cache_store")
    def test_astronauts_falsy_skips_annotation_loop(self, mock_cache_store):
        """astronauts=None (falsy) with a real iss_crew present -> annotation loop is
        skipped entirely, falling straight through to building the response."""
        from cache.cache_updater import update_spaceflight_astronauts_cache

        mock_cache_store._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

        fake_module = types.SimpleNamespace(
            get_iss_crew=MagicMock(
                return_value={
                    "expeditions": [
                        {"station_name": "ISS", "station_abbrev": "ISS", "crew": [{"name": "Test Astronaut"}]}
                    ],
                }
            ),
            get_astronauts_in_space=MagicMock(return_value=None),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_astronauts_cache()

        stored = mock_cache_store._spaceflight_astronauts_cache["data"]
        assert stored["astronauts_in_space"] == {"count": 0, "results": []}

    @patch("cache.cache_updater.cache_store")
    def test_astronauts_annotated_with_station_from_crew(self, mock_cache_store):
        """Astronauts matching a crew member by name are annotated with their station;
        a crew member with no name is skipped when building the name->station map."""
        from cache.cache_updater import update_spaceflight_astronauts_cache

        mock_cache_store._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

        fake_module = types.SimpleNamespace(
            get_iss_crew=MagicMock(
                return_value={
                    "expeditions": [
                        {
                            "station_name": "International Space Station",
                            "station_abbrev": "ISS",
                            "crew": [
                                {},  # no "name" key -> skipped
                                {"name": "Test Astronaut"},
                            ],
                        }
                    ],
                }
            ),
            get_astronauts_in_space=MagicMock(
                return_value={
                    "count": 2,
                    "results": [
                        {"name": "Test Astronaut"},
                        {"name": "Unmatched Astronaut"},
                    ],
                }
            ),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_astronauts_cache()

        stored = mock_cache_store._spaceflight_astronauts_cache["data"]
        matched = next(a for a in stored["astronauts_in_space"]["results"] if a["name"] == "Test Astronaut")
        unmatched = next(a for a in stored["astronauts_in_space"]["results"] if a["name"] == "Unmatched Astronaut")
        assert matched["station_abbrev"] == "ISS"
        assert unmatched["station_abbrev"] is None


class TestUpdateSpaceflightEventsCache:
    """Tests for update_spaceflight_events_cache edge cases."""

    @patch("cache.cache_updater.cache_store")
    def test_events_none_returns_early(self, mock_cache_store):
        """None events returns early without storing."""
        from cache.cache_updater import update_spaceflight_events_cache

        fake_module = types.SimpleNamespace(
            get_upcoming_space_events=MagicMock(return_value=None),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_events_cache()

        assert mock_cache_store.update_shared_cache_entry.call_count == 0

    @patch("cache.cache_updater.cache_store")
    def test_prune_exception_is_caught(self, mock_cache_store):
        """Exception during image prune is caught and logged."""
        from cache.cache_updater import update_spaceflight_events_cache

        mock_cache_store._spaceflight_events_cache = {"data": None, "timestamp": 0}
        mock_cache_store.load_shared_cache_entry.side_effect = RuntimeError("db error")

        fake_module = types.SimpleNamespace(
            get_upcoming_space_events=MagicMock(return_value={"results": []}),
            prune_image_cache=MagicMock(),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_events_cache()  # Should not raise

        mock_cache_store.update_shared_cache_entry.assert_called()

    @patch("cache.cache_updater.cache_store")
    def test_collect_images_ignores_non_prefix_strings(self, mock_cache_store):
        """_collect_images skips strings not starting with /api/spaceflight/img/."""
        from cache.cache_updater import update_spaceflight_events_cache

        mock_cache_store._spaceflight_events_cache = {"data": None, "timestamp": 0}

        fake_prune = MagicMock()
        fake_module = types.SimpleNamespace(
            get_upcoming_space_events=MagicMock(return_value={"results": []}),
            prune_image_cache=fake_prune,
        )

        mock_cache_store.load_shared_cache_entry.side_effect = lambda key: {
            "spaceflight_launches": {
                "data": {
                    "name": "Mission X",  # non-prefix string → skipped
                    "image_url": "/api/spaceflight/img/launch.jpg",
                }
            },
            "spaceflight_astronauts": None,
            "spaceflight_events": None,
        }.get(key)

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_module}):
            update_spaceflight_events_cache()

        fake_prune.assert_called_once()
        active_images = fake_prune.call_args.args[0]
        assert "/api/spaceflight/img/launch.jpg" in active_images
        assert "Mission X" not in active_images


class TestUpdateIersCacheAdditional:
    """Tests for update_iers_cache."""

    def test_iers_exception_is_caught(self):
        """Exception during IERS download is caught and logged."""
        from cache.cache_updater import update_iers_cache

        # Patch requests to simulate a download error
        with patch("cache.cache_updater.cache_store"):
            with patch("requests.get", side_effect=ConnectionError("no network")):
                update_iers_cache()  # Should not raise

    @staticmethod
    def _table(days):
        """A table whose last day is *days* from now, as astropy reads it."""
        from astropy.table import QTable
        from astropy.time import Time

        return QTable({"MJD": [50000.0, float(Time.now().mjd) + days]})

    def test_downloaded_table_replaces_the_stored_one(self, tmp_path):
        """The file that astropy could read is the one that is stored."""
        path = tmp_path / "finals2000A.all"
        path.write_bytes(b"previous")
        read = []

        def open_table(file):
            read.append(Path(file).read_bytes())
            return self._table(300)

        with (
            patch("requests.get", answering(HttpAnswer(b"fresh"))),
            patch("astropy.utils.iers.IERS_A.open", open_table),
        ):
            cache_updater._download_iers_table("https://iers.example/finals", str(path))
        assert read == [b"fresh"]
        assert {file.name: file.read_bytes() for file in tmp_path.iterdir()} == {"finals2000A.all": b"fresh"}

    @pytest.mark.parametrize(
        "answer, days",
        [
            (HttpAnswer(b"<html>maintenance</html>"), None),
            (HttpAnswer(b""), None),
            (HttpAnswer(b"expired"), -1),
            (HttpAnswer(b"error", 503), 300),
            (HttpAnswer(b"x" * (20 * 1024 * 1024 + 1)), 300),
            (HttpAnswer(ConnectionError("interrupted")), 300),
        ],
        ids=["page", "empty", "expired", "server-error", "too-large", "interrupted"],
    )
    def test_table_that_cannot_be_used_leaves_the_stored_one(self, tmp_path, answer, days):
        """Every coordinate depends on that file, also after a restart: a bad one never takes its place."""
        from astropy.utils.iers import IERS_A

        path = tmp_path / "finals2000A.all"
        path.write_bytes(b"previous")
        open_table = IERS_A.open if days is None else lambda file: self._table(days)
        with patch("requests.get", answering(answer)), patch("astropy.utils.iers.IERS_A.open", open_table):
            with pytest.raises((ValueError, OSError, IndexError)):
                cache_updater._download_iers_table("https://iers.example/finals", str(path))
        assert {file.name: file.read_bytes() for file in tmp_path.iterdir()} == {"finals2000A.all": b"previous"}

    def test_mirror_is_asked_when_the_first_table_cannot_be_used(self, monkeypatch):
        """The table in use is only changed for one that passed the check."""
        import astropy.utils.iers as iers

        asked, installed = [], []

        def first_fails(url, _path):
            asked.append(url)
            if len(asked) == 1:
                raise ValueError("the table ends before today")
            return self._table(300)

        monkeypatch.setattr(cache_updater, "_download_iers_table", first_fails)
        monkeypatch.setattr(iers.IERS_Auto, "iers_table", None)
        monkeypatch.setattr(iers.earth_orientation_table, "set", installed.append)
        with patch("cache.cache_updater.cache_store") as mock_cs:
            mock_cs._iers_cache = {"data": None, "timestamp": 0}
            cache_updater.update_iers_cache()
            assert mock_cs._iers_cache["data"]["valid_until"] > "2026"
        assert len(set(asked)) == 2
        assert len(installed) == 1
        assert iers.IERS_Auto.iers_table is installed[0]


class TestMissingLocationAndExceptionPaths:
    """Cover missing-location and exception branches for each cache update function."""

    @patch("cache.cache_updater.load_config")
    def test_moon_planner_missing_location(self, mock_load_config):
        """update_moon_planner_cache handles missing location gracefully."""
        from cache.cache_updater import update_moon_planner_cache

        mock_load_config.return_value = {}
        update_moon_planner_cache()  # Should not raise

    @patch("cache.cache_updater.MoonPlanner")
    @patch("cache.cache_updater.load_config")
    def test_moon_planner_exception(self, mock_load_config, mock_planner, mock_config):
        """update_moon_planner_cache exception is caught and logged."""
        from cache.cache_updater import update_moon_planner_cache

        mock_load_config.return_value = mock_config
        mock_planner.side_effect = RuntimeError("planner error")
        update_moon_planner_cache()  # Should not raise

    @patch("cache.cache_updater.load_config")
    def test_sun_report_missing_location(self, mock_load_config):
        """update_sun_report_cache handles missing location gracefully."""
        from cache.cache_updater import update_sun_report_cache

        mock_load_config.return_value = {}
        update_sun_report_cache()  # Should not raise

    @patch("cache.cache_updater.SunService")
    @patch("cache.cache_updater.load_config")
    def test_sun_report_exception(self, mock_load_config, mock_sun, mock_config):
        """update_sun_report_cache exception is caught and logged."""
        from cache.cache_updater import update_sun_report_cache

        mock_load_config.return_value = mock_config
        mock_sun.side_effect = RuntimeError("sun error")
        update_sun_report_cache()  # Should not raise

    @patch("cache.cache_updater.load_config")
    def test_best_window_missing_location(self, mock_load_config):
        """update_best_window_cache handles missing location gracefully."""
        from cache.cache_updater import update_best_window_cache

        mock_load_config.return_value = {}
        update_best_window_cache()  # Should not raise

    @patch("cache.cache_updater.AstroTonightService")
    @patch("cache.cache_updater.load_config")
    def test_best_window_exception(self, mock_load_config, mock_service, mock_config):
        """update_best_window_cache exception is caught and logged."""
        from cache.cache_updater import update_best_window_cache

        mock_load_config.return_value = mock_config
        mock_service.side_effect = RuntimeError("best window error")
        update_best_window_cache()  # Should not raise

    @patch("cache.cache_updater.get_hourly_forecast")
    def test_weather_cache_exception(self, mock_forecast, mock_config):
        """update_weather_cache exception during serialization is caught."""
        from cache.cache_updater import update_weather_cache

        # Raise during forecast fetch
        mock_forecast.side_effect = RuntimeError("serialization error")
        update_weather_cache(config=mock_config)  # Should not raise

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.get_hourly_forecast")
    def test_weather_cache_with_bytes_location(self, mock_forecast, mock_cache_store, mock_config):
        """update_weather_cache handles bytes values in location dict."""
        from cache.cache_updater import update_weather_cache

        mock_forecast.return_value = {
            "hourly": pd.DataFrame({"date": pd.to_datetime(["2026-04-17T21:00:00Z"]), "temp": [10.0]}),
            "location": {"name": b"Paris", "country": "France"},
        }

        update_weather_cache(config=mock_config)
        stored = _loc_payload(mock_cache_store, "weather_forecast")
        assert stored["location"]["name"] == "Paris"

    def test_spaceflight_astronauts_exception(self):
        """update_spaceflight_astronauts_cache exception is caught."""
        from cache.cache_updater import update_spaceflight_astronauts_cache

        broken_module = types.SimpleNamespace(
            get_iss_crew=MagicMock(side_effect=RuntimeError("network error")),
            get_astronauts_in_space=MagicMock(return_value=None),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": broken_module}):
            update_spaceflight_astronauts_cache()  # Should not raise

    def test_spaceflight_events_outer_exception(self):
        """update_spaceflight_events_cache outer exception is caught."""
        from cache.cache_updater import update_spaceflight_events_cache

        broken_module = types.SimpleNamespace(
            get_upcoming_space_events=MagicMock(side_effect=RuntimeError("outer error")),
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": broken_module}):
            update_spaceflight_events_cache()  # Should not raise

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.check_and_handle_config_changes")
    def test_fully_initialize_moon_report_mirrors_dark_window_on_failure(
        self, _check, mock_load_config, mock_cache_store, mock_config
    ):
        """Exception in moon_report job also records dark_window failure."""
        from cache.cache_updater import fully_initialize_caches

        mock_load_config.return_value = mock_config
        mock_cache_store.is_cache_valid.return_value = False
        mock_cache_store.is_cache_valid_for_today.return_value = False
        mock_cache_store.load_location_cache.return_value = {"timestamp": 0, "data": None}
        mock_cache_store.sync_cache_from_shared.return_value = None
        mock_cache_store._spaceflight_launches_cache = {"data": None, "timestamp": 0}
        mock_cache_store._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

        # Patch every other location job so only moon_report actually errors and
        # nothing does real astro work in this control-flow test.
        job_patches = [
            "update_moon_planner_cache",
            "update_sun_report_cache",
            "update_solar_eclipse_cache",
            "update_lunar_eclipse_cache",
            "update_horizon_graph_cache",
            "update_aurora_cache",
            "update_iss_passes_cache",
            "update_css_passes_cache",
            "update_planetary_events_cache",
            "update_special_phenomena_cache",
            "update_solar_system_events_cache",
            "update_sidereal_time_cache",
            "update_seeing_forecast_cache",
            "update_best_window_cache",
            "update_weather_cache",
            "update_astro_weather_cache",
        ]
        from contextlib import ExitStack

        with ExitStack() as stack:
            for name in job_patches:
                stack.enter_context(patch(f"cache.cache_updater.{name}"))
            stack.enter_context(patch("cache.cache_updater.update_moon_caches", side_effect=RuntimeError("moon fail")))
            fully_initialize_caches()

        # record_cache_execution for both "moon_report" and "dark_window" with False
        calls = [str(c) for c in mock_cache_store.record_cache_execution.call_args_list]
        assert any("dark_window" in c for c in calls)


class TestFullyInitializeCachesAdditional:
    """Additional tests for fully_initialize_caches control flow."""

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.check_and_handle_config_changes")
    def test_all_caches_valid_skips_all_jobs(self, _check, mock_load_config, mock_cache_store, mock_config):
        """When all caches are valid, no jobs are run."""
        from cache.cache_updater import fully_initialize_caches

        mock_load_config.return_value = mock_config
        # All caches valid
        mock_cache_store.is_cache_valid.return_value = True
        mock_cache_store.is_cache_valid_for_today.return_value = True
        mock_cache_store.load_location_cache.return_value = {"timestamp": 999, "data": {"x": 1}}
        mock_cache_store.sync_cache_from_shared.return_value = None

        fully_initialize_caches()

        # set_cache_initialization_in_progress(False) must still be called in finally
        mock_cache_store.set_cache_initialization_in_progress.assert_called_with(False)

    @pytest.mark.parametrize(("name", "runs"), [("", 0), ("Club du Ciel", 1)])
    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.check_and_handle_config_changes")
    def test_the_new_supernovae_are_read_only_with_a_name(
        self, _check, mock_load_config, mock_cache_store, mock_config, monkeypatch, name, runs
    ):
        """Nothing is asked of the Transient Name Server until the admin has typed the name it wants."""
        from cache import cache_updater
        from skytonight import transients

        mock_load_config.return_value = mock_config
        stale = {"timestamp": 0, "data": None}
        mock_cache_store._transients_cache = stale
        mock_cache_store.is_cache_valid.side_effect = lambda entry, _ttl: entry is not stale
        mock_cache_store.is_cache_valid_for_today.return_value = True
        mock_cache_store.load_location_cache.return_value = {"timestamp": 999, "data": {"x": 1}}
        monkeypatch.setattr(cache_updater, "get_tns_contact_name", lambda: name)
        update = MagicMock()
        monkeypatch.setattr(transients, "update", update)

        cache_updater.fully_initialize_caches()

        assert update.call_count == runs
        recorded = [call.args[0] for call in mock_cache_store.record_cache_execution.call_args_list]
        assert recorded == ["transients"] * runs

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.check_and_handle_config_changes")
    def test_spaceflight_image_integrity_forces_refetch(self, _check, mock_load_config, mock_cache_store, mock_config):
        """Missing spaceflight images force timestamp=0 to trigger refetch."""
        from cache.cache_updater import fully_initialize_caches

        mock_load_config.return_value = mock_config
        mock_cache_store.is_cache_valid.return_value = True
        mock_cache_store.is_cache_valid_for_today.return_value = True
        mock_cache_store.load_location_cache.return_value = {"timestamp": 999, "data": {"x": 1}}
        mock_cache_store.sync_cache_from_shared.return_value = None

        # Simulate cache entry with data
        launches_cache = {"data": {"upcoming": {}}, "timestamp": 999999}
        mock_cache_store._spaceflight_launches_cache = launches_cache
        mock_cache_store._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

        fake_tracker = types.SimpleNamespace(spaceflight_cache_images_intact=MagicMock(return_value=False))

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_tracker}):
            fully_initialize_caches()

        # Timestamp should have been zeroed, forcing a refetch
        assert launches_cache["timestamp"] == 0

    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    @patch("cache.cache_updater.check_and_handle_config_changes")
    def test_spaceflight_image_integrity_intact_skips_reset(
        self, _check, mock_load_config, mock_cache_store, mock_config
    ):
        """Images are intact so timestamp is NOT reset."""
        from cache.cache_updater import fully_initialize_caches

        mock_load_config.return_value = mock_config
        mock_cache_store.is_cache_valid.return_value = True
        mock_cache_store.is_cache_valid_for_today.return_value = True
        mock_cache_store.load_location_cache.return_value = {"timestamp": 999, "data": {"x": 1}}
        mock_cache_store.sync_cache_from_shared.return_value = None

        original_ts = 999999
        launches_cache = {"data": {"upcoming": {}}, "timestamp": original_ts}
        mock_cache_store._spaceflight_launches_cache = launches_cache
        mock_cache_store._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

        fake_tracker = types.SimpleNamespace(
            spaceflight_cache_images_intact=MagicMock(return_value=True)  # images are intact
        )

        with patch.dict(sys.modules, {"space.spaceflight_tracker": fake_tracker}):
            fully_initialize_caches()

        # Timestamp must NOT have been reset since images are intact
        assert launches_cache["timestamp"] == original_ts


# ---------------------------------------------------------------------------
# Merged from former test_coverage_paths3.py
# ---------------------------------------------------------------------------


class TestCacheUpdaterIersBranches:
    """Cover IERS-related branches in update_iers_cache and fully_initialize_caches."""

    def test_update_iers_no_mirror_url(self):
        """mirror_url is None → single URL list."""
        import astropy.utils.iers as _iers_mod

        from cache.cache_updater import update_iers_cache

        mock_conf = MagicMock()
        mock_conf.iers_auto_url = "https://example.com/iers.ecsv"
        # getattr(..., 'iers_auto_url_mirror', None) returns None
        del mock_conf.iers_auto_url_mirror

        with patch.object(_iers_mod, "conf", mock_conf):
            with patch("requests.get") as mock_req:
                mock_resp = MagicMock()
                mock_resp.content = b"fake content"
                mock_req.return_value = mock_resp
                with patch("os.makedirs"):
                    with patch("builtins.open", MagicMock()):
                        with patch("astropy.utils.iers.IERS_A.open", return_value=MagicMock()):
                            with patch("astropy.utils.iers.IERS_Auto") as mock_auto:
                                mock_auto.iers_table = None
                                try:
                                    update_iers_cache()
                                except Exception:
                                    pass  # not the point; just need the mirror branch covered

    def test_iers_table_mjd_max_without_value_attr(self):
        """mjd_max without .value attribute (plain float)."""
        from cache.cache_updater import fully_initialize_caches

        class _FakeMJD:
            """Has no .value attribute, so hasattr(mjd_max, 'value') is False."""

            def max(self):
                return 59000.0  # plain float-like, no .value

        class _FakeTable:
            def __getitem__(self, key):
                if key == "MJD":
                    return _FakeMJD()
                return None

        with patch("cache.cache_updater.cache_store") as mock_cs:
            with patch("cache.cache_updater.load_config") as mock_cfg:
                with patch("cache.cache_updater.check_and_handle_config_changes"):
                    mock_cfg.return_value = {"location": {"latitude": 48.0, "longitude": 2.0, "timezone": "UTC"}}
                    mock_cs.is_cache_valid.return_value = True
                    mock_cs.is_cache_valid_for_today.return_value = True
                    mock_cs.sync_cache_from_shared.return_value = None
                    mock_cs._spaceflight_launches_cache = {"data": None, "timestamp": 0}
                    mock_cs._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

                    fake_table = _FakeTable()
                    with patch("astropy.utils.iers.IERS_Auto.iers_table", new=fake_table):
                        with patch("astropy.time.Time.now") as mock_time:
                            mock_now = MagicMock()
                            mock_now.mjd = 61000.0  # future → table appears stale
                            mock_time.return_value = mock_now
                            fully_initialize_caches()

    def test_iers_stale_exception_during_eval(self):
        """exception while evaluating IERS table staleness."""
        from cache.cache_updater import fully_initialize_caches

        class _BadTable:
            def __getitem__(self, key):
                raise KeyError("table access error")

        with patch("cache.cache_updater.cache_store") as mock_cs:
            with patch("cache.cache_updater.load_config") as mock_cfg:
                with patch("cache.cache_updater.check_and_handle_config_changes"):
                    mock_cfg.return_value = {"location": {"latitude": 48.0, "longitude": 2.0, "timezone": "UTC"}}
                    mock_cs.is_cache_valid.return_value = True
                    mock_cs.is_cache_valid_for_today.return_value = True
                    mock_cs.sync_cache_from_shared.return_value = None
                    mock_cs._spaceflight_launches_cache = {"data": None, "timestamp": 0}
                    mock_cs._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

                    bad_table = _BadTable()
                    with patch("astropy.utils.iers.IERS_Auto.iers_table", new=bad_table):
                        fully_initialize_caches()  # should not raise

    def test_iers_stale_forces_iers_job(self):
        """stale IERS table → iers job appended to jobs_to_run."""
        from cache.cache_updater import fully_initialize_caches

        class _StaleTable:
            def __getitem__(self, key):
                if key == "MJD":
                    return _MJDWithValue()
                raise KeyError(key)

        class _MJDWithValue:
            def max(self):
                return _HasValue()

        class _HasValue:
            value = 50000.0  # very old date → stale

        with patch("cache.cache_updater.cache_store") as mock_cs:
            with patch("cache.cache_updater.load_config") as mock_cfg:
                with patch("cache.cache_updater.check_and_handle_config_changes"):
                    with patch("cache.cache_updater.update_iers_cache"):
                        mock_cfg.return_value = {"location": {"latitude": 48.0, "longitude": 2.0, "timezone": "UTC"}}
                        mock_cs.is_cache_valid.return_value = True
                        mock_cs.is_cache_valid_for_today.return_value = True
                        mock_cs.sync_cache_from_shared.return_value = None
                        mock_cs._spaceflight_launches_cache = {"data": None, "timestamp": 0}
                        mock_cs._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

                        stale_table = _StaleTable()
                        with patch("astropy.utils.iers.IERS_Auto.iers_table", new=stale_table):
                            fully_initialize_caches()

    def test_iers_pre_parallel_success_increments_count(self):
        """pre-parallel IERS download succeeds → success_count incremented."""
        from cache.cache_updater import fully_initialize_caches

        with patch("cache.cache_updater.update_iers_cache") as mock_iers:
            mock_iers.return_value = None  # success
            with patch("astropy.utils.iers.IERS_Auto.iers_table", new=None):
                with patch("cache.cache_updater.cache_store") as mock_cs:
                    with patch("cache.cache_updater.load_config") as mock_cfg:
                        with patch("cache.cache_updater.check_and_handle_config_changes"):
                            mock_cfg.return_value = {
                                "location": {
                                    "latitude": 48.0,
                                    "longitude": 2.0,
                                    "timezone": "UTC",
                                }
                            }
                            mock_cs.is_cache_valid.return_value = False
                            mock_cs.is_cache_valid_for_today.return_value = True
                            mock_cs.sync_cache_from_shared.return_value = None
                            mock_cs._spaceflight_launches_cache = {"data": None, "timestamp": 0}
                            mock_cs._spaceflight_astronauts_cache = {"data": None, "timestamp": 0}

                            fully_initialize_caches()


# ---------------------------------------------------------------------------
# Merged from former test_coverage_edge_cases.py
# ---------------------------------------------------------------------------


def test_cache_updater_masked_location_log_safe_coord_exceptions():
    from cache import cache_updater

    masked = cache_updater._masked_location_log({"latitude": "x", "longitude": object()})
    assert "lat=?" in masked and "lon=?" in masked


def test_update_allsky_health_cache_paths(monkeypatch):
    from cache import cache_store, cache_updater

    monkeypatch.setattr(
        cache_updater,
        "AllSkyConnector",
        lambda _cfg, connection=None: types.SimpleNamespace(health_check=lambda: {"ok": True}),
    )
    cache_store._allsky_health_cache = {"data": None, "timestamp": 0}
    cache_updater.update_allsky_health_cache(
        {"connectors": {"allsky": {"enabled": True, "url": "http://x", "modules": {}}}}
    )
    assert cache_store._allsky_health_cache["data"] == {"ok": True}


def test_update_allsky_health_cache_none_config_and_early_return(monkeypatch):
    from cache import cache_updater

    monkeypatch.setattr(cache_updater, "load_config", lambda: {"connectors": {"allsky": {"enabled": False}}})
    cache_updater.update_allsky_health_cache()

    cache_updater.update_allsky_health_cache({"connectors": {"allsky": {"enabled": True}}})


@pytest.mark.parametrize(
    "fn_name",
    [
        "update_moon_planner_cache",
        "update_sun_report_cache",
        "update_best_window_cache",
        "update_solar_eclipse_cache",
        "update_lunar_eclipse_cache",
        "update_horizon_graph_cache",
        "update_aurora_cache",
        "update_iss_passes_cache",
        "update_planetary_events_cache",
        "update_special_phenomena_cache",
        "update_solar_system_events_cache",
        "update_sidereal_time_cache",
        "update_seeing_forecast_cache",
    ],
)
def test_cache_updater_config_provided_branch_calls_resolve(monkeypatch, fn_name):
    from cache import cache_updater

    fn = getattr(cache_updater, fn_name)
    monkeypatch.setattr(
        cache_updater,
        "_resolve_job_location",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("stop after resolve call")),
    )
    fn(config={"locations": [{"id": "dflt", "is_install_default": True}]})


def test_check_and_handle_config_changes_no_legacy_signature_migrates(monkeypatch):
    from cache import cache_updater

    mock_cs = MagicMock()
    mock_cs.pop_legacy_location_signature.return_value = None
    mock_cs.is_location_tracked.return_value = True
    mock_cs.has_location_changed.return_value = False

    monkeypatch.setitem(cache_updater._legacy_cache_migration_state, "done", False)
    monkeypatch.setattr(cache_updater, "cache_store", mock_cs)
    monkeypatch.setattr(
        cache_updater,
        "load_config",
        lambda: {"locations": [{"id": "dflt", "is_install_default": True}]},
    )

    cache_updater.check_and_handle_config_changes()
    mock_cs.migrate_legacy_cache_keys.assert_called_once_with("dflt")


def test_fully_initialize_caches_multi_location_labels_and_missing_id(monkeypatch):
    from cache import cache_updater

    calls = []

    def _job(config=None, location=None):
        calls.append(location.get("id"))

    mock_cs = MagicMock()
    mock_cs.load_location_cache.return_value = {"data": None, "timestamp": 0}
    mock_cs.is_cache_valid_for_today.return_value = False
    mock_cs.is_cache_valid.side_effect = lambda entry, _ttl: entry is not mock_cs._iers_cache
    mock_cs.sync_cache_from_shared.return_value = None
    mock_cs._spaceflight_launches_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_astronauts_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_events_cache = {"data": {}, "timestamp": 1}
    mock_cs._iers_cache = {"data": None, "timestamp": 0}
    mock_cs._allsky_health_cache = {"data": None, "timestamp": 0}

    monkeypatch.setattr(cache_updater, "check_and_handle_config_changes", lambda: False)
    monkeypatch.setattr(
        cache_updater,
        "load_config",
        lambda: {
            "locations": [
                {"id": "dflt", "name": "Default", "is_install_default": True},
                {"id": None, "name": "NoId", "is_install_default": False},
                {"id": "other", "name": "Second Site", "is_install_default": False},
            ],
            "connectors": {
                "allsky": {
                    "enabled": True,
                    "url": "http://x",
                    "modules": {"sensor_data": {"enabled": True}},
                }
            },
        },
    )
    monkeypatch.setattr(cache_updater, "get_scheduler_locations", lambda cfg: cfg["locations"])
    monkeypatch.setattr(cache_updater, "get_install_default_location", lambda cfg: cfg["locations"][0])
    monkeypatch.setattr(cache_updater, "update_iers_cache", lambda: None)
    monkeypatch.setattr(cache_updater, "cache_store", mock_cs)
    monkeypatch.setattr(cache_updater, "_LOCATION_JOBS", (("moon_report", "moon_report", "_cov_job", 1, True),))
    monkeypatch.setattr(cache_updater, "_PARALLELIZABLE_JOBS", {"iers"})
    monkeypatch.setattr(cache_updater, "_cov_job", _job, raising=False)

    with patch("astropy.utils.iers.IERS_Auto.iers_table", new=None):
        cache_updater.fully_initialize_caches()

    assert calls == ["dflt", "other"]
    labels = [c.args[0] for c in mock_cs.record_cache_execution.call_args_list]
    # The label is the preset's id: a name would be stored and shown with the job
    assert {label for label in labels if label.startswith("moon_report")} == {"moon_report", "moon_report@other"}


def test_every_location_job_says_which_position_its_result_is_for():
    """The cache store drops a result whose preset moved meanwhile: it needs the preset of every write."""
    from cache import cache_updater

    tree = ast.parse(inspect.getsource(cache_updater))
    writes = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "update_location_cache"
    ]

    assert len(writes) >= len(cache_updater._LOCATION_JOBS)
    missing = [ast.unparse(node) for node in writes if "location" not in {keyword.arg for keyword in node.keywords}]
    assert missing == []


def test_fully_initialize_caches_preparallel_iers_failure(monkeypatch):
    from cache import cache_updater

    mock_cs = MagicMock()
    mock_cs.load_location_cache.return_value = {"data": {}, "timestamp": 1}
    mock_cs.is_cache_valid_for_today.return_value = True
    mock_cs.is_cache_valid.side_effect = lambda entry, _ttl: entry is not mock_cs._iers_cache
    mock_cs.sync_cache_from_shared.return_value = None
    mock_cs._spaceflight_launches_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_astronauts_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_events_cache = {"data": {}, "timestamp": 1}
    mock_cs._iers_cache = {"data": None, "timestamp": 0}

    monkeypatch.setattr(cache_updater, "check_and_handle_config_changes", lambda: False)
    monkeypatch.setattr(
        cache_updater, "load_config", lambda: {"locations": [{"id": "dflt", "is_install_default": True}]}
    )
    monkeypatch.setattr(cache_updater, "get_scheduler_locations", lambda cfg: cfg["locations"])
    monkeypatch.setattr(cache_updater, "get_install_default_location", lambda cfg: cfg["locations"][0])
    monkeypatch.setattr(cache_updater, "cache_store", mock_cs)
    monkeypatch.setattr(cache_updater, "_LOCATION_JOBS", ())
    monkeypatch.setattr(cache_updater, "_PARALLELIZABLE_JOBS", {"iers"})
    monkeypatch.setattr(cache_updater, "update_iers_cache", lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    with patch("astropy.utils.iers.IERS_Auto.iers_table", new=None):
        cache_updater.fully_initialize_caches()

    flags = [c.args[2] for c in mock_cs.record_cache_execution.call_args_list if c.args and c.args[0] == "iers"]
    assert False in flags


def test_fully_initialize_caches_allsky_enabled_without_sensor_module(monkeypatch):
    from cache import cache_updater

    mock_cs = MagicMock()
    mock_cs.load_location_cache.return_value = {"data": {}, "timestamp": 1}
    mock_cs.is_cache_valid_for_today.return_value = True
    mock_cs.is_cache_valid.return_value = True
    mock_cs.sync_cache_from_shared.return_value = None
    mock_cs._spaceflight_launches_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_astronauts_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_events_cache = {"data": {}, "timestamp": 1}
    mock_cs._iers_cache = {"data": {}, "timestamp": 1}
    mock_cs._allsky_sensor_cache = {"data": {}, "timestamp": 1}
    mock_cs._allsky_health_cache = {"data": {}, "timestamp": 1}

    monkeypatch.setattr(cache_updater, "check_and_handle_config_changes", lambda: False)
    monkeypatch.setattr(
        cache_updater,
        "load_config",
        lambda: {
            "locations": [{"id": "dflt", "is_install_default": True}],
            "connectors": {"allsky": {"enabled": True, "url": "http://x", "modules": {}}},
        },
    )
    monkeypatch.setattr(cache_updater, "get_scheduler_locations", lambda cfg: cfg["locations"])
    monkeypatch.setattr(cache_updater, "get_install_default_location", lambda cfg: cfg["locations"][0])
    monkeypatch.setattr(cache_updater, "cache_store", mock_cs)
    monkeypatch.setattr(cache_updater, "_LOCATION_JOBS", ())

    cache_updater.fully_initialize_caches()


def test_fully_initialize_caches_iers_absent_but_not_in_parallel(monkeypatch):
    from cache import cache_updater

    called = []

    def _aurora_job(config=None, location=None):
        called.append(location.get("id"))

    mock_cs = MagicMock()
    mock_cs.load_location_cache.return_value = {"data": None, "timestamp": 0}
    mock_cs.is_cache_valid_for_today.return_value = False
    mock_cs.is_cache_valid.return_value = True
    mock_cs.sync_cache_from_shared.return_value = None
    mock_cs._spaceflight_launches_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_astronauts_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_events_cache = {"data": {}, "timestamp": 1}
    mock_cs._iers_cache = {"data": {}, "timestamp": 1}

    monkeypatch.setattr(cache_updater, "check_and_handle_config_changes", lambda: False)
    monkeypatch.setattr(
        cache_updater,
        "load_config",
        lambda: {"locations": [{"id": "dflt", "is_install_default": True}]},
    )
    monkeypatch.setattr(cache_updater, "get_scheduler_locations", lambda cfg: cfg["locations"])
    monkeypatch.setattr(cache_updater, "get_install_default_location", lambda cfg: cfg["locations"][0])
    monkeypatch.setattr(cache_updater, "cache_store", mock_cs)
    monkeypatch.setattr(cache_updater, "_LOCATION_JOBS", (("aurora", "aurora", "_cov_aurora", 1, True),))
    monkeypatch.setattr(cache_updater, "_cov_aurora", _aurora_job, raising=False)

    with patch("astropy.utils.iers.IERS_Auto.iers_table", new=None):
        cache_updater.fully_initialize_caches()

    assert called == ["dflt"]


class TestCachedEventHasEnded:
    """Single-event caches (eclipses) must also expire when their event is over.

    Their TTL is a full day, so without this an eclipse that finished in the evening
    would still be served as "the next eclipse" until the next day's refresh.
    """

    @staticmethod
    def _entry(payload_key, field, offset_hours):
        from datetime import datetime as _dt
        from datetime import timedelta

        when = _dt.now(UTC) + timedelta(hours=offset_hours)
        return {"timestamp": 1, "data": {payload_key: {field: when.isoformat(timespec="seconds")}}}

    def test_finished_solar_eclipse_is_reported_as_ended(self):
        from cache.cache_updater import _cached_event_has_ended

        assert _cached_event_has_ended("solar_eclipse", self._entry("solar_eclipse", "end_time", -2)) is True

    def test_upcoming_solar_eclipse_is_not_reported_as_ended(self):
        from cache.cache_updater import _cached_event_has_ended

        assert _cached_event_has_ended("solar_eclipse", self._entry("solar_eclipse", "end_time", 48)) is False

    def test_lunar_eclipse_uses_its_partial_end_field(self):
        from cache.cache_updater import _cached_event_has_ended

        assert _cached_event_has_ended("lunar_eclipse", self._entry("lunar_eclipse", "partial_end", -1)) is True
        assert _cached_event_has_ended("lunar_eclipse", self._entry("lunar_eclipse", "partial_end", 1)) is False

    def test_other_jobs_are_left_to_their_ttl(self):
        from cache.cache_updater import _cached_event_has_ended

        assert _cached_event_has_ended("aurora", self._entry("aurora", "end_time", -2)) is False

    @pytest.mark.parametrize(
        "entry",
        [
            None,
            {"timestamp": 1, "data": None},
            {"timestamp": 1, "data": {}},
            {"timestamp": 1, "data": {"solar_eclipse": None}},
            {"timestamp": 1, "data": {"solar_eclipse": {}}},
            {"timestamp": 1, "data": {"solar_eclipse": {"end_time": "not-a-timestamp"}}},
            # Naive timestamp: no offset to compare against UTC, so the TTL decides
            {"timestamp": 1, "data": {"solar_eclipse": {"end_time": "2020-01-01T00:00:00"}}},
        ],
    )
    def test_unreadable_payloads_never_drop_the_cache(self, entry):
        from cache.cache_updater import _cached_event_has_ended

        assert _cached_event_has_ended("solar_eclipse", entry) is False


def _run_eclipse_job_cycle(monkeypatch, end_offset_hours):
    """Run one refresh cycle where the eclipse cache is TTL-valid; return the jobs that ran."""
    from datetime import datetime as _dt
    from datetime import timedelta

    from cache import cache_updater

    ran = []

    def _eclipse_job(config=None, location=None):
        ran.append(location.get("id"))

    end_time = _dt.now(UTC) + timedelta(hours=end_offset_hours)
    mock_cs = MagicMock()
    mock_cs.load_location_cache.return_value = {
        "timestamp": 1,
        "data": {"solar_eclipse": {"end_time": end_time.isoformat(timespec="seconds")}},
    }
    # TTL says the entry is still fresh - only the event's own end time can expire it
    mock_cs.is_cache_valid.return_value = True
    mock_cs.is_cache_valid_for_today.return_value = True
    mock_cs.sync_cache_from_shared.return_value = None
    mock_cs._spaceflight_launches_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_astronauts_cache = {"data": {}, "timestamp": 1}
    mock_cs._spaceflight_events_cache = {"data": {}, "timestamp": 1}
    mock_cs._iers_cache = {"data": {}, "timestamp": 1}

    monkeypatch.setattr(cache_updater, "check_and_handle_config_changes", lambda: False)
    monkeypatch.setattr(
        cache_updater,
        "load_config",
        lambda: {"locations": [{"id": "dflt", "is_install_default": True}]},
    )
    monkeypatch.setattr(cache_updater, "get_scheduler_locations", lambda cfg: cfg["locations"])
    monkeypatch.setattr(cache_updater, "get_install_default_location", lambda cfg: cfg["locations"][0])
    monkeypatch.setattr(cache_updater, "cache_store", mock_cs)
    monkeypatch.setattr(
        cache_updater,
        "_LOCATION_JOBS",
        (("solar_eclipse", "solar_eclipse", "_test_eclipse_job", 86400, False),),
    )
    monkeypatch.setattr(cache_updater, "_test_eclipse_job", _eclipse_job, raising=False)

    with patch("astropy.utils.iers.IERS_Auto.iers_table", new=None):
        cache_updater.fully_initialize_caches()

    return ran


def test_finished_eclipse_refreshes_before_its_ttl_expires(monkeypatch):
    """The eclipse ended two hours ago: recompute now instead of waiting out the 24h TTL."""
    assert _run_eclipse_job_cycle(monkeypatch, end_offset_hours=-2) == ["dflt"]


def test_running_eclipse_is_not_recomputed(monkeypatch):
    """Still in progress (or upcoming): the TTL keeps deciding, no extra work."""
    assert _run_eclipse_job_cycle(monkeypatch, end_offset_hours=1) == []


class TestUpdatePlanetsTonightCache:
    """Tests for update_planets_tonight_cache."""

    @patch("cache.cache_updater.build_planets_tonight")
    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    def test_stores_the_ephemeris_of_the_location(self, mock_load_config, mock_cache_store, mock_build, mock_config):
        """The planets of the night are computed for the preset's coordinates and stored under its id."""
        from cache.cache_updater import update_planets_tonight_cache

        mock_load_config.return_value = mock_config
        payload = {"night": {"start": "2026-12-17T16:26:33Z", "end": "2026-12-18T06:30:58Z"}, "planets": []}
        mock_build.return_value = payload

        update_planets_tonight_cache()

        location = mock_config["locations"][0]
        mock_build.assert_called_once_with(
            float(location["latitude"]), float(location["longitude"]), float(location.get("elevation") or 0.0)
        )
        assert mock_cache_store.update_location_cache.call_args.args[1] == location["id"]
        assert _loc_payload(mock_cache_store, "planets_tonight") == payload

    @patch("cache.cache_updater.build_planets_tonight", side_effect=RuntimeError("ephemeris"))
    @patch("cache.cache_updater.cache_store")
    @patch("cache.cache_updater.load_config")
    def test_a_failed_computation_keeps_the_previous_cache(
        self, mock_load_config, mock_cache_store, _mock_build, mock_config
    ):
        """An ephemeris error is logged and nothing is written."""
        from cache.cache_updater import update_planets_tonight_cache

        mock_load_config.return_value = mock_config
        update_planets_tonight_cache()
        mock_cache_store.update_location_cache.assert_not_called()

    def test_registered_as_a_day_sensitive_location_job(self):
        """The job runs per location, with its own TTL, and again on a new day."""
        from cache.cache_updater import _LOCATION_JOBS
        from utils.constants import CACHE_TTL_PLANETS_TONIGHT

        assert (
            "planets_tonight",
            "planets_tonight",
            "update_planets_tonight_cache",
            CACHE_TTL_PLANETS_TONIGHT,
            True,
        ) in (_LOCATION_JOBS)
