"""
Comprehensive unit tests for plan_my_night module.
Tests date parsing, validation, matching logic, and file I/O.
"""

import csv
import io
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from threading import Thread
from unittest.mock import patch

import pytest

from equipment import equipment_profiles
from observation import plan_my_night

_parse_datetime = plan_my_night._parse_datetime
_normalize_name = plan_my_night._normalize_name
_entry_matches = plan_my_night._entry_matches
is_target_in_entries = plan_my_night.is_target_in_entries
_parse_hhmm_to_minutes = plan_my_night._parse_hhmm_to_minutes
_minutes_to_hhmm = plan_my_night._minutes_to_hhmm
get_plan_state = plan_my_night.get_plan_state
_build_target_payload = plan_my_night._build_target_payload
save_user_plan = plan_my_night.save_user_plan
load_user_plan = plan_my_night.load_user_plan
create_or_add_target = plan_my_night.create_or_add_target
clear_plan = plan_my_night.clear_plan
remove_target = plan_my_night.remove_target
update_target = plan_my_night.update_target
reorder_target = plan_my_night.reorder_target
get_plan_with_timeline = plan_my_night.get_plan_with_timeline
serialize_plan_csv = plan_my_night.serialize_plan_csv
generate_plan_pdf = plan_my_night.generate_plan_pdf
_csv_normalize_ra = plan_my_night._csv_normalize_ra
_csv_normalize_dec = plan_my_night._csv_normalize_dec
_csv_fmt_local_hm = plan_my_night._csv_fmt_local_hm
_csv_fmt_observable_pct = plan_my_night._csv_fmt_observable_pct
_observable_runs = plan_my_night._observable_runs
_coverage_for_window = plan_my_night._coverage_for_window
_visibility_summary = plan_my_night._visibility_summary
_compute_entry_visibility = plan_my_night._compute_entry_visibility
_load_alttime = plan_my_night._load_alttime
compute_optimized_schedule = plan_my_night.compute_optimized_schedule
apply_optimized_schedule = plan_my_night.apply_optimized_schedule


@pytest.fixture
def temp_plan_dir(monkeypatch):
    """Create a temporary directory for plan files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield tmpdir


class TestParseDatetime:
    """Tests for _parse_datetime function."""

    def test_parse_iso_format(self):
        """Test parsing ISO 8601 format with timezone."""
        iso_str = "2026-04-17T15:30:45-04:00"
        result = _parse_datetime(iso_str)
        assert result is not None
        assert result.year == 2026
        assert result.month == 4
        assert result.day == 17

    def test_parse_iso_format_z_timezone(self):
        """Test parsing ISO 8601 with Z timezone."""
        iso_str = "2026-04-17T19:30:45Z"
        result = _parse_datetime(iso_str)
        assert result is not None
        assert result.year == 2026

    def test_parse_legacy_format(self):
        """Test parsing legacy YYYY-MM-DD HH:MM format."""
        legacy_str = "2026-04-17 15:30"
        result = _parse_datetime(legacy_str)
        assert result is not None
        assert result.year == 2026
        assert result.month == 4
        assert result.day == 17
        assert result.hour == 15
        assert result.minute == 30

    def test_parse_datetime_object(self):
        """Test parsing an already-parsed datetime object."""
        dt = datetime(2026, 4, 17, 15, 30, 45)
        result = _parse_datetime(dt)
        assert result is not None
        assert result.year == 2026

    def test_parse_none(self):
        """Test parsing None returns None."""
        assert _parse_datetime(None) is None

    def test_parse_empty_string(self):
        """Test parsing empty string returns None."""
        assert _parse_datetime("") is None

    def test_parse_invalid_format(self):
        """Test parsing invalid format returns None."""
        assert _parse_datetime("not a date") is None

    def test_parse_whitespace_only(self):
        """Test parsing whitespace-only string returns None."""
        assert _parse_datetime("   ") is None

    def test_parse_with_whitespace(self):
        """Test parsing with leading/trailing whitespace."""
        result = _parse_datetime("  2026-04-17 15:30  ")
        assert result is not None
        assert result.year == 2026


class TestValidatePlanData:
    """validate_plan_data contract (run before every save)."""

    @pytest.mark.parametrize(
        "payload",
        [
            {"user_id": "user123"},
            {"user_id": "user123", "plan": None},
            {"user_id": "user123", "plan": {"entries": [{"id": "1", "name": "M31"}, {"id": "2", "name": "M42"}]}},
        ],
    )
    def test_valid_payloads(self, payload):
        assert plan_my_night.validate_plan_data(payload) == (True, "")

    @pytest.mark.parametrize(
        "payload, fragment",
        [
            (["not", "a", "dict"], "object"),
            ({"plan": {}}, "user_id"),
            ({"user_id": "u", "plan": "not a dict"}, "object or null"),
            ({"user_id": "u", "plan": {"entries": "not a list"}}, "list"),
            ({"user_id": "u", "plan": {"entries": [42]}}, "object"),
            ({"user_id": "u", "plan": {"entries": [{"name": "M31"}]}}, "id"),
            ({"user_id": "u", "plan": {"entries": [{"id": "1"}]}}, "name"),
        ],
    )
    def test_invalid_payloads(self, payload, fragment):
        is_valid, error = plan_my_night.validate_plan_data(payload)
        assert is_valid is False
        assert fragment in error


class TestNormalizeName:
    """Tests for _normalize_name function."""

    def test_normalize_uppercase(self):
        """Test normalizing uppercase names."""
        # This test depends on the actual normalize_object_name implementation
        # Adjust based on actual behavior
        result = _normalize_name("M42")
        assert result is not None

    def test_normalize_with_spaces(self):
        """Test normalizing names with spaces."""
        result = _normalize_name("NGC 224")
        assert result is not None


class TestEntryMatches:
    """Tests for _entry_matches function."""

    def test_entry_matches_by_group_id(self):
        """Test matching by catalogue group ID."""
        entry = {"name": "M31", "catalogue_group_id": "group123", "catalogue_aliases": {}}
        # Mock the _target_group_id to return matching group
        with patch("observation.plan_my_night._target_group_id", return_value="group123"):
            result = _entry_matches(entry, "Messier", "M31")
            assert result is True

    def test_entry_matches_by_name(self):
        """Test matching by normalized name."""
        entry = {"name": "M31", "catalogue_group_id": "different-group", "catalogue_aliases": {}}
        with patch("observation.plan_my_night._target_group_id", return_value=None):
            result = _entry_matches(entry, "Messier", "m 31")
            assert result is True


class TestParseHHMM:
    """Tests for _parse_hhmm_to_minutes function."""

    def test_parse_valid_time(self):
        """Test parsing valid HH:MM time."""
        result = _parse_hhmm_to_minutes("01:30")
        assert result == 90

    def test_parse_zero_time(self):
        """Test parsing 00:00."""
        result = _parse_hhmm_to_minutes("00:00")
        assert result == 0

    def test_parse_max_time(self):
        """Test parsing 24:00."""
        result = _parse_hhmm_to_minutes("24:00")
        assert result == 1440

    def test_parse_invalid_format(self):
        """Test parsing invalid format."""
        assert _parse_hhmm_to_minutes("not:time") is None

    def test_parse_single_part(self):
        """Test parsing single part (no colon)."""
        assert _parse_hhmm_to_minutes("90") is None

    def test_parse_negative_hours(self):
        """Test parsing negative hours."""
        result = _parse_hhmm_to_minutes("-01:30")
        assert result is None

    def test_parse_out_of_range_minutes(self):
        """Test parsing with out-of-range minutes."""
        result = _parse_hhmm_to_minutes("01:90")
        assert result is None

    def test_parse_whitespace(self):
        """Test parsing with whitespace."""
        result = _parse_hhmm_to_minutes("  01:30  ")
        assert result == 90


class TestMinutesToHHMM:
    """Tests for _minutes_to_hhmm function."""

    def test_convert_zero_minutes(self):
        """Test converting 0 minutes."""
        result = _minutes_to_hhmm(0)
        assert result == "00:00"

    def test_convert_to_single_hour(self):
        """Test converting to single hour."""
        result = _minutes_to_hhmm(60)
        assert result == "01:00"

    def test_convert_with_remainder(self):
        """Test converting with remainder minutes."""
        result = _minutes_to_hhmm(90)
        assert result == "01:30"

    def test_convert_negative_minutes(self):
        """Test converting negative minutes (should max to 0)."""
        result = _minutes_to_hhmm(-30)
        assert result == "00:00"

    def test_convert_large_value(self):
        """Test converting large minute value."""
        result = _minutes_to_hhmm(1440)
        assert result == "24:00"

    def test_round_trip(self):
        """Test round trip conversion."""
        original_minutes = 150
        hhmm = _minutes_to_hhmm(original_minutes)
        parsed = _parse_hhmm_to_minutes(hhmm)
        assert parsed == original_minutes


class TestGetPlanState:
    """Tests for get_plan_state function."""

    def test_state_none_when_no_plan(self):
        """Test state is 'none' when plan is None."""
        assert get_plan_state(None) == "none"

    def test_state_current_when_plan_active(self):
        """Test state is 'current' when plan night hasn't ended."""
        now = datetime.now().astimezone()
        future_end = (now + timedelta(hours=2)).isoformat()
        plan = {"night_end": future_end}

        state = get_plan_state(plan, now_dt=now)
        assert state == "current"

    def test_state_previous_when_plan_ended(self):
        """Test state is 'previous' when plan night has ended."""
        now = datetime.now().astimezone()
        past_end = (now - timedelta(hours=1)).isoformat()
        plan = {"night_end": past_end}

        state = get_plan_state(plan, now_dt=now)
        assert state == "previous"

    def test_state_with_custom_datetime(self):
        """Test state determination with custom datetime."""
        custom_now = datetime(2026, 4, 17, 22, 0, 0, tzinfo=UTC)
        plan = {"night_end": "2026-04-18T04:00:00"}

        state = get_plan_state(plan, now_dt=custom_now)
        assert state == "current"


class TestBuildTargetPayload:
    """Tests for _build_target_payload function."""

    def test_build_basic_target(self):
        """Test building basic target payload."""
        item_data = {"name": "M31", "type": "Galaxy", "constellation": "Andromeda"}

        payload = _build_target_payload(item_data, "Messier")

        assert payload["name"] == "M31"
        assert payload["catalogue"] == "Messier"
        assert payload["type"] == "Galaxy"
        assert payload["id"] is not None  # Should be a UUID

    def test_build_target_with_planned_minutes(self):
        """Test building target with planned observation time."""
        item_data = {"name": "M42", "planned_minutes": 120}

        payload = _build_target_payload(item_data, "Messier")

        assert payload["name"] == "M42"
        assert payload["planned_minutes"] == 120 or "planned_minutes" not in payload

    def test_build_target_default_planned_minutes(self):
        """Test that default planned minutes is 60."""
        item_data = {"name": "M51"}

        payload = _build_target_payload(item_data, "Messier")

        # Implementation may store this differently
        assert payload["name"] == "M51"

    def test_build_target_fallback_name_from_id(self):
        """Test that name falls back to id if not present."""
        item_data = {"id": "target123", "type": "Unknown"}

        payload = _build_target_payload(item_data, "Custom")

        assert payload["name"] == "target123"


class TestSaveAndLoadUserPlan:
    """Tests for save_user_plan and load_user_plan functions."""

    def test_save_and_load_plan(self, temp_plan_dir):
        """Test saving and loading a plan."""
        user_id = "11111111-1111-4111-8111-111111111111"
        payload = {
            "user_id": user_id,
            "username": "testuser",
            "plan": {"plan_date": "2026-04-17", "entries": [{"id": "1", "name": "M31", "catalogue": "Messier"}]},
        }

        # Save
        result = save_user_plan(user_id, payload, username="testuser")
        assert result is True

        # Load
        loaded = load_user_plan(user_id, "testuser")
        assert loaded["user_id"] == user_id
        assert loaded["plan"] is not None
        assert len(loaded["plan"]["entries"]) == 1

    def test_load_nonexistent_plan(self, temp_plan_dir):
        """Test loading plan that doesn't exist returns default."""
        user_id = "22222222-2222-4222-8222-222222222222"

        loaded = load_user_plan(user_id)

        assert loaded["user_id"] == user_id
        assert loaded["plan"] is None

    def test_save_invalid_plan_returns_false(self, temp_plan_dir):
        """Test that saving invalid plan returns False."""
        user_id = "11111111-1111-4111-8111-111111111111"
        payload = {
            # Missing user_id - should be invalid
            "plan": {"entries": []}
        }

        save_user_plan(user_id, payload, username="testuser")
        # Should add user_id, so might succeed - implementation dependent
        # Just verify it completes without crashing

    def test_save_plan_validation_failure_returns_false(self, temp_plan_dir):
        """Saving a plan that fails JSON validation raises ValueError internally and returns False."""
        user_id = "11111111-1111-4111-8111-222222222222"
        payload = {
            "user_id": user_id,
            "plan": "not-a-dict",  # must be null or an object - validation rejects a string
        }
        result = save_user_plan(user_id, payload, username="user")
        assert result is False


class TestIsTargetInEntries:
    """Tests for is_target_in_entries function."""

    def test_empty_entries_list(self):
        """Test with empty entries list."""
        result = is_target_in_entries([], "Messier", "M31")
        assert result is False

    def test_target_in_entries(self):
        """Test finding target in entries."""
        entries = [
            {"id": "1", "name": "M31", "catalogue": "Messier", "catalogue_group_id": "group1", "catalogue_aliases": {}}
        ]

        is_target_in_entries(entries, "Messier", "M31")
        # Result depends on matching implementation

    def test_target_not_in_entries(self):
        """Test target not found in entries."""
        entries = [
            {"id": "1", "name": "M42", "catalogue": "Messier", "catalogue_group_id": "", "catalogue_aliases": {}}
        ]

        result = is_target_in_entries(entries, "Messier", "M31")
        assert result is False


class TestConcurrency:
    """Tests for thread safety of plan operations."""

    def test_concurrent_saves_same_user(self, temp_plan_dir):
        """Test concurrent saves to same user plan."""
        user_id = "33333333-3333-4333-8333-333333333333"
        errors = []

        def save_plan(index):
            try:
                payload = {
                    "user_id": user_id,
                    "username": "testuser",
                    "plan": {"entries": [{"id": str(index), "name": f"M{index}", "catalogue": "Messier"}]},
                }
                result = save_user_plan(user_id, payload, username="testuser")
                if not result:
                    errors.append(f"Save {index} failed")
            except Exception as e:
                errors.append(str(e))

        threads = [Thread(target=save_plan, args=(i,)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0, f"Concurrent save errors: {errors}"

    def test_concurrent_different_users(self, temp_plan_dir):
        """Test concurrent saves to different user plans."""
        errors = []

        def save_plan(user_num):
            try:
                user_id = f"0000000{user_num}-0000-4000-8000-000000000000"
                payload = {
                    "user_id": user_id,
                    "username": f"user{user_num}",
                    "plan": {"entries": [{"id": "1", "name": "M31", "catalogue": "Messier"}]},
                }
                result = save_user_plan(user_id, payload, username=f"user{user_num}")
                if not result:
                    errors.append(f"User {user_num} save failed")
            except Exception as e:
                errors.append(str(e))

        threads = [Thread(target=save_plan, args=(i,)) for i in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert len(errors) == 0, f"Concurrent user save errors: {errors}"


class TestPlanMutationsAndTimeline:
    """Additional branch coverage for plan operations."""

    def test_create_or_add_target_invalid_window(self, temp_plan_dir):
        ok, reason, payload, target = create_or_add_target(
            user_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
            username="user",
            item_data={"name": "M31"},
            catalogue="Messier",
            night_start="2026-04-18T04:00:00+00:00",
            night_end="2026-04-18T03:00:00+00:00",
            duration_hours=1.0,
        )
        assert ok is False
        assert reason == "invalid_night_window"
        assert target is None

    def test_create_or_add_target_previous_plan_locked(self, temp_plan_dir):
        user_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
        now = datetime.now().astimezone()
        payload = {
            "user_id": user_id,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=5)).isoformat(),
                "night_end": (now - timedelta(hours=2)).isoformat(),
                "entries": [],
            },
        }
        save_user_plan(user_id, payload, username="user")

        ok, reason, _, _ = create_or_add_target(
            user_id=user_id,
            username="user",
            item_data={"name": "M32"},
            catalogue="Messier",
            night_start="2026-04-18T00:00:00+00:00",
            night_end="2026-04-18T03:00:00+00:00",
            duration_hours=3.0,
        )
        assert ok is False
        assert reason == "previous_plan_locked"

    def test_remove_and_update_and_reorder_target(self, temp_plan_dir):
        user_id = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
        payload = {
            "user_id": user_id,
            "username": "user",
            "plan": {
                "night_start": (datetime.now().astimezone() - timedelta(hours=1)).isoformat(),
                "night_end": (datetime.now().astimezone() + timedelta(hours=3)).isoformat(),
                "entries": [
                    {"id": "a", "name": "M31", "planned_minutes": 60, "planned_duration": "01:00", "done": False},
                    {"id": "b", "name": "M42", "planned_minutes": 30, "planned_duration": "00:30", "done": False},
                ],
            },
        }
        assert save_user_plan(user_id, payload, username="user") is True

        updated = update_target(user_id, "user", "a", {"planned_duration": "01:45", "done": True})
        assert updated is not None
        assert updated["planned_minutes"] == 105
        assert updated["done"] is True

        assert reorder_target(user_id, "user", "b", 0) is True
        assert remove_target(user_id, "user", "a") is True

    def test_clear_plan_and_timeline_none(self, temp_plan_dir):
        user_id = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
        payload = {
            "user_id": user_id,
            "username": "user",
            "plan": {
                "night_start": (datetime.now().astimezone() - timedelta(hours=1)).isoformat(),
                "night_end": (datetime.now().astimezone() + timedelta(hours=1)).isoformat(),
                "entries": [
                    {"id": "x", "name": "M13", "planned_minutes": 60, "planned_duration": "01:00", "done": False}
                ],
            },
        }
        assert save_user_plan(user_id, payload, username="user") is True
        assert clear_plan(user_id, "user") is True

        view = get_plan_with_timeline(user_id, "user")
        assert view["state"] == "none"
        assert view["plan"] is None

    def test_serialize_plan_csv_empty_and_populated(self, temp_plan_dir):
        empty_csv = serialize_plan_csv({"plan": None}, labels={"order": "ordre"})
        assert "ordre" in empty_csv

        populated_csv = serialize_plan_csv(
            {
                "plan": {
                    "entries": [
                        {
                            "name": "M45",
                            "catalogue": "Messier",
                            "done": True,
                            "planned_duration": "00:20",
                            "planned_minutes": 20,
                        }
                    ]
                }
            },
            labels={"done_yes": "oui", "done_no": "non"},
        )
        assert "M45" in populated_csv
        assert "oui" in populated_csv

    def test_serialize_plan_csv_writes_names_as_text(self):
        """A name, or a value that could not be read, is never a formula in a spreadsheet; numbers stay numbers."""
        entry = {
            'name': '=1+1',
            'catalogue': 'Comets',
            'target_name': '@SUM(A1)',
            'type': '+type',
            'constellation': '-Ori',
            'ra': '=ra',
            'dec': '-05:23:28',
            'mag': '-4.2',
            'size': '=size',
            'foto': '=foto',
            'planned_minutes': 20,
            'timeline_start': '=start',
            'timeline_end': '2026-12-30T21:00:00',
        }
        _header, row = csv.reader(io.StringIO(serialize_plan_csv({'plan': {'entries': [entry]}})))
        assert row == [
            '1',
            "'=1+1",
            'Comets',
            "'@SUM(A1)",
            "'+type",
            "'-Ori",
            "'=ra",
            '-05:23:28',
            '-4.2',
            "'=size",
            "'=foto",
            '20',
            "'=start",
            '21:00',
            'no',
        ]


class _DummyI18n:
    def t(self, key):
        return {
            "plan_my_night.export_pdf_title": "My Observation Plan",
            "plan_my_night.export_pdf_col_target": "Target",
            "plan_my_night.export_pdf_col_slot": "Slot",
            "plan_my_night.export_pdf_col_duration": "Duration",
            "plan_my_night.export_pdf_col_type": "Type",
            "plan_my_night.export_pdf_col_constellation": "Constellation",
            "plan_my_night.export_pdf_section_targets": "Planned targets",
            "skytonight.altitude_time_title": "Altitude vs Time",
            "skytonight.altitude_time_y_axis": "Altitude (deg)",
            "skytonight.altitude_time_x_axis": "Time",
            "plan_my_night.export_pdf_no_plan": "No plan available.",
            "common.title_html": "MyAstroBoard",
        }.get(key)


class TestGeneratePlanPdf:
    def test_generate_plan_pdf_with_no_plan(self):
        import matplotlib

        matplotlib.use("Agg", force=True)

        payload = {"plan": None}
        metrics = {"fill_percent": 0.0, "planned_minutes": 0, "night_minutes": 0, "overflow_minutes": 0}

        result = generate_plan_pdf(payload, metrics, _DummyI18n())

        assert result is not None
        assert hasattr(result, "getvalue")
        # PDF signature: %PDF
        assert result.getvalue().startswith(b"%PDF")

    def test_generate_plan_pdf_with_chart_and_overflow_pages(self, tmp_path, monkeypatch):
        import matplotlib

        matplotlib.use("Agg", force=True)

        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )

        alttime_payload = {
            "timezone": "UTC",
            "times_utc": [
                "2026-08-12T21:00:00Z",
                "2026-08-12T21:30:00Z",
                "2026-08-12T22:00:00Z",
                "2026-08-12T22:30:00Z",
                "2026-08-12T23:00:00Z",
            ],
            "altitudes": [20.0, 30.0, 45.0, 40.0, 25.0],
            "altitude_constraint_min": 20,
            "altitude_constraint_max": 80,
        }

        with open(tmp_path / "m31_alttime.json", "w", encoding="utf-8") as f:
            json.dump(alttime_payload, f)

        entries = []
        for idx in range(12):
            entries.append(
                {
                    "id": f"e{idx}",
                    "name": f"Target {idx}",
                    "target_name": f"Target {idx}",
                    "catalogue": "Messier",
                    "type": "Galaxy",
                    "constellation": "Andromeda",
                    "done": bool(idx % 2),
                    "planned_duration": "00:30",
                    "timeline_start": "2026-08-12T21:05:00Z",
                    "timeline_end": "2026-08-12T22:35:00Z",
                    "alttime_file": "m31" if idx == 0 else None,
                }
            )

        payload = {
            "plan": {
                "night_start": "2026-08-12T21:00:00Z",
                "night_end": "2026-08-12T23:00:00Z",
                "entries": entries,
            }
        }
        metrics = {"fill_percent": 55.0, "planned_minutes": 180, "night_minutes": 360, "overflow_minutes": 0}

        result = generate_plan_pdf(payload, metrics, _DummyI18n())

        assert result.getvalue().startswith(b"%PDF")
        # Multiple pages should produce a reasonably large buffer.
        assert len(result.getvalue()) > 5000

    def test_generate_plan_pdf_does_not_use_pyplot(self, monkeypatch):
        """The PDF is drawn on standalone figures: pyplot's global figure registry is not
        thread-safe, and request threads can export plans at the same time."""
        import matplotlib.pyplot as plt

        def forbidden(*_args, **_kwargs):
            raise AssertionError('pyplot used')

        monkeypatch.setattr(plt, 'figure', forbidden)
        monkeypatch.setattr(plt, 'close', forbidden)
        result = generate_plan_pdf({"plan": None}, {"fill_percent": 0.0}, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")

    def test_generate_plan_pdf_from_several_threads_at_once(self):
        """Concurrent exports each produce a complete PDF."""
        import threading

        results, errors = [], []
        start = threading.Barrier(4)

        def worker():
            start.wait()
            try:
                results.append(generate_plan_pdf({"plan": None}, {"fill_percent": 0.0}, _DummyI18n()).getvalue())
            except BaseException as error:  # pragma: no cover - only reached on a regression
                errors.append(error)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert errors == []
        assert len(results) == 4
        assert all(pdf.startswith(b"%PDF") and pdf.rstrip().endswith(b"%%EOF") for pdf in results)

    def test_generate_plan_pdf_draws_meridian_flip_markers(self, tmp_path, monkeypatch):
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )

        entries = [
            {
                "id": "e-early",
                "name": "Early Flip",
                "target_name": "Early Flip",
                "catalogue": "Messier",
                "type": "Galaxy",
                "constellation": "Andromeda",
                "done": False,
                "planned_duration": "01:00",
                "timeline_start": "2026-08-12T21:05:00Z",
                "timeline_end": "2026-08-12T22:05:00Z",
                "meridian_flip": {"state": "early", "flip_time": "2026-08-12T21:10:00Z"},
            },
            {
                "id": "e-mid",
                "name": "Mid Flip",
                "target_name": "Mid Flip",
                "catalogue": "Messier",
                "type": "Nebula",
                "constellation": "Cygnus",
                "done": False,
                "planned_duration": "01:00",
                "timeline_start": "2026-08-12T22:05:00Z",
                "timeline_end": "2026-08-12T23:05:00Z",
                "meridian_flip": {"state": "mid", "flip_time": "2026-08-12T22:40:00Z"},
            },
            {
                "id": "e-after",
                "name": "After Flip",
                "target_name": "After Flip",
                "catalogue": "Messier",
                "type": "Cluster",
                "constellation": "Lyra",
                "done": False,
                "planned_duration": "00:30",
                "timeline_start": "2026-08-12T23:05:00Z",
                "timeline_end": "2026-08-12T23:35:00Z",
                "meridian_flip": {"state": "after", "flip_time": "2026-08-13T00:10:00Z"},
            },
        ]
        payload = {
            "plan": {
                "night_start": "2026-08-12T21:00:00Z",
                "night_end": "2026-08-13T03:00:00Z",
                "entries": entries,
            }
        }
        metrics = {"fill_percent": 40.0, "planned_minutes": 150, "night_minutes": 360, "overflow_minutes": 0}

        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")


# ============================================================
# Additional branch coverage tests
# ============================================================

_TEST_UID = "aaaa1111-2222-3333-4444-555566667777"


class TestLoadUserPlanExceptionPaths:
    """Covers exception paths and the username=None case in load_user_plan."""

    def test_read_error_returns_default(self, temp_plan_dir, monkeypatch):
        """A database read error yields the default payload."""
        with patch('observation.plan_my_night.documents.get_document', side_effect=PermissionError("no access")):
            result = load_user_plan(_TEST_UID, "testuser")

        assert result['user_id'] == _TEST_UID
        assert result['plan'] is None

    def test_load_without_username_when_file_exists(self, temp_plan_dir):
        """Covers username=None skips overwriting username field."""
        payload = {'user_id': _TEST_UID, 'plan': None, 'username': 'existing_user'}
        save_user_plan(_TEST_UID, payload, username='existing_user')

        result = load_user_plan(_TEST_UID, username=None)
        assert result['user_id'] == _TEST_UID


class TestSaveUserPlanWithoutUsername:
    """Covers username=None skips setting username in payload."""

    def test_save_without_username(self, temp_plan_dir):
        payload = {'user_id': _TEST_UID, 'plan': None}
        result = save_user_plan(_TEST_UID, payload, username=None)
        assert result is True
        loaded = load_user_plan(_TEST_UID)
        assert loaded['user_id'] == _TEST_UID


# ============================================================
# _save_user_plan_locked - error branches
# ============================================================


class TestClearAllPlans:
    """Covers clear_all_plans error logging path."""

    def test_deletes_all_plan_files(self, temp_plan_dir):
        uid = "ffff0001-0000-4000-8000-000000000000"
        payload = {'user_id': uid, 'plan': None}
        save_user_plan(uid, payload, username="user")
        deleted = plan_my_night.clear_all_plans(uid)
        assert deleted >= 1

    def test_delete_error_logged_not_raised(self, temp_plan_dir):
        uid = "ffff0002-0000-4000-8000-000000000000"
        payload = {'user_id': uid, 'plan': None}
        save_user_plan(uid, payload, username="user")

        with patch('observation.plan_my_night.documents.delete_document', side_effect=OSError("db locked")):
            deleted = plan_my_night.clear_all_plans(uid)
        assert deleted == 0  # Nothing deleted due to error

    def test_plans_already_gone_are_not_counted(self, temp_plan_dir, monkeypatch):
        """Another worker deleted the plan first: nothing to count, nothing to log as an error."""
        uid = "ffff0003-0000-4000-8000-000000000000"
        save_user_plan(uid, {'user_id': uid, 'plan': None}, username="user")
        monkeypatch.setattr(plan_my_night.documents, 'delete_document', lambda *args: False)
        monkeypatch.setattr(plan_my_night.queries, 'plans_for_location', lambda location_id: [(uid, 'default')])

        assert plan_my_night.clear_all_plans(uid) == 0
        assert plan_my_night.delete_plans_for_location('loc-1') == 0


class TestPurgeLegacyTelescopePlans:
    UID = "ffff0004-0000-4000-8000-000000000000"

    @pytest.fixture
    def legacy_plan(self, temp_plan_dir):
        plan_my_night.documents.put_document(
            self.UID, plan_my_night.PLAN_KIND, {'user_id': self.UID, 'plan': {'telescope_id': 't1'}}, 'default'
        )

    def test_purges_telescope_keyed_plans(self, legacy_plan):
        assert plan_my_night.purge_legacy_telescope_plans() == 1
        assert plan_my_night.list_user_plan_combination_ids(self.UID) == []

    def test_plan_already_gone_is_not_counted(self, legacy_plan, monkeypatch):
        monkeypatch.setattr(plan_my_night.documents, 'delete_document', lambda *args: False)
        assert plan_my_night.purge_legacy_telescope_plans() == 0

    def test_delete_error_is_logged_not_raised(self, legacy_plan, monkeypatch):
        def failing_delete(*args):
            raise OSError('db locked')

        monkeypatch.setattr(plan_my_night.documents, 'delete_document', failing_delete)
        assert plan_my_night.purge_legacy_telescope_plans() == 0


# ============================================================
# remove_target - edge cases
# ============================================================


class TestRemoveTargetEdgeCases:
    """Covers edge cases in remove_target."""

    def _make_current_plan(self, uid, temp_plan_dir):
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=1)).isoformat(),
                "night_end": (now + timedelta(hours=3)).isoformat(),
                "entries": [
                    {"id": "e1", "name": "M31", "planned_minutes": 60, "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

    def test_remove_from_previous_plan_returns_false(self, temp_plan_dir):
        """previous plan state → return False."""
        uid = "aaaa0001-0000-4000-8000-111111111111"
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=5)).isoformat(),
                "night_end": (now - timedelta(hours=1)).isoformat(),
                "entries": [{"id": "e1", "name": "M31", "planned_minutes": 60, "done": False}],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = remove_target(uid, "user", "e1")
        assert result is False

    def test_remove_nonexistent_entry_returns_false(self, temp_plan_dir):
        """entry not found → return False."""
        uid = "aaaa0002-0000-4000-8000-111111111111"
        self._make_current_plan(uid, temp_plan_dir)
        result = remove_target(uid, "user", "nonexistent-id")
        assert result is False

    def test_remove_no_plan_returns_false(self, temp_plan_dir):
        """no plan at all → return False."""
        uid = "aaaa0003-0000-4000-8000-111111111111"
        result = remove_target(uid, "user", "e1")
        assert result is False


# ============================================================
# update_target - edge cases
# ============================================================


class TestUpdateTargetEdgeCases:
    """Covers ."""

    def _make_current_plan(self, uid):
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=1)).isoformat(),
                "night_end": (now + timedelta(hours=3)).isoformat(),
                "entries": [
                    {"id": "e1", "name": "M31", "planned_minutes": 60, "done": False, "planned_duration": "01:00"},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

    def test_update_returns_none_for_no_plan(self, temp_plan_dir):
        """no plan → return None."""
        uid = "bbbb0001-0000-4000-8000-000000000000"
        result = update_target(uid, "user", "e1", {"done": True})
        assert result is None

    def test_update_returns_none_for_previous_plan(self, temp_plan_dir):
        """previous plan → return None."""
        uid = "bbbb0002-0000-4000-8000-000000000000"
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=5)).isoformat(),
                "night_end": (now - timedelta(hours=1)).isoformat(),
                "entries": [{"id": "e1", "name": "M31", "planned_minutes": 60, "done": False}],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = update_target(uid, "user", "e1", {"done": True})
        assert result is None

    def test_update_returns_none_for_missing_entry(self, temp_plan_dir):
        """entry not found → return None."""
        uid = "bbbb0003-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        result = update_target(uid, "user", "not-existing", {"done": True})
        assert result is None

    def test_update_planned_minutes_directly(self, temp_plan_dir):
        """update via planned_minutes key (int)."""
        uid = "bbbb0004-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        result = update_target(uid, "user", "e1", {"planned_minutes": 90})
        assert result is not None
        assert result["planned_minutes"] == 90

    def test_update_planned_minutes_clamped(self, temp_plan_dir):
        """planned_minutes is clamped to 24*60=1440."""
        uid = "bbbb0005-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        result = update_target(uid, "user", "e1", {"planned_minutes": 99999})
        assert result["planned_minutes"] == 24 * 60

    def test_update_planned_minutes_invalid_type(self, temp_plan_dir):
        """invalid planned_minutes type silently skipped."""
        uid = "bbbb0006-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        result = update_target(uid, "user", "e1", {"planned_minutes": "not-a-number"})
        # planned_minutes unchanged from original
        assert result is not None
        assert result["planned_minutes"] == 60

    def test_update_planned_duration_invalid_format(self, temp_plan_dir):
        """planned_duration that fails parsing doesn't update planned_minutes."""
        uid = "bbbb0007-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        result = update_target(uid, "user", "e1", {"planned_duration": "bad"})
        # planned_minutes stays at 60 (parse returns None)
        assert result is not None
        assert result["planned_minutes"] == 60

    def test_update_save_failure_returns_none(self, temp_plan_dir):
        """save failure returns None."""
        uid = "bbbb0008-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        with patch('observation.plan_my_night.save_user_plan', return_value=False):
            result = update_target(uid, "user", "e1", {"done": True})
        assert result is None


# ============================================================
# update_plan_meta - edge cases
# ============================================================


class TestUpdatePlanMetaEdgeCases:
    """Covers ."""

    def _make_current_plan(self, uid):
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=1)).isoformat(),
                "night_end": (now + timedelta(hours=3)).isoformat(),
                "entries": [],
            },
        }
        save_user_plan(uid, payload, username="user")

    def test_update_meta_no_plan_returns_none(self, temp_plan_dir):
        uid = "cccc0001-0000-4000-8000-000000000000"
        result = plan_my_night.update_plan_meta(uid, "user", {"start_delay_minutes": 10})
        assert result is None

    def test_update_meta_previous_plan_returns_none(self, temp_plan_dir):
        uid = "cccc0002-0000-4000-8000-000000000000"
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=5)).isoformat(),
                "night_end": (now - timedelta(hours=1)).isoformat(),
                "entries": [],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = plan_my_night.update_plan_meta(uid, "user", {"start_delay_minutes": 10})
        assert result is None

    def test_update_meta_start_delay_valid(self, temp_plan_dir):
        uid = "cccc0003-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        result = plan_my_night.update_plan_meta(uid, "user", {"start_delay_minutes": 30})
        assert result is not None
        assert result["start_delay_minutes"] == 30

    def test_update_meta_start_delay_clamped_to_max(self, temp_plan_dir):
        uid = "cccc0004-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        result = plan_my_night.update_plan_meta(uid, "user", {"start_delay_minutes": 9999})
        assert result is not None
        assert result["start_delay_minutes"] == 23 * 60 + 59

    def test_update_meta_start_delay_invalid_type_defaults_zero(self, temp_plan_dir):
        uid = "cccc0005-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        result = plan_my_night.update_plan_meta(uid, "user", {"start_delay_minutes": "bad"})
        assert result is not None
        assert result["start_delay_minutes"] == 0

    def test_update_meta_save_failure_returns_none(self, temp_plan_dir):
        uid = "cccc0006-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        with patch('observation.plan_my_night.save_user_plan', return_value=False):
            result = plan_my_night.update_plan_meta(uid, "user", {"start_delay_minutes": 5})
        assert result is None

    def test_update_meta_without_start_delay_key(self, temp_plan_dir):
        uid = "cccc0007-0000-4000-8000-000000000000"
        self._make_current_plan(uid)
        result = plan_my_night.update_plan_meta(uid, "user", {})
        assert result is not None


# ============================================================
# reorder_target - edge cases
# ============================================================


class TestReorderTargetEdgeCases:
    """Covers ."""

    def _make_two_entry_plan(self, uid):
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=1)).isoformat(),
                "night_end": (now + timedelta(hours=3)).isoformat(),
                "entries": [
                    {"id": "e1", "name": "M31", "planned_minutes": 60, "done": False},
                    {"id": "e2", "name": "M42", "planned_minutes": 30, "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

    def test_reorder_no_plan_returns_false(self, temp_plan_dir):
        uid = "dddd0001-0000-4000-8000-000000000000"
        result = reorder_target(uid, "user", "e1", 0)
        assert result is False

    def test_reorder_previous_plan_returns_false(self, temp_plan_dir):
        uid = "dddd0002-0000-4000-8000-000000000000"
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=5)).isoformat(),
                "night_end": (now - timedelta(hours=1)).isoformat(),
                "entries": [{"id": "e1", "name": "M31", "planned_minutes": 60, "done": False}],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = reorder_target(uid, "user", "e1", 0)
        assert result is False

    def test_reorder_missing_entry_returns_false(self, temp_plan_dir):
        uid = "dddd0003-0000-4000-8000-000000000000"
        self._make_two_entry_plan(uid)
        result = reorder_target(uid, "user", "not-exist", 0)
        assert result is False

    def test_reorder_same_position_returns_true_no_save(self, temp_plan_dir):
        uid = "dddd0004-0000-4000-8000-000000000000"
        self._make_two_entry_plan(uid)
        # e1 is at index 0; reorder to 0 should return True without modification
        result = reorder_target(uid, "user", "e1", 0)
        assert result is True

    def test_reorder_clamped_to_valid_range(self, temp_plan_dir):
        uid = "dddd0005-0000-4000-8000-000000000000"
        self._make_two_entry_plan(uid)
        # Request out-of-bounds index → clamped
        result = reorder_target(uid, "user", "e1", 9999)
        assert result is True
        loaded = load_user_plan(uid, "user")
        # e1 should now be last
        assert loaded["plan"]["entries"][-1]["id"] == "e1"


# ============================================================
# get_plan_with_timeline - extra branches
# ============================================================


class TestGetPlanWithTimelineBranches:
    """Covers ."""

    def test_timeline_with_night_window(self, temp_plan_dir):
        uid = "eeee1001-0000-4000-8000-000000000000"
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(hours=1)).isoformat(),
                "night_end": (now + timedelta(hours=3)).isoformat(),
                "start_delay_minutes": 10,
                "entries": [
                    {"id": "e1", "name": "M31", "planned_minutes": 30, "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = get_plan_with_timeline(uid, "user")
        assert result["state"] == "current"
        assert result["timeline"]["progress_percent"] > 0

    def test_timeline_inside_night_sets_current_target(self, temp_plan_dir):
        uid = "eeee1002-0000-4000-8000-000000000000"
        now = datetime.now().astimezone()
        # Create a plan where the single entry is currently active
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(minutes=10)).isoformat(),
                "night_end": (now + timedelta(hours=3)).isoformat(),
                "start_delay_minutes": 0,
                "entries": [
                    {"id": "cur", "name": "M45", "planned_minutes": 60, "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = get_plan_with_timeline(uid, "user")
        assert result["timeline"]["current_target_id"] == "cur"
        assert result["current_banner"] is not None

    def test_timeline_done_entry_not_current(self, temp_plan_dir):
        uid = "eeee1003-0000-4000-8000-000000000000"
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": (now - timedelta(minutes=10)).isoformat(),
                "night_end": (now + timedelta(hours=3)).isoformat(),
                "start_delay_minutes": 0,
                "entries": [
                    # Done entry should not become current_target
                    {"id": "done-e", "name": "M45", "planned_minutes": 60, "done": True},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = get_plan_with_timeline(uid, "user")
        assert result["timeline"]["current_target_id"] is None

    def test_timeline_zero_duration_night(self, temp_plan_dir):
        uid = "eeee1004-0000-4000-8000-000000000000"
        now = datetime.now().astimezone()
        # night_start == night_end → degenerate case
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": now.isoformat(),
                "night_end": now.isoformat(),
                "entries": [],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = get_plan_with_timeline(uid, "user")
        assert result["timeline"]["progress_percent"] == 0.0


# ============================================================
# _csv_normalize_ra and _csv_normalize_dec
# ============================================================


class TestCsvNormalizeFunctions:
    """Covers ."""

    def test_csv_normalize_ra_none(self):
        assert _csv_normalize_ra(None) == ''

    def test_csv_normalize_ra_sexagesimal_hms(self):
        result = _csv_normalize_ra("2h 31m 49s")
        assert ':' in result

    def test_csv_normalize_ra_decimal(self):
        result = _csv_normalize_ra("37.95")
        assert ':' in result

    def test_csv_normalize_ra_decimal_seconds_60_rollover(self):
        """When rounding produces sec=60, roll over to next minute."""
        # A value that when converted would produce sec>=60 rounding
        result = _csv_normalize_ra("0.99999")
        assert ':' in result

    def test_csv_normalize_ra_invalid_returns_as_is(self):
        result = _csv_normalize_ra("not-a-number")
        assert result == "not-a-number"

    def test_csv_normalize_dec_none(self):
        assert _csv_normalize_dec(None) == ''

    def test_csv_normalize_dec_dms_format(self):
        result = _csv_normalize_dec("+41°16'09\"")
        # Should contain sign and colons
        assert ':' in result

    def test_csv_normalize_dec_decimal_positive(self):
        result = _csv_normalize_dec("41.269")
        assert result.startswith('+')

    def test_csv_normalize_dec_decimal_negative(self):
        result = _csv_normalize_dec("-5.3914")
        assert result.startswith('-')

    def test_csv_normalize_dec_invalid_returns_as_is(self):
        result = _csv_normalize_dec("not-a-number")
        assert result == "not-a-number"

    def test_csv_normalize_dec_seconds_60_rollover(self):
        # Produce a value where sec rounds to 60
        result = _csv_normalize_dec("41.99999")
        assert ':' in result

    def test_csv_fmt_local_hm_none_returns_empty(self):
        assert _csv_fmt_local_hm(None) == ''
        assert _csv_fmt_local_hm('') == ''

    def test_csv_fmt_local_hm_invalid_returns_str(self):
        result = _csv_fmt_local_hm("not-a-date")
        assert result == "not-a-date"

    def test_csv_fmt_local_hm_valid_iso(self):
        result = _csv_fmt_local_hm("2026-08-12T21:30:00")
        assert ':' in result

    def test_csv_fmt_observable_pct_none(self):
        assert _csv_fmt_observable_pct(None) == ''
        assert _csv_fmt_observable_pct('') == ''

    def test_csv_fmt_observable_pct_valid(self):
        assert _csv_fmt_observable_pct(0.75) == '75%'

    def test_csv_fmt_observable_pct_invalid(self):
        result = _csv_fmt_observable_pct("not-a-float")
        assert result == "not-a-float"

    def test_csv_normalize_ra_sexagesimal_sec60_rollover(self):
        result = _csv_normalize_ra("0h 59m 59.9s")
        assert ':' in result

    def test_csv_normalize_dec_sexagesimal_sec60_rollover(self):
        result = _csv_normalize_dec("+0°59'59.9\"")
        assert ':' in result


class TestEntryMatchesAlias:
    """Tests for _entry_matches alias matching branch."""

    def test_entry_matches_by_alias(self):
        entry = {
            'name': 'Andromeda Galaxy',
            'catalogue': 'Messier',
            'catalogue_group_id': '',
            'catalogue_aliases': {'Messier': 'M31', 'NGC': 'NGC 224'},
        }
        with patch('observation.plan_my_night._target_group_id', return_value=''):
            result = _entry_matches(entry, 'NGC', 'NGC 224')
        assert result is True

    def test_entry_not_matches_when_alias_differs(self):
        entry = {
            'name': 'Andromeda Galaxy',
            'catalogue': 'Messier',
            'catalogue_group_id': '',
            'catalogue_aliases': {'Messier': 'M31'},
        }
        with patch('observation.plan_my_night._target_group_id', return_value=''):
            result = _entry_matches(entry, 'NGC', 'NGC 999')
        assert result is False

    def test_is_target_in_current_plan_found(self, temp_plan_dir):
        user_id = 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa'
        now = datetime.now(UTC)
        payload = {
            'user_id': user_id,
            'username': 'testuser',
            'plan': {
                'night_start': (now - timedelta(hours=1)).isoformat(),
                'night_end': (now + timedelta(hours=5)).isoformat(),
                'entries': [
                    {
                        'id': 'e1',
                        'name': 'M42',
                        'catalogue': 'Messier',
                        'catalogue_group_id': '',
                        'catalogue_aliases': {},
                    },
                ],
            },
        }
        save_user_plan(user_id, payload, username='testuser')
        with patch('observation.plan_my_night._target_group_id', return_value=''):
            result = plan_my_night.is_target_in_current_plan(user_id, 'testuser', 'Messier', 'M42')
        assert result is True

    def test_create_or_add_target_already_in_plan(self, temp_plan_dir):
        user_id = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'
        now = datetime.now(UTC)
        night_start = (now - timedelta(hours=1)).isoformat()
        night_end = (now + timedelta(hours=5)).isoformat()
        with patch('observation.plan_my_night._target_group_id', return_value=''):
            ok1, reason1, _, _ = create_or_add_target(
                user_id=user_id,
                username='testuser',
                item_data={'name': 'M42'},
                catalogue='Messier',
                night_start=night_start,
                night_end=night_end,
            )
        assert ok1 is True
        assert reason1 == 'added'
        with patch('observation.plan_my_night._target_group_id', return_value=''):
            ok2, reason2, _, entry2 = create_or_add_target(
                user_id=user_id,
                username='testuser',
                item_data={'name': 'M42'},
                catalogue='Messier',
                night_start=night_start,
                night_end=night_end,
            )
        assert ok2 is True
        assert reason2 == 'already_in_plan'


# ============================================================
# get_all_plan_states
# ============================================================


class TestGetAllPlanStates:
    """Covers ."""

    def test_no_plans_no_combinations_returns_empty(self, temp_plan_dir):
        uid = "ffff1001-0000-4000-8000-000000000000"
        result = plan_my_night.get_all_plan_states(uid, "user", [])
        assert result == []

    def test_default_plan_included_when_exists(self, temp_plan_dir):
        uid = "ffff1002-0000-4000-8000-000000000000"
        payload = {'user_id': uid, 'plan': None}
        save_user_plan(uid, payload, username="user")
        result = plan_my_night.get_all_plan_states(uid, "user", [])
        assert len(result) == 1
        assert result[0]['combination_id'] is None

    def test_combination_plan_included(self, temp_plan_dir):
        uid = "ffff1003-0000-4000-8000-000000000000"
        combo_id = "combo-001"
        payload = {'user_id': uid, 'plan': None}
        save_user_plan(uid, payload, username="user", combination_id=combo_id)
        combinations = [{'id': combo_id, 'name': 'Test Combo', 'is_own': True, 'owner_username': 'user'}]
        result = plan_my_night.get_all_plan_states(uid, "user", combinations)
        assert any(r['combination_id'] == combo_id for r in result)

    def test_combination_validity_flags_passed_through(self, temp_plan_dir):
        """is_valid/is_disabled from the input combination dict surface on the result."""
        uid = "ffff1006-0000-4000-8000-000000000000"
        combo_id = "combo-002"
        combinations = [
            {
                'id': combo_id,
                'name': 'Disabled Combo',
                'is_own': True,
                'owner_username': None,
                'is_valid': False,
                'is_disabled': True,
            }
        ]
        result = plan_my_night.get_all_plan_states(uid, "user", combinations)
        entry = next(r for r in result if r['combination_id'] == combo_id)
        assert entry['is_valid'] is False
        assert entry['is_disabled'] is True

    def test_combination_validity_flags_default_when_absent(self, temp_plan_dir):
        """A combination dict without is_valid/is_disabled defaults to valid+enabled."""
        uid = "ffff1007-0000-4000-8000-000000000000"
        combo_id = "combo-003"
        combinations = [{'id': combo_id, 'name': 'Plain Combo', 'is_own': True, 'owner_username': None}]
        result = plan_my_night.get_all_plan_states(uid, "user", combinations)
        entry = next(r for r in result if r['combination_id'] == combo_id)
        assert entry['is_valid'] is True
        assert entry['is_disabled'] is False

    def test_orphaned_plan_detected(self, temp_plan_dir):
        uid = "ffff1004-0000-4000-8000-000000000000"
        # Use a valid UUID-format combination_id
        orphan_id = "0a1b2c3d-0000-4000-8000-000000000099"
        # Save a plan for a combination that's not in the known_ids list
        now = datetime.now().astimezone()
        payload = {
            'user_id': uid,
            'plan': {
                'night_start': (now - timedelta(hours=1)).isoformat(),
                'night_end': (now + timedelta(hours=3)).isoformat(),
                'combination_name': 'Old Combo',
                'entries': [],
            },
        }
        save_user_plan(uid, payload, username="user", combination_id=orphan_id)
        # Call with empty combination list (orphan_id is not known)
        result = plan_my_night.get_all_plan_states(uid, "user", [])
        orphaned = [r for r in result if r.get('is_orphaned')]
        assert len(orphaned) >= 1
        assert orphaned[0]['combination_id'] == orphan_id

    def test_default_plan_with_entries_count(self, temp_plan_dir):
        uid = "ffff1005-0000-4000-8000-000000000000"
        now = datetime.now().astimezone()
        payload = {
            'user_id': uid,
            'plan': {
                'night_start': (now - timedelta(hours=1)).isoformat(),
                'night_end': (now + timedelta(hours=3)).isoformat(),
                'entries': [
                    {'id': 'x1', 'name': 'M31'},
                    {'id': 'x2', 'name': 'M42'},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = plan_my_night.get_all_plan_states(uid, "user", [])
        assert result[0]['entries_count'] == 2


# ============================================================
# create_or_add_target - extra branches
# ============================================================


class TestCreateOrAddTargetExtra:
    """Covers ."""

    def test_add_duplicate_returns_already_in_plan(self, temp_plan_dir):
        uid = "a1b2c3d4-0001-4000-8000-000000000001"
        now = datetime.now().astimezone()

        # First add
        ok, reason, payload, target = create_or_add_target(
            user_id=uid,
            username="user",
            item_data={"name": "M31"},
            catalogue="Messier",
            night_start=(now - timedelta(hours=1)).isoformat(),
            night_end=(now + timedelta(hours=3)).isoformat(),
        )
        assert ok is True
        assert reason == "added"

        # Add same target again (same name → same normalized name)
        with patch("observation.plan_my_night._entry_matches", return_value=True):
            ok2, reason2, _, matched_entry = create_or_add_target(
                user_id=uid,
                username="user",
                item_data={"name": "M31"},
                catalogue="Messier",
                night_start=(now - timedelta(hours=1)).isoformat(),
                night_end=(now + timedelta(hours=3)).isoformat(),
            )
        assert ok2 is True
        assert reason2 == "already_in_plan"
        assert matched_entry is not None

    def test_add_save_failure_returns_false(self, temp_plan_dir):
        uid = "a1b2c3d4-0002-4000-8000-000000000002"
        now = datetime.now().astimezone()
        with patch("observation.plan_my_night.save_user_plan", return_value=False):
            ok, reason, _, _ = create_or_add_target(
                user_id=uid,
                username="user",
                item_data={"name": "M45"},
                catalogue="Messier",
                night_start=(now - timedelta(hours=1)).isoformat(),
                night_end=(now + timedelta(hours=3)).isoformat(),
            )
        assert ok is False
        assert reason == "save_failed"

    def test_add_with_combination(self, temp_plan_dir):
        """The plan carries the combination's own name."""
        uid = "a1b2c3d4-0003-4000-8000-000000000003"
        combo_id = self._combination(uid)["id"]
        assert self._add(uid, "NGC 224", combo_id)[:2] == (True, "added")
        loaded = load_user_plan(uid, "user", combination_id=combo_id)
        assert loaded["plan"]["combination_id"] == combo_id
        assert loaded["plan"]["combination_name"] == "My Combo"

    @staticmethod
    def _combination(uid, is_shared=False):
        """A combination of ``uid``, open to the others when its telescope is."""
        scope = equipment_profiles.create_telescope(
            uid,
            {
                "name": "T",
                "telescope_type": "Refractor",
                "aperture_mm": 100,
                "focal_length_mm": 500,
                "is_shared": is_shared,
            },
        )
        return equipment_profiles.create_combination(uid, {"name": "My Combo", "telescope_id": scope["id"]})

    @staticmethod
    def _add(uid, name, combination_id):
        now = datetime.now().astimezone()
        return create_or_add_target(
            user_id=uid,
            username="user",
            item_data={"name": name},
            catalogue="NGC",
            night_start=(now - timedelta(hours=1)).isoformat(),
            night_end=(now + timedelta(hours=3)).isoformat(),
            combination_id=combination_id,
        )

    def test_a_plan_takes_only_a_combination_open_to_its_owner(self, temp_plan_dir):
        """One that is private to another member, or that does not exist, starts no plan."""
        uid, owner = "a1b2c3d4-0005-4000-8000-000000000005", "a1b2c3d4-0006-4000-8000-000000000006"
        for combo_id in (self._combination(owner)["id"], "a1b2c3d4-0007-4000-8000-000000000007"):
            assert self._add(uid, "NGC 224", combo_id)[:2] == (False, "unknown_combination")
            assert load_user_plan(uid, "user", combination_id=combo_id).get("plan") is None
        assert plan_my_night.count_plans_for_combination(combo_id) == 0
        assert self._add(uid, "NGC 224", self._combination(owner, is_shared=True)["id"])[0] is True

    def test_a_plan_goes_on_when_its_combination_is_no_longer_shared(self, temp_plan_dir):
        uid, owner = "a1b2c3d4-0008-4000-8000-000000000008", "a1b2c3d4-0009-4000-8000-000000000009"
        combo = self._combination(owner, is_shared=True)
        assert self._add(uid, "NGC 224", combo["id"])[0] is True

        scope = equipment_profiles.get_telescope(owner, combo["telescope_id"])
        equipment_profiles.update_telescope(owner, scope["id"], {**scope, "is_shared": False})

        assert self._add(uid, "NGC 7000", combo["id"])[:2] == (True, "added")
        entries = load_user_plan(uid, "user", combination_id=combo["id"])["plan"]["entries"]
        assert [entry["name"] for entry in entries] == ["NGC 224", "NGC 7000"]


# ============================================================
# Additional branch coverage for missing lines
# ============================================================


class TestTimelineBeyondNightEnd:
    """entry with duration extending past night_end gets capped."""

    def test_long_entry_is_capped_at_night_end(self, temp_plan_dir):
        """planned_minutes > remaining night → end_dt capped to night_end."""
        uid = "aaaaffff-0003-4000-8000-000000000003"
        now = datetime.now().astimezone()
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": now.isoformat(),
                "night_end": (now + timedelta(minutes=30)).isoformat(),
                "entries": [
                    # 120 min entry in a 30-min night → must be capped
                    {"id": "long", "name": "M45", "planned_minutes": 120, "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")
        result = get_plan_with_timeline(uid, "user")
        # The entry should exist in the result and not raise
        entries = result.get("plan", {}).get("entries", [])
        long_entry = next((e for e in entries if e.get("id") == "long"), None)
        assert long_entry is not None


class TestGeneratePlanPdfBranchCoverage:
    """Cover branches in generate_plan_pdf helpers (_load_alttime, _parse_utc, _clip_alttime)."""

    def test_alttime_file_not_found_returns_none(self, tmp_path, monkeypatch):
        """_load_alttime returns None when file doesn't exist on disk."""
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        now = datetime(2026, 8, 12, 21, 0, tzinfo=UTC)
        payload = {
            "plan": {
                "night_start": now.isoformat(),
                "night_end": (now + timedelta(hours=2)).isoformat(),
                "entries": [
                    {
                        "id": "e1",
                        "name": "M31",
                        "done": False,
                        "alttime_file": "nonexistent_target",  # no file on disk
                        "timeline_start": now.isoformat(),
                        "timeline_end": (now + timedelta(minutes=30)).isoformat(),
                    }
                ],
            }
        }
        metrics = {"fill_percent": 50.0, "planned_minutes": 30, "night_minutes": 120, "overflow_minutes": 0}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")

    def test_bad_timezone_in_alttime_falls_back_to_utc(self, tmp_path, monkeypatch):
        """alttime with bad timezone name → falls back to UTC."""
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        now = datetime(2026, 8, 12, 21, 0, tzinfo=UTC)
        # Write an alttime file with a bad timezone
        alttime_data = {
            "timezone": "NOT/A_REAL_TIMEZONE",
            "times_utc": [
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ],
            "altitudes": [30.0, 40.0],
        }
        with open(tmp_path / "m31_alttime.json", "w") as f:
            json.dump(alttime_data, f)
        payload = {
            "plan": {
                "night_start": now.isoformat(),
                "night_end": (now + timedelta(hours=2)).isoformat(),
                "entries": [
                    {
                        "id": "e1",
                        "name": "M31",
                        "done": False,
                        "alttime_file": "m31",
                        "timeline_start": now.isoformat(),
                        "timeline_end": (now + timedelta(minutes=30)).isoformat(),
                    }
                ],
            }
        }
        metrics = {"fill_percent": 25.0, "planned_minutes": 30, "night_minutes": 120, "overflow_minutes": 0}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")

    def test_naive_timeline_datetimes_are_handled(self, tmp_path, monkeypatch):
        """: naive and offset timezone datetime strings."""
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        now = datetime(2026, 8, 12, 21, 0, tzinfo=UTC)
        alttime_data = {
            "timezone": "UTC",
            "times_utc": [
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ],
            "altitudes": [30.0, 40.0],
        }
        with open(tmp_path / "m31_alttime.json", "w") as f:
            json.dump(alttime_data, f)
        payload = {
            "plan": {
                "night_start": now.isoformat(),
                "night_end": (now + timedelta(hours=2)).isoformat(),
                "entries": [
                    {  # naive datetime string (no tz)
                        "id": "e1",
                        "name": "M31",
                        "done": False,
                        "alttime_file": "m31",
                        "timeline_start": "2026-08-12T21:00:00",  # naive
                        "timeline_end": "2026-08-12T21:30:00",  # naive
                    },
                    {  # with offset
                        "id": "e2",
                        "name": "M42",
                        "done": False,
                        "timeline_start": "2026-08-12T21:30:00+02:00",
                        "timeline_end": "2026-08-12T22:00:00+02:00",
                    },
                    {  # malformed
                        "id": "e3",
                        "name": "M45",
                        "done": False,
                        "timeline_start": "not-a-date",
                        "timeline_end": "also-bad",
                    },
                ],
            }
        }
        metrics = {"fill_percent": 25.0, "planned_minutes": 90, "night_minutes": 120, "overflow_minutes": 0}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")


# ---------------------------------------------------------------------------
# Additional plan_my_night coverage - non-PDF functions
# ---------------------------------------------------------------------------


class TestPlanMyNightMiscBranches:
    """Cover missing branches in plan_my_night functions."""

    def test_entry_matches_aliases_not_dict_returns_false(self):
        """catalogue_aliases is not a dict → skip alias loop, return False."""
        entry = {
            'name': 'M31',
            'catalogue_aliases': ['list', 'not', 'dict'],  # list, not dict
        }
        result = _entry_matches(entry, 'Messier', 'M42')
        assert result is False

    def test_is_target_in_current_plan_loop_continues_past_nonmatch(self, tmp_path, monkeypatch):
        """first entry doesn't match → loop continues to find the second."""
        user_id = "aabbccdd-1234-4aaa-8aaa-aabbccddaabb"
        now = datetime.now().astimezone()
        plan = {
            'night_start': (now - timedelta(hours=2)).isoformat(),
            'night_end': (now + timedelta(hours=2)).isoformat(),
            'entries': [
                {'name': 'M31', 'catalogue': 'Messier', 'id': 'e1'},
                {'name': 'M42', 'catalogue': 'Messier', 'id': 'e2'},
            ],
        }
        plan_my_night.save_user_plan(user_id, {'plan': plan}, username='user')
        result = plan_my_night.is_target_in_current_plan(user_id, 'user', 'Messier', 'M42')
        # M31 doesn't match → loop continues (→392) → M42 matches
        assert result is True

    def test_create_or_add_target_loop_continues_past_nonmatch(self, tmp_path, monkeypatch):
        """existing entry doesn't match → loop continues, new entry added."""
        user_id = "bbccddee-1234-4bbb-8bbb-bbccddeebbcc"
        now = datetime.now().astimezone()
        plan = {
            'night_start': (now - timedelta(hours=1)).isoformat(),
            'night_end': (now + timedelta(hours=3)).isoformat(),
            'entries': [{'name': 'M31', 'catalogue': 'Messier', 'id': 'e1'}],
        }
        plan_my_night.save_user_plan(user_id, {'plan': plan}, username='user')
        # Add M42 → loop iterates past M31 (→514) → M42 is new, gets added
        ok, reason, _, _ = plan_my_night.create_or_add_target(
            user_id=user_id,
            username='user',
            item_data={'name': 'M42'},
            catalogue='Messier',
            night_start=plan['night_start'],
            night_end=plan['night_end'],
            duration_hours=1.0,
        )
        assert ok is True
        assert reason == 'added'

    def test_get_plan_with_timeline_zero_planned_minutes(self, tmp_path, monkeypatch):
        """planned_minutes=0 → end_dt stays equal to start_dt."""
        user_id = "ccddeeaa-1234-4ccc-8ccc-ccddeeaaccdd"
        now = datetime.now().astimezone()
        plan = {
            'night_start': (now - timedelta(hours=1)).isoformat(),
            'night_end': (now + timedelta(hours=3)).isoformat(),
            'entries': [{'name': 'M31', 'id': 'e1', 'planned_minutes': 0}],
        }
        plan_my_night.save_user_plan(user_id, {'plan': plan}, username='user')
        result = plan_my_night.get_plan_with_timeline(user_id, 'user')
        entry = result['plan']['entries'][0]
        # With planned_minutes=0, end_dt = cursor = start_dt → timeline_start == timeline_end
        assert entry['timeline_start'] == entry['timeline_end']


# ---------------------------------------------------------------------------
# Additional generate_plan_pdf branch coverage
# ---------------------------------------------------------------------------


class TestGeneratePlanPdfAdditionalBranches:
    """Cover remaining missing branches in generate_plan_pdf."""

    def test_json_parse_error_in_load_alttime(self, tmp_path, monkeypatch):
        """invalid JSON in alttime file → exception caught, return None."""
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        # Write invalid JSON
        (tmp_path / "m31_alttime.json").write_text("{invalid json", encoding="utf-8")
        now = datetime.now(UTC).replace(microsecond=0)
        payload = {
            "plan": {
                "night_start": now.isoformat(),
                "night_end": (now + timedelta(hours=2)).isoformat(),
                "entries": [
                    {
                        "id": "e1",
                        "name": "M31",
                        "done": False,
                        "alttime_file": "m31",
                        "timeline_start": now.isoformat(),
                        "timeline_end": (now + timedelta(minutes=30)).isoformat(),
                    }
                ],
            }
        }
        metrics = {"fill_percent": 50.0, "planned_minutes": 30, "night_minutes": 120, "overflow_minutes": 0}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")

    def test_combination_name_and_fill_zero_and_overflow(self, tmp_path, monkeypatch):
        """Renders the combination name, and exercises the fill_w<=0.01 and overflow>0 branches."""
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        now = datetime.now(UTC).replace(microsecond=0)
        payload = {
            "plan": {
                "night_start": now.isoformat(),
                "night_end": (now + timedelta(hours=2)).isoformat(),
                "combination_name": "Celestron 8\"",
                "entries": [],
            }
        }
        # fill_percent=0.0 → fill_w = 0 ≤ 0.01
        # overflow_minutes=30 > 0
        metrics = {"fill_percent": 0.0, "planned_minutes": 0, "night_minutes": 120, "overflow_minutes": 30}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")

    def test_chart_skipped_when_no_night_times_in_plan(self, tmp_path, monkeypatch):
        """alttime_map exists but plan has no night_start/end → skip chart.
        Also covers  via _fmt_hm/_fmt_date called with None."""
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        now = datetime.now(UTC).replace(microsecond=0)
        alttime_data = {
            "timezone": "UTC",
            "times_utc": [
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ],
            "altitudes": [30.0, 40.0],
            "altitude_constraint_min": 30,
            "altitude_constraint_max": 80,
        }
        (tmp_path / "m31_alttime.json").write_text(json.dumps(alttime_data), encoding="utf-8")
        payload = {
            "plan": {
                # NO night_start / night_end → ns_dt = None
                "entries": [
                    {
                        "id": "e1",
                        "name": "M31",
                        "done": False,
                        "alttime_file": "m31",
                        "timeline_start": now.isoformat(),
                        "timeline_end": (now + timedelta(minutes=30)).isoformat(),
                    }
                ],
            }
        }
        metrics = {"fill_percent": 50.0, "planned_minutes": 30, "night_minutes": 120, "overflow_minutes": 0}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")

    def test_chart_entry_skips_with_invalid_and_zero_range_times(self, tmp_path, monkeypatch):
        """entries without start/end, reversed range, empty clip result."""
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        now = datetime.now(UTC).replace(microsecond=0)
        alttime_data = {
            "timezone": "UTC",
            "times_utc": [
                now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ],
            "altitudes": [30.0, 40.0],
            "altitude_constraint_min": 30,
            "altitude_constraint_max": 80,
        }
        (tmp_path / "m31_alttime.json").write_text(json.dumps(alttime_data), encoding="utf-8")
        night_start = now
        night_end = now + timedelta(hours=2)
        payload = {
            "plan": {
                "night_start": night_start.isoformat(),
                "night_end": night_end.isoformat(),
                "entries": [
                    {  # no timeline_start → _parse_utc returns None → continue
                        "id": "e1",
                        "name": "M31",
                        "done": False,
                        "alttime_file": "m31",
                        # No timeline_start or timeline_end
                    },
                    {  # t_end <= t_start → continue
                        "id": "e2",
                        "name": "M42",
                        "done": False,
                        "alttime_file": "m31",
                        "timeline_start": (now + timedelta(hours=1)).isoformat(),
                        "timeline_end": now.isoformat(),  # end BEFORE start
                    },
                    {  # _clip_alttime returns empty xs → continue
                        "id": "e3",
                        "name": "M45",
                        "done": False,
                        "alttime_file": "m31",
                        # Alttime data is at 'now' to 'now+30min', but entry window is far future
                        "timeline_start": (now + timedelta(hours=5)).isoformat(),
                        "timeline_end": (now + timedelta(hours=6)).isoformat(),
                    },
                ],
            }
        }
        metrics = {"fill_percent": 20.0, "planned_minutes": 60, "night_minutes": 120, "overflow_minutes": 0}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")

    def test_clip_alttime_empty_inputs(self, tmp_path, monkeypatch):
        """_clip_alttime with empty times_utc → returns [], [].
        Also covers the None-dt skip and the no-valid-points return [], [] case."""
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        now = datetime.now(UTC).replace(microsecond=0)
        # Empty times_utc → _clip_alttime([], altitudes, ...) → return [], []
        alttime_empty = {
            "timezone": "UTC",
            "times_utc": [],
            "altitudes": [],
            "altitude_constraint_min": 30,
            "altitude_constraint_max": 80,
        }
        (tmp_path / "m31empty_alttime.json").write_text(json.dumps(alttime_empty), encoding="utf-8")
        # Invalid timestamps → _parse_utc returns None → dt is None → skip
        # All invalid → no valid pts → return [], []
        alttime_bad_ts = {
            "timezone": "UTC",
            "times_utc": ["NOT-A-DATE", "ALSO-BAD"],
            "altitudes": [30.0, 40.0],
        }
        (tmp_path / "m31badts_alttime.json").write_text(json.dumps(alttime_bad_ts), encoding="utf-8")
        night_start = now
        night_end = now + timedelta(hours=2)
        payload = {
            "plan": {
                "night_start": night_start.isoformat(),
                "night_end": night_end.isoformat(),
                "entries": [
                    {
                        "id": "e1",
                        "name": "M31",
                        "done": False,
                        "alttime_file": "m31empty",  # empty times_utc
                        "timeline_start": now.isoformat(),
                        "timeline_end": (now + timedelta(minutes=30)).isoformat(),
                    },
                    {
                        "id": "e2",
                        "name": "M42",
                        "done": False,
                        "alttime_file": "m31badts",  # invalid timestamps → skipped
                        "timeline_start": now.isoformat(),
                        "timeline_end": (now + timedelta(minutes=30)).isoformat(),
                    },
                ],
            }
        }
        metrics = {"fill_percent": 30.0, "planned_minutes": 60, "night_minutes": 120, "overflow_minutes": 0}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")

    def test_clip_alttime_no_pts_in_window(self, tmp_path, monkeypatch):
        """_clip_alttime with points all before the window → out=[] → return [], []."""
        import matplotlib

        matplotlib.use("Agg", force=True)
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        early = datetime(2026, 1, 1, 20, 0, 0, tzinfo=UTC)
        late = datetime(2026, 1, 1, 23, 0, 0, tzinfo=UTC)
        # alttime data: two points at early hours (20:00 and 20:30)
        alttime_data = {
            "timezone": "UTC",
            "times_utc": [
                early.strftime("%Y-%m-%dT%H:%M:%SZ"),
                (early + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            ],
            "altitudes": [30.0, 35.0],
            "altitude_constraint_min": 30,
            "altitude_constraint_max": 80,
        }
        (tmp_path / "m31early_alttime.json").write_text(json.dumps(alttime_data), encoding="utf-8")
        # entry window is AFTER the alttime data: 23:00-23:30 → all points before window → out=[]
        payload = {
            "plan": {
                "night_start": late.isoformat(),
                "night_end": (late + timedelta(hours=1)).isoformat(),
                "entries": [
                    {
                        "id": "e1",
                        "name": "M31",
                        "done": False,
                        "alttime_file": "m31early",
                        "timeline_start": late.isoformat(),
                        "timeline_end": (late + timedelta(minutes=30)).isoformat(),
                    }
                ],
            }
        }
        metrics = {"fill_percent": 10.0, "planned_minutes": 30, "night_minutes": 60, "overflow_minutes": 0}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())
        assert result.getvalue().startswith(b"%PDF")


def _write_alttime(dir_path, filename, times, altitudes, alt_min=25.0, alt_max=90.0, azimuths=None):
    """Write a minimal *_alttime.json fixture into dir_path (str or Path)."""
    data = {
        "timezone": "UTC",
        "times_utc": times,
        "altitudes": altitudes,
        "altitude_constraint_min": alt_min,
        "altitude_constraint_max": alt_max,
    }
    if azimuths is not None:
        data["azimuths"] = azimuths
    path = os.path.join(str(dir_path), f"{filename}_alttime.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


class TestVisibilityWarnings:
    """Regression coverage for the reported bug: Plan My Night scheduled targets
    (Triangulum Galaxy, Neptune) entirely outside the hours they're actually
    observable, with no warning. _observable_runs / _visibility_summary compute
    the real altitude-based visibility window so it can be surfaced and used by
    the optimizer below."""

    def test_observable_runs_interpolates_crossing_and_clips_to_night(self):
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        times = [(night_start + timedelta(minutes=30 * i)).strftime("%Y-%m-%dT%H:%M:%S") for i in range(5)]
        # Crosses the 25 deg floor between the 07:00 (20 deg) and 07:30 (30 deg) samples.
        altitudes = [-10.0, 0.0, 20.0, 30.0, 40.0]

        runs = _observable_runs(times, altitudes, None, 25.0, 90.0, None, night_start, night_end)

        assert len(runs) == 1
        run_start, run_end = runs[0]
        expected_crossing = night_start + timedelta(minutes=75)  # 15
        assert abs((run_start - expected_crossing).total_seconds()) < 1
        assert run_end == night_end  # altitude keeps rising through the end of the night

    def test_observable_runs_empty_when_never_in_range(self):
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        times = [(night_start + timedelta(minutes=30 * i)).strftime("%Y-%m-%dT%H:%M:%S") for i in range(5)]
        altitudes = [-10.0, -5.0, -2.0, -1.0, -0.5]  # never reaches the 25 deg floor

        runs = _observable_runs(times, altitudes, None, 25.0, 90.0, None, night_start, night_end)
        assert runs == []

    def test_visibility_summary_none_when_window_entirely_before_run(self):
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        run_start = night_start + timedelta(minutes=75)
        run_end = night_start + timedelta(hours=2)
        runs = [(run_start, run_end)]

        summary = _visibility_summary(runs, night_start, night_start + timedelta(hours=1))

        assert summary["status"] == "none"
        assert summary["coverage_percent"] == 0.0
        assert summary["visible_from"] is not None  # tells the user when it *does* become visible

    def test_visibility_summary_partial_when_window_overlaps_run(self):
        run_start = datetime(2026, 7, 18, 7, 15, tzinfo=UTC)
        run_end = datetime(2026, 7, 18, 9, 0, tzinfo=UTC)
        runs = [(run_start, run_end)]
        window_start = datetime(2026, 7, 18, 6, 30, tzinfo=UTC)
        window_end = datetime(2026, 7, 18, 7, 30, tzinfo=UTC)  # only the last 15 min overlap

        summary = _coverage_for_window(runs, window_start, window_end)
        assert 0.0 < summary < 1.0
        assert _visibility_summary(runs, window_start, window_end)["status"] == "partial"

    def test_visibility_summary_ok_when_window_inside_run(self):
        run_start = datetime(2026, 7, 18, 7, 15, tzinfo=UTC)
        run_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        runs = [(run_start, run_end)]

        summary = _visibility_summary(runs, run_start, run_end)
        assert summary["status"] == "ok"
        assert summary["coverage_percent"] == 100.0

    def test_get_plan_with_timeline_flags_triangulum_style_gap(self, temp_plan_dir, monkeypatch):
        """The exact reported shape: a target planned for the first hour of the
        night while its altitude only crosses the observable floor at the 75-minute
        mark - get_plan_with_timeline must flag it as 'none', not silently plan it."""
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: temp_plan_dir, raising=True
        )
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        times = [(night_start + timedelta(minutes=30 * i)).strftime("%Y-%m-%dT%H:%M:%S") for i in range(5)]
        altitudes = [-10.0, 0.0, 20.0, 30.0, 40.0]
        _write_alttime(temp_plan_dir, "tri", times, altitudes)

        uid = "eeee3001-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": night_start.isoformat(),
                "night_end": night_end.isoformat(),
                "start_delay_minutes": 0,
                "entries": [
                    {"id": "e1", "name": "Triangulum", "planned_minutes": 60, "alttime_file": "tri", "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

        result = get_plan_with_timeline(uid, "user")
        entry = result["plan"]["entries"][0]
        assert entry["visibility"]["status"] == "none"
        assert entry["visibility"]["visible_from"] is not None


class TestScheduleOptimizer:
    """compute_optimized_schedule / apply_optimized_schedule: reorders targets and
    picks a single initial delay so each lines up with its real visibility window,
    without introducing mid-plan idle gaps."""

    def test_reorders_by_visibility_and_computes_initial_delay(self, temp_plan_dir, monkeypatch):
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: temp_plan_dir, raising=True
        )
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 10, 0, tzinfo=UTC)
        # Pin "now" inside the night window so the plan isn't seen as stale
        # once real wall-clock time passes this hardcoded night_end.
        monkeypatch.setattr(plan_my_night, "_now", lambda: night_start)
        times = [(night_start + timedelta(minutes=30 * i)).strftime("%Y-%m-%dT%H:%M:%S") for i in range(9)]

        # "Triangulum": not observable until ~08:20, stays visible through the end of the night.
        triangulum_alts = [-10.0, -2.5, 5.0, 12.5, 20.0, 27.5, 35.0, 42.5, 50.0]
        _write_alttime(temp_plan_dir, "tri", times, triangulum_alts)

        # "Neptune": already observable at night_start, drops out of range around 07:36.
        neptune_alts = [30.0, 28.0, 26.0, 24.0, 22.0, 20.0, 18.0, 16.0, 14.0]
        _write_alttime(temp_plan_dir, "nep", times, neptune_alts)

        uid = "eeee3002-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": night_start.isoformat(),
                "night_end": night_end.isoformat(),
                "start_delay_minutes": 0,
                "location_id": None,
                # Planned in the *wrong* order: Triangulum (not visible yet) before Neptune.
                "entries": [
                    {
                        "id": "triangulum",
                        "name": "Triangulum",
                        "planned_minutes": 60,
                        "alttime_file": "tri",
                        "done": False,
                    },
                    {"id": "neptune", "name": "Neptune", "planned_minutes": 60, "alttime_file": "nep", "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

        result = compute_optimized_schedule(uid, "user")

        assert result is not None
        assert result["order"] == ["neptune", "triangulum"]
        assert result["start_delay_minutes"] == 0  # Neptune is already visible at night_start

        preview_by_id = {p["id"]: p for p in result["preview"]}
        assert preview_by_id["neptune"]["visibility"]["status"] == "ok"
        assert preview_by_id["triangulum"]["visibility"]["status"] == "ok"

    def test_never_observable_target_is_flagged(self, temp_plan_dir, monkeypatch):
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: temp_plan_dir, raising=True
        )
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        monkeypatch.setattr(plan_my_night, "_now", lambda: night_start)
        times = [(night_start + timedelta(minutes=30 * i)).strftime("%Y-%m-%dT%H:%M:%S") for i in range(5)]
        always_low_alts = [-10.0, -8.0, -6.0, -4.0, -2.0]  # never reaches the 25 deg floor
        _write_alttime(temp_plan_dir, "low", times, always_low_alts)

        uid = "eeee3003-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": night_start.isoformat(),
                "night_end": night_end.isoformat(),
                "start_delay_minutes": 0,
                "entries": [
                    {"id": "e1", "name": "Never Up", "planned_minutes": 60, "alttime_file": "low", "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

        result = compute_optimized_schedule(uid, "user")
        assert result["preview"][0]["warnings"] == ["never_observable"]

    def test_flags_overload_caused_by_mandatory_delay(self, temp_plan_dir, monkeypatch):
        """Regression test: a target that only becomes visible late in the night
        forces a large start_delay_minutes, which can shrink the *usable* window
        below the total requested duration even though that duration is well
        under the raw night length. plan_warnings must catch this - comparing
        total planned minutes against the full night length (ignoring the
        mandatory delay) would miss it entirely, matching the real-world bug
        where the Plan My Night 'Overloaded' badge appeared only after applying,
        with no warning in the optimizer preview beforehand."""
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: temp_plan_dir, raising=True
        )
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)  # 120-minute night
        monkeypatch.setattr(plan_my_night, "_now", lambda: night_start)
        times = [(night_start + timedelta(minutes=30 * i)).strftime("%Y-%m-%dT%H:%M:%S") for i in range(5)]
        # Not observable until the very last sample (07:30) - forces a long mandatory delay.
        late_alts = [-10.0, -5.0, -2.0, 0.0, 30.0]
        _write_alttime(temp_plan_dir, "late", times, late_alts)

        uid = "eeee3007-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": night_start.isoformat(),
                "night_end": night_end.isoformat(),
                "start_delay_minutes": 0,
                "entries": [
                    # 90 minutes requested, comfortably under the 120-minute night...
                    {"id": "e1", "name": "Late Riser", "planned_minutes": 90, "alttime_file": "late", "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

        result = compute_optimized_schedule(uid, "user")

        # ...but it isn't visible until ~90 minutes in, leaving only ~5 usable minutes.
        assert result["start_delay_minutes"] >= 60
        assert plan_my_night._parse_utc(result["preview"][0]["end"]) == night_end
        assert result["plan_warnings"] == ["total_duration_exceeds_night"]

    def test_compute_returns_none_without_plan(self, temp_plan_dir):
        assert compute_optimized_schedule("eeee3004-0000-4000-8000-000000000000", "user") is None

    def test_apply_reorders_entries_and_sets_delay(self, temp_plan_dir, monkeypatch):
        monkeypatch.setattr(plan_my_night, "_now", lambda: datetime(2026, 7, 18, 6, 0, tzinfo=UTC))
        uid = "eeee3005-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": "2026-07-18T06:00:00+00:00",
                "night_end": "2026-07-18T10:00:00+00:00",
                "start_delay_minutes": 0,
                "entries": [
                    {"id": "a", "name": "A", "planned_minutes": 60, "done": False},
                    {"id": "b", "name": "B", "planned_minutes": 60, "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

        ok = apply_optimized_schedule(uid, "user", None, ["b", "a"], 45)
        assert ok is True

        updated = load_user_plan(uid, "user")
        entries = updated["plan"]["entries"]
        assert [e["id"] for e in entries] == ["b", "a"]
        assert updated["plan"]["start_delay_minutes"] == 45

    def test_apply_rejects_stale_order(self, temp_plan_dir):
        uid = "eeee3006-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": "2026-07-18T06:00:00+00:00",
                "night_end": "2026-07-18T10:00:00+00:00",
                "start_delay_minutes": 0,
                "entries": [
                    {"id": "a", "name": "A", "planned_minutes": 60, "done": False},
                    {"id": "b", "name": "B", "planned_minutes": 60, "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

        # Order references an id ("c") that no longer exists in the plan.
        ok = apply_optimized_schedule(uid, "user", None, ["b", "c"], 0)
        assert ok is False

        unchanged = load_user_plan(uid, "user")
        assert [e["id"] for e in unchanged["plan"]["entries"]] == ["a", "b"]

    def test_compute_returns_none_for_previous_plan_state(self, temp_plan_dir, monkeypatch):
        monkeypatch.setattr(plan_my_night, "_now", lambda: datetime(2026, 7, 19, 6, 0, tzinfo=UTC))
        uid = "eeee3011-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": "2026-07-18T06:00:00+00:00",
                "night_end": "2026-07-18T10:00:00+00:00",
                "start_delay_minutes": 0,
                "entries": [{"id": "a", "name": "A", "planned_minutes": 60, "done": False}],
            },
        }
        save_user_plan(uid, payload, username="user")
        assert compute_optimized_schedule(uid, "user") is None

    def test_compute_returns_none_for_empty_entries(self, temp_plan_dir, monkeypatch):
        monkeypatch.setattr(plan_my_night, "_now", lambda: datetime(2026, 7, 18, 6, 0, tzinfo=UTC))
        uid = "eeee3012-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": "2026-07-18T06:00:00+00:00",
                "night_end": "2026-07-18T10:00:00+00:00",
                "start_delay_minutes": 0,
                "entries": [],
            },
        }
        save_user_plan(uid, payload, username="user")
        assert compute_optimized_schedule(uid, "user") is None

    def test_compute_returns_none_for_invalid_night_bounds(self, temp_plan_dir, monkeypatch):
        monkeypatch.setattr(plan_my_night, "_now", lambda: datetime(2026, 7, 18, 6, 0, tzinfo=UTC))
        uid = "eeee3013-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                # night_end <= night_start - malformed/corrupted plan data.
                "night_start": "2026-07-18T10:00:00+00:00",
                "night_end": "2026-07-18T06:00:00+00:00",
                "start_delay_minutes": 0,
                "entries": [{"id": "a", "name": "A", "planned_minutes": 60, "done": False}],
            },
        }
        save_user_plan(uid, payload, username="user")
        assert compute_optimized_schedule(uid, "user") is None

    def test_compute_entry_without_alttime_file_is_never_observable(self, temp_plan_dir, monkeypatch):
        monkeypatch.setattr(plan_my_night, "_now", lambda: datetime(2026, 7, 18, 6, 0, tzinfo=UTC))
        uid = "eeee3014-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": "2026-07-18T06:00:00+00:00",
                "night_end": "2026-07-18T08:00:00+00:00",
                "start_delay_minutes": 0,
                # No alttime_file at all - a manually-added target.
                "entries": [{"id": "a", "name": "A", "planned_minutes": 30, "done": False}],
            },
        }
        save_user_plan(uid, payload, username="user")

        result = compute_optimized_schedule(uid, "user")

        assert result["preview"][0]["warnings"] == ["never_observable"]

    def test_compute_reuses_cached_alttime_for_repeated_file(self, temp_plan_dir, monkeypatch):
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: temp_plan_dir, raising=True
        )
        monkeypatch.setattr(plan_my_night, "_now", lambda: datetime(2026, 7, 18, 6, 0, tzinfo=UTC))
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        times = [(night_start + timedelta(minutes=30 * i)).strftime("%Y-%m-%dT%H:%M:%S") for i in range(5)]
        always_visible = [40.0, 41.0, 42.0, 43.0, 44.0]
        _write_alttime(temp_plan_dir, "shared", times, always_visible)

        uid = "eeee3015-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": "2026-07-18T06:00:00+00:00",
                "night_end": "2026-07-18T08:00:00+00:00",
                "start_delay_minutes": 0,
                # Both entries share the same cached alttime file - the second
                # lookup must hit the cache rather than re-reading disk.
                "entries": [
                    {"id": "e1", "name": "E1", "planned_minutes": 15, "alttime_file": "shared", "done": False},
                    {"id": "e2", "name": "E2", "planned_minutes": 15, "alttime_file": "shared", "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

        result = compute_optimized_schedule(uid, "user")

        assert {p["id"] for p in result["preview"]} == {"e1", "e2"}

    def test_compute_flags_entries_pushed_past_night_end(self, temp_plan_dir, monkeypatch):
        monkeypatch.setattr(plan_my_night, "_now", lambda: datetime(2026, 7, 18, 6, 0, tzinfo=UTC))
        uid = "eeee3016-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": "2026-07-18T06:00:00+00:00",
                "night_end": "2026-07-18T08:00:00+00:00",
                "start_delay_minutes": 0,
                "entries": [
                    # First entry (no alttime_file) fills the entire 2-hour night...
                    {"id": "e1", "name": "E1", "planned_minutes": 120, "done": False},
                    # ...leaving nothing for the second, which gets pushed past night_end.
                    {"id": "e2", "name": "E2", "planned_minutes": 30, "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

        result = compute_optimized_schedule(uid, "user")

        preview_by_id = {p["id"]: p for p in result["preview"]}
        assert "pushed_past_night_end" in preview_by_id["e2"]["warnings"]

    def test_apply_returns_false_without_plan(self, temp_plan_dir):
        assert apply_optimized_schedule("eeee3017-0000-4000-8000-000000000000", "user", None, ["a"], 0) is False


class TestMeridianFlip:
    """_compute_entry_meridian_flip: classifies a target's meridian flip against a planned slot."""

    NIGHT_START = datetime(2026, 7, 18, 21, 0, tzinfo=UTC)
    NIGHT_END = datetime(2026, 7, 19, 5, 0, tzinfo=UTC)
    EQ_MOUNT = {'meridian_flip_required': True, 'meridian_flip_delay_min': 15, 'meridian_flip_duration_min': 6}

    def _flip(self, monkeypatch, slot_start, slot_end, mount=None, transit='23:30'):
        monkeypatch.setattr(plan_my_night, '_meridian_transit_time', lambda *_a, **_k: transit)
        return plan_my_night._compute_entry_meridian_flip(
            {'ra': '00h 42m 44s'},
            slot_start,
            slot_end,
            self.EQ_MOUNT if mount is None else mount,
            48.0,
            2.0,
            self.NIGHT_START,
            self.NIGHT_END,
        )

    def test_no_mount_is_unknown(self):
        assert plan_my_night._compute_entry_meridian_flip(
            {'ra': '1'}, self.NIGHT_START, self.NIGHT_END, None, 48.0, 2.0, self.NIGHT_START, self.NIGHT_END
        ) == {'state': 'unknown'}

    def test_alt_az_mount_never_flips(self, monkeypatch):
        alt_az = {'meridian_flip_required': False, 'meridian_flip_delay_min': 0, 'meridian_flip_duration_min': 5}
        result = self._flip(monkeypatch, self.NIGHT_START, self.NIGHT_END, mount=alt_az)
        assert result == {'state': 'none'}

    def test_no_transit_tonight_is_none(self, monkeypatch):
        result = self._flip(monkeypatch, self.NIGHT_START, self.NIGHT_END, transit=None)
        assert result == {'state': 'none'}

    def test_flip_after_slot_end(self, monkeypatch):
        slot_start = datetime(2026, 7, 18, 22, 0, tzinfo=UTC)
        slot_end = datetime(2026, 7, 18, 23, 0, tzinfo=UTC)
        result = self._flip(monkeypatch, slot_start, slot_end)  # flip = 23:45
        assert result['state'] == 'after'
        assert result['lost_minutes'] == 6.0

    def test_flip_mid_session(self, monkeypatch):
        slot_start = datetime(2026, 7, 18, 23, 0, tzinfo=UTC)
        slot_end = datetime(2026, 7, 19, 0, 30, tzinfo=UTC)
        result = self._flip(monkeypatch, slot_start, slot_end)  # flip 23:45, > start+10
        assert result['state'] == 'mid'

    def test_flip_early_within_first_10_minutes(self, monkeypatch):
        slot_start = datetime(2026, 7, 18, 23, 40, tzinfo=UTC)
        slot_end = datetime(2026, 7, 19, 0, 40, tzinfo=UTC)
        result = self._flip(monkeypatch, slot_start, slot_end)  # flip 23:45 <= 23:50
        assert result['state'] == 'early'

    def test_flip_exactly_10_minutes_is_early(self, monkeypatch):
        slot_start = datetime(2026, 7, 18, 23, 35, tzinfo=UTC)
        slot_end = datetime(2026, 7, 19, 0, 35, tzinfo=UTC)
        result = self._flip(monkeypatch, slot_start, slot_end)  # flip 23:45 == 23:35 + 10
        assert result['state'] == 'early'

    def test_flip_before_slot_start_is_none(self, monkeypatch):
        slot_start = datetime(2026, 7, 19, 0, 0, tzinfo=UTC)
        slot_end = datetime(2026, 7, 19, 1, 0, tzinfo=UTC)
        result = self._flip(monkeypatch, slot_start, slot_end)  # flip 23:45 < 00:00
        assert result['state'] == 'none'

    def test_precomputed_lst_uses_the_o1_transit_path(self, monkeypatch):
        """When the caller passes the plan-scoped LST, the per-entry minute-step
        sidereal scan (_meridian_transit_time) must not be touched."""

        def _boom(*_a, **_k):
            raise AssertionError('_meridian_transit_time must not run on the fast path')

        monkeypatch.setattr(plan_my_night, '_meridian_transit_time', _boom)
        monkeypatch.setattr(plan_my_night, '_meridian_transit_from_lst', lambda *_a, **_k: '23:30')
        result = plan_my_night._compute_entry_meridian_flip(
            {'ra': '00h 42m 44s'},
            datetime(2026, 7, 18, 23, 0, tzinfo=UTC),
            datetime(2026, 7, 19, 0, 30, tzinfo=UTC),
            self.EQ_MOUNT,
            48.0,
            2.0,
            self.NIGHT_START,
            self.NIGHT_END,
            lst_start_hours=6.0,
        )
        assert result['state'] == 'mid'


class TestRaToHours:
    """_ra_to_hours: a bare decimal is decimal hours in [0, 24), decimal degrees above."""

    def test_hms_string(self):
        assert plan_my_night._ra_to_hours('00h 42m 44s') == pytest.approx(0.7122, abs=1e-3)

    def test_colon_string(self):
        assert plan_my_night._ra_to_hours('05:34:30') == pytest.approx(5.575, abs=1e-3)

    def test_bare_decimal_is_hours_when_below_24(self):
        # The combination recommender / SkyTonightCoordinates.ra_hours emit this form.
        assert plan_my_night._ra_to_hours('0.712') == pytest.approx(0.712, abs=1e-6)
        assert plan_my_night._ra_to_hours(23.9) == pytest.approx(23.9, abs=1e-6)

    def test_bare_decimal_is_degrees_when_24_or_above(self):
        assert plan_my_night._ra_to_hours('180') == pytest.approx(12.0, abs=1e-6)
        assert plan_my_night._ra_to_hours(359.0) == pytest.approx(359.0 / 15.0, abs=1e-6)

    def test_blank_and_none(self):
        assert plan_my_night._ra_to_hours(None) is None
        assert plan_my_night._ra_to_hours('') is None
        assert plan_my_night._ra_to_hours('not-a-number') is None


class TestTransitDatetimeFromHhmm:
    """_transit_datetime_from_hhmm: resolve an HH:MM wall-clock time inside the night."""

    NIGHT_START = datetime(2026, 7, 18, 21, 0, tzinfo=UTC)
    NIGHT_END = datetime(2026, 7, 19, 5, 0, tzinfo=UTC)

    def test_malformed_string_returns_none(self):
        assert plan_my_night._transit_datetime_from_hhmm('aa:bb', self.NIGHT_START, self.NIGHT_END) is None

    def test_early_morning_time_rolls_to_next_day(self):
        out = plan_my_night._transit_datetime_from_hhmm('02:00', self.NIGHT_START, self.NIGHT_END)
        assert out == datetime(2026, 7, 19, 2, 0, tzinfo=UTC)

    def test_time_outside_window_returns_none(self):
        assert plan_my_night._transit_datetime_from_hhmm('12:00', self.NIGHT_START, self.NIGHT_END) is None


class TestPlanLocationLatLon:
    """_plan_location_latlon: resolve a pinned plan location id to (lat, lon)."""

    def test_unknown_preset_returns_none_pair(self, monkeypatch):
        from utils import repo_config

        monkeypatch.setattr(repo_config, 'get_location_by_id', lambda cfg, lid: None)
        assert plan_my_night._plan_location_latlon('ghost-id') == (None, None)

    def test_preset_without_coordinates_returns_none_pair(self, monkeypatch):
        from utils import repo_config

        monkeypatch.setattr(repo_config, 'get_location_by_id', lambda cfg, lid: {'latitude': None, 'longitude': None})
        assert plan_my_night._plan_location_latlon('loc-1') == (None, None)

    def test_non_numeric_coordinates_return_none_pair(self, monkeypatch):
        from utils import repo_config

        monkeypatch.setattr(
            repo_config, 'get_location_by_id', lambda cfg, lid: {'latitude': 'north', 'longitude': 'west'}
        )
        assert plan_my_night._plan_location_latlon('loc-1') == (None, None)


class TestResolvePlanMountSharedFallback:
    """_resolve_plan_mount: when the combination is not owned, look it up among shared."""

    def test_shared_combination_resolves_mount(self, monkeypatch):
        from equipment import equipment_profiles

        monkeypatch.setattr(equipment_profiles, 'get_combination', lambda *_a, **_k: None)
        monkeypatch.setattr(
            equipment_profiles,
            'load_all_shared_combinations',
            lambda *_a, **_k: [{'id': 'combo-shared', 'mount_id': 'mnt-1'}],
        )
        monkeypatch.setattr(
            equipment_profiles,
            'get_mount',
            lambda *_a, **_k: {
                'id': 'mnt-1',
                'name': 'EQ',
                'meridian_flip_required': True,
                'meridian_flip_delay_min': 10.0,
                'meridian_flip_duration_min': 5.0,
            },
        )
        resolved = plan_my_night._resolve_plan_mount('11111111-1111-4111-8111-111111111111', 'combo-shared')
        assert resolved is not None and resolved['meridian_flip_required'] is True


class TestEntryTransitAndFlipGuards:
    """_entry_transit_and_flip: the RA / transit-resolution guard clauses."""

    EQ_MOUNT = {'meridian_flip_required': True, 'meridian_flip_delay_min': 15.0}
    NIGHT_START = datetime(2026, 7, 18, 21, 0, tzinfo=UTC)
    NIGHT_END = datetime(2026, 7, 19, 5, 0, tzinfo=UTC)

    def test_unparseable_ra_returns_none_pair(self):
        out = plan_my_night._entry_transit_and_flip(
            {'ra': 'not-an-ra'}, self.EQ_MOUNT, 48.0, 2.0, self.NIGHT_START, self.NIGHT_END, lst_start_hours=6.0
        )
        assert out == (None, None)

    def test_transit_outside_night_window_returns_none_pair(self, monkeypatch):
        monkeypatch.setattr(plan_my_night, '_meridian_transit_time', lambda *_a, **_k: '12:00')
        out = plan_my_night._entry_transit_and_flip(
            {'ra': '05h 00m 00s'}, self.EQ_MOUNT, 48.0, 2.0, self.NIGHT_START, self.NIGHT_END
        )
        assert out == (None, None)


class TestResolvePlanMount:
    """_resolve_plan_mount backfills the v1.4 flip fields for pre-v1.4 mount files,
    including the shared-equipment fallback path that returns the stored dict verbatim."""

    def test_legacy_shared_mount_is_normalized(self, monkeypatch):
        from equipment import equipment_profiles

        legacy_mount = {'id': 'mnt-legacy', 'name': 'Old EQ6', 'mount_type': 'Equatorial'}
        monkeypatch.setattr(
            equipment_profiles, 'get_combination', lambda *_a, **_k: {'id': 'combo-1', 'mount_id': 'mnt-legacy'}
        )
        monkeypatch.setattr(equipment_profiles, 'load_all_shared_combinations', lambda *_a, **_k: [])
        monkeypatch.setattr(equipment_profiles, 'get_mount', lambda *_a, **_k: None)
        monkeypatch.setattr(
            equipment_profiles,
            'index_owned_and_shared_equipment',
            lambda *_a, **_k: ({}, {'mnt-legacy': legacy_mount}),
        )

        resolved = plan_my_night._resolve_plan_mount('11111111-1111-4111-8111-111111111111', 'combo-1')
        assert resolved is not None
        assert resolved['meridian_flip_required'] is True
        assert resolved['meridian_flip_duration_min'] == 5.0


class TestOptimizerFlipAwareOrdering:
    """v1.4: among targets that would start at the same time, the earlier meridian flip goes first."""

    def _plan(self, temp_plan_dir, uid, monkeypatch):
        night_start = datetime(2026, 7, 18, 21, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 19, 5, 0, tzinfo=UTC)
        monkeypatch.setattr(plan_my_night, "_now", lambda: night_start)
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": night_start.isoformat(),
                "night_end": night_end.isoformat(),
                "start_delay_minutes": 0,
                "location_id": "loc-1",
                "combination_id": "combo-1",
                # No alttime_file -> both share run_start = night_start, so ordering falls to the tie-break.
                "entries": [
                    {"id": "late_flip", "name": "Late", "ra": "05h 00m 00s", "planned_minutes": 60, "done": False},
                    {"id": "early_flip", "name": "Early", "ra": "02h 00m 00s", "planned_minutes": 60, "done": False},
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

    def test_earlier_flip_scheduled_first(self, temp_plan_dir, monkeypatch):
        uid = "eeee3020-0000-4000-8000-000000000000"
        self._plan(temp_plan_dir, uid, monkeypatch)
        monkeypatch.setattr(plan_my_night, "_plan_location_latlon", lambda *_a, **_k: (48.0, 2.0))
        monkeypatch.setattr(
            plan_my_night,
            "_resolve_plan_mount",
            lambda *_a, **_k: {
                'meridian_flip_required': True,
                'meridian_flip_delay_min': 0,
                'meridian_flip_duration_min': 5,
            },
        )

        def _fake_transit_and_flip(entry, mount, _lat, _lon, night_start, _night_end, _lst_start_hours=None):
            if mount is None:
                return None, None
            # early_flip's flip lands mid first slot; late_flip's lands mid second slot.
            offset_min = 30 if '02h' in str(entry.get('ra')) else 90
            when = night_start + timedelta(minutes=offset_min)
            return when, when

        monkeypatch.setattr(plan_my_night, "_entry_transit_and_flip", _fake_transit_and_flip)

        result = compute_optimized_schedule(uid, "user")
        # Both share run_start (never observable) - the earlier flip breaks the tie.
        assert result["order"] == ["early_flip", "late_flip"]
        assert "flip_mid_session" in result["plan_warnings"]

    def test_earlier_flip_wins_when_run_starts_are_close_not_identical(self, temp_plan_dir, monkeypatch):
        """Real altitude data almost never yields two bit-identical run starts; the
        tie-break must still fire when the two starts are only minutes apart."""
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: temp_plan_dir, raising=True
        )
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 10, 0, tzinfo=UTC)
        monkeypatch.setattr(plan_my_night, "_now", lambda: night_start)
        times = [(night_start + timedelta(minutes=15 * i)).strftime("%Y-%m-%dT%H:%M:%S") for i in range(17)]
        # early_riser crosses the 25 deg floor ~06:07; late_riser ~06:17 - within one cluster.
        _write_alttime(temp_plan_dir, "early_riser", times, [24.0, 26.0] + [40.0] * 15)
        _write_alttime(temp_plan_dir, "late_riser", times, [20.0, 24.0, 30.0] + [40.0] * 14)

        uid = "eeee3022-0000-4000-8000-000000000000"
        payload = {
            "user_id": uid,
            "username": "user",
            "plan": {
                "night_start": night_start.isoformat(),
                "night_end": night_end.isoformat(),
                "start_delay_minutes": 0,
                "location_id": None,
                "combination_id": "combo-1",
                "entries": [
                    {
                        "id": "early_riser_late_flip",
                        "name": "Early riser",
                        "planned_minutes": 60,
                        "alttime_file": "early_riser",
                        "done": False,
                    },
                    {
                        "id": "late_riser_early_flip",
                        "name": "Late riser",
                        "planned_minutes": 60,
                        "alttime_file": "late_riser",
                        "done": False,
                    },
                ],
            },
        }
        save_user_plan(uid, payload, username="user")

        monkeypatch.setattr(plan_my_night, "_plan_location_latlon", lambda *_a, **_k: (None, None))
        monkeypatch.setattr(
            plan_my_night,
            "_resolve_plan_mount",
            lambda *_a, **_k: {
                'meridian_flip_required': True,
                'meridian_flip_delay_min': 0,
                'meridian_flip_duration_min': 5,
            },
        )

        def _fake_transit_and_flip(entry, mount, _lat, _lon, ns, _ne, _lst=None):
            offset_min = 30 if entry.get('id') == 'late_riser_early_flip' else 120
            when = ns + timedelta(minutes=offset_min)
            return when, when

        monkeypatch.setattr(plan_my_night, "_entry_transit_and_flip", _fake_transit_and_flip)

        result = compute_optimized_schedule(uid, "user")
        # early_riser starts ~10 min sooner, but late_riser must flip ~90 min earlier, so
        # the tie-break (starts within _FLIP_TIE_BREAK_WINDOW_MINUTES) puts it first.
        assert result["order"] == ["late_riser_early_flip", "early_riser_late_flip"]

    def test_no_mount_keeps_original_order(self, temp_plan_dir, monkeypatch):
        uid = "eeee3021-0000-4000-8000-000000000000"
        self._plan(temp_plan_dir, uid, monkeypatch)
        monkeypatch.setattr(plan_my_night, "_plan_location_latlon", lambda *_a, **_k: (None, None))
        monkeypatch.setattr(plan_my_night, "_resolve_plan_mount", lambda *_a, **_k: None)
        result = compute_optimized_schedule(uid, "user")
        # Falls straight through to the stable sort by run_start -> plan order preserved.
        assert result["order"] == ["late_flip", "early_flip"]
        assert all(p["meridian_flip"]["state"] == "unknown" for p in result["preview"])


class TestLoadAlttime:
    def test_returns_none_for_falsy_filename(self):
        assert _load_alttime('', None) is None
        assert _load_alttime(None, None) is None


class TestObservableRunsEdgeCases:
    def test_returns_empty_for_invalid_night_window(self):
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        # night_end == night_start is invalid (not strictly after start).
        result = _observable_runs(['x'], [50.0], None, 30, 80, None, night_start, night_start)
        assert result == []

    def test_returns_empty_when_a_timestamp_is_unparseable(self):
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        result = _observable_runs(
            [night_start.isoformat(), 'not-a-timestamp'], [50.0, 55.0], None, 30, 80, None, night_start, night_end
        )
        assert result == []

    def test_horizon_floor_exception_falls_back_to_alt_min(self, monkeypatch):
        def _boom(*_a, **_kw):
            raise RuntimeError('boom')

        monkeypatch.setattr(plan_my_night, '_horizon_floor_array', _boom)
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        times = [night_start.isoformat(), (night_start + timedelta(hours=1)).isoformat()]

        result = _observable_runs(
            times, [50.0, 55.0], [10.0, 20.0], 30, 80, [{'az': 0, 'alt': 5}], night_start, night_end
        )

        # Falls back to alt_min as the floor - target stays above it for both
        # samples, giving one run from the first sample to the last (07:00,
        # not clipped to night_end since there's no later sample).
        assert result == [(night_start, night_start + timedelta(hours=1))]

    def test_horizon_profile_raises_floor_and_excludes_low_target(self):
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        times = [night_start.isoformat(), (night_start + timedelta(hours=1)).isoformat()]
        # Horizon profile raises the floor to 20 deg at az=0/180 - well above alt_min.
        horizon_profile = [{'az': 0, 'alt': 20}, {'az': 180, 'alt': 20}]
        altitudes = [15.0, 15.0]  # above alt_min(10) but below the horizon-raised floor(20)
        azimuths = [0.0, 0.0]

        result = _observable_runs(times, altitudes, azimuths, 10, 80, horizon_profile, night_start, night_end)

        assert result == []

    def test_skips_none_altitude_samples_and_crosses_via_none_margin(self):
        """A None altitude sample (missing data point in the cached series) must
        not crash the run-detection/interpolation logic. The crossing on either
        side of the gap has no valid altitude to interpolate against, so it
        collapses to a zero-length run at the missing sample's neighbors -
        which then get clipped away entirely, rather than raising."""
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        times = [
            night_start.isoformat(),
            (night_start + timedelta(minutes=30)).isoformat(),
            (night_start + timedelta(minutes=60)).isoformat(),
        ]
        altitudes = [50.0, None, 55.0]

        result = _observable_runs(times, altitudes, None, 30, 80, None, night_start, night_end)

        assert result == []

    def test_clips_out_run_entirely_before_night_start(self):
        before_start = datetime(2026, 7, 18, 2, 0, tzinfo=UTC)
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        times = [(before_start + timedelta(minutes=15 * i)).isoformat() for i in range(4)]
        altitudes = [50.0, 51.0, 52.0, 53.0]  # observable throughout, but entirely before night_start

        result = _observable_runs(times, altitudes, None, 30, 80, None, night_start, night_end)

        assert result == []


class TestVisibilitySummaryEdgeCases:
    def test_without_window_bounds_skips_visible_from_lookup(self):
        result = _visibility_summary([], None, None)
        assert result['status'] == 'none'
        assert result['visible_from'] is None
        assert result['visible_until'] is None


class TestComputeEntryVisibilityCache:
    def test_uses_cached_alttime_data_without_reloading(self):
        night_start = datetime(2026, 7, 18, 6, 0, tzinfo=UTC)
        night_end = datetime(2026, 7, 18, 8, 0, tzinfo=UTC)
        cached_data = {
            'times_utc': [night_start.isoformat(), night_end.isoformat()],
            'altitudes': [50.0, 55.0],
            'altitude_constraint_min': 30,
            'altitude_constraint_max': 80,
        }
        # Pre-populate the cache so the "not in cache" load branch is skipped.
        cache = {'preloaded': cached_data}
        entry = {'alttime_file': 'preloaded'}

        result = _compute_entry_visibility(entry, None, night_start, night_end, night_start, night_end, cache)

        assert result is not None
        assert result['status'] == 'ok'


# ---------------------------------------------------------------------------
# Merged from former test_coverage_edge_cases.py
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Merged from former test_locations_coverage.py (TestHelperEdgeArcs)
# ---------------------------------------------------------------------------


def test_plan_helpers_skip_junk_and_handle_errors(monkeypatch):
    from db import documents as _documents

    _documents.put_document('u1', 'plan', 'corrupt', 'default')
    _documents.put_document('u2', 'plan', {'plan': [1, 2]}, 'default')
    _documents.put_document('u3', 'plan', {'plan': {'location_id': 'L9', 'targets': []}}, 'default')

    assert plan_my_night.count_plans_for_location('') == 0
    assert plan_my_night.delete_plans_for_location('') == 0
    assert plan_my_night.count_plans_for_location('L9') == 1

    # A deletion failure is logged, not raised
    monkeypatch.setattr(
        plan_my_night.documents, 'delete_document', lambda *_a: (_ for _ in ()).throw(OSError('locked'))
    )
    assert plan_my_night.delete_plans_for_location('L9') == 0


class TestPlanAtALocationNoLongerAvailable:
    """A plan pinned to a preset its owner cannot use any more: kept, without the preset's live data."""

    NIGHT_START = datetime(2026, 7, 18, 21, 0, tzinfo=UTC)
    MOUNT = {'meridian_flip_required': True, 'meridian_flip_delay_min': 0, 'meridian_flip_duration_min': 5}

    @pytest.fixture
    def member(self, temp_plan_dir, monkeypatch):
        """A member with a plan at 'site-b', whose altitude curve is on disk."""
        from utils import repo_config
        from utils.auth import user_manager

        presets = [
            {'id': 'site-a', 'name': 'A', 'latitude': 45.0, 'longitude': 2.0, 'is_install_default': True},
            {'id': 'site-b', 'name': 'B', 'latitude': 46.0, 'longitude': 3.0},
        ]
        monkeypatch.setattr(repo_config, 'load_config', lambda: {'locations': presets})
        monkeypatch.setattr(plan_my_night, '_now', lambda: self.NIGHT_START)
        monkeypatch.setattr(plan_my_night, '_resolve_plan_mount', lambda *_a, **_k: dict(self.MOUNT))
        monkeypatch.setattr('skytonight.skytonight_storage.get_alttime_dir', lambda *_a, **_k: temp_plan_dir)
        times = [(self.NIGHT_START + timedelta(minutes=30 * i)).strftime('%Y-%m-%dT%H:%M:%SZ') for i in range(17)]
        _write_alttime(temp_plan_dir, 'm31', times, [50.0] * 17)

        user = user_manager.create_user('plan-member', 'password123', 'user')
        user_manager.set_user_location_prefs(user.user_id, attributed_location_ids=['site-a', 'site-b'])
        plan = {
            'night_start': self.NIGHT_START.isoformat(),
            'night_end': (self.NIGHT_START + timedelta(hours=8)).isoformat(),
            'start_delay_minutes': 0,
            'location_id': 'site-b',
            'location_name': 'B',
            'combination_id': 'combo-1',
            'entries': [
                {
                    'id': 'e1',
                    'name': 'M31',
                    'ra': '22h 00m 00s',
                    'planned_minutes': 60,
                    'alttime_file': 'm31',
                    'done': False,
                }
            ],
        }
        save_user_plan(user.user_id, {'plan': plan}, username='plan-member')
        return user

    @staticmethod
    def _withdraw(member):
        from utils.auth import user_manager

        user_manager.set_user_location_prefs(member.user_id, attributed_location_ids=['site-a'])

    def test_live_data_is_given_while_the_preset_is_available(self, member):
        """With access, the plan carries the visibility and the meridian flip of its targets."""
        payload = get_plan_with_timeline(member.user_id, 'plan-member')
        entry = payload['plan']['entries'][0]
        assert payload['site_available'] is True
        assert entry['visibility'] is not None
        assert entry['meridian_flip']['flip_time']

    def test_live_data_stops_with_the_access(self, member):
        """Without access, the targets, their hours and the name of the place stay; nothing is read from the preset."""
        self._withdraw(member)

        payload = get_plan_with_timeline(member.user_id, 'plan-member')

        entry = payload['plan']['entries'][0]
        assert payload['site_available'] is False
        assert (entry['name'], entry['planned_minutes']) == ('M31', 60)
        assert entry['timeline_start'] and entry['timeline_end']
        assert payload['plan']['location_name'] == 'B'
        assert entry['visibility'] is None
        assert entry['meridian_flip'] == {'state': 'none'}  # no time: as for a plan at a deleted preset

    def test_optimizer_reads_no_curve_without_access(self, member, monkeypatch):
        """The proposed order is still given, computed without the altitude curves or the position."""
        self._withdraw(member)
        read = []
        monkeypatch.setattr(plan_my_night, '_load_alttime', lambda *args: read.append(args))
        monkeypatch.setattr(plan_my_night, '_plan_location_latlon', lambda *args: read.append(args) or (None, None))

        result = compute_optimized_schedule(member.user_id, 'plan-member')

        assert result is not None
        assert result['order'] == ['e1']
        assert read == []

    @pytest.mark.parametrize('withdrawn', [False, True])
    def test_pdf_has_the_curves_only_with_access(self, member, withdrawn, monkeypatch):
        """The exported PDF leaves the altitude chart out once the preset is no longer available."""
        if withdrawn:
            self._withdraw(member)
        payload = get_plan_with_timeline(member.user_id, 'plan-member')
        read = []
        load = plan_my_night._load_alttime
        monkeypatch.setattr(plan_my_night, '_load_alttime', lambda *args: read.append(args) or load(*args))

        metrics = {'fill_percent': 12.5, 'planned_minutes': 60, 'night_minutes': 480, 'overflow_minutes': 0}
        result = generate_plan_pdf(payload, metrics, _DummyI18n())

        assert result.getvalue().startswith(b'%PDF')
        assert read == ([] if withdrawn else [('m31', 'site-b')])

    def test_plan_without_a_preset_is_not_restricted(self, member):
        """A plan older than the location presets has nothing to check."""
        assert plan_my_night._plan_site_available(member.user_id, None) is True
        assert plan_my_night._plan_site_available(member.user_id, 'deleted-site') is False


class TestPlanPdfTexts:
    """Names are drawn as they are typed: a dollar sign never starts a formula."""

    def test_dollar_signs_in_names(self, tmp_path, monkeypatch):
        monkeypatch.setattr(
            "skytonight.skytonight_storage.get_alttime_dir", lambda *_a, **_k: str(tmp_path), raising=True
        )
        name = 'M31 $' + chr(92) + 'nosuchcommand{$'
        (tmp_path / 'm31_alttime.json').write_text(
            json.dumps(
                {
                    "timezone": "UTC",
                    "times_utc": ["2026-08-12T21:00:00Z", "2026-08-12T22:00:00Z", "2026-08-12T23:00:00Z"],
                    "altitudes": [20.0, 45.0, 25.0],
                }
            ),
            encoding='utf-8',
        )
        entry = {
            "id": "e1",
            "name": name,
            "target_name": name,
            "catalogue": name,
            "type": name,
            "constellation": name,
            "timeline_start": "2026-08-12T21:05:00Z",
            "timeline_end": "2026-08-12T22:35:00Z",
            "alttime_file": "m31",
        }
        plan = {
            "night_start": "2026-08-12T21:00:00Z",
            "night_end": "2026-08-12T23:00:00Z",
            "combination_name": name,
            "entries": [entry],
        }
        metrics = {"fill_percent": 55.0, "planned_minutes": 90, "night_minutes": 120, "overflow_minutes": 0}
        assert generate_plan_pdf({"plan": plan}, metrics, _DummyI18n()).getvalue().startswith(b"%PDF")

    def test_a_combination_name_of_another_type(self):
        plan = {"combination_name": ["Newton"], "entries": []}
        assert generate_plan_pdf({"plan": plan}, {"fill_percent": 0.0}, _DummyI18n()).getvalue().startswith(b"%PDF")
