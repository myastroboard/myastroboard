"""
MyAstroDisplay test fixture: made-up events and plan for building the screen's animations.

Development servers only. ``apply_fixture()`` does nothing unless Flask runs in debug mode
(``FLASK_DEBUG=1``, the dev container; the production image runs gunicorn, never debug) **and**
``$DATA_DIR/myastrodisplay_fixture.json`` exists. Its content then replaces the ``events`` and/or
``plan`` blocks of every summary the server sends, for every screen.

Times are minutes relative to the file's modification time, so saving the file again (or
``touch``-ing it) replays the scenario from "now". The format is in docs/MYASTRODISPLAY_API.md
("Testing the firmware").
"""

import json
import os
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from connectors.myastrodisplay_summary import event_bodies
from utils.constants import DATA_DIR
from utils.logging_config import get_logger

logger = get_logger(__name__)

FIXTURE_FILE = 'myastrodisplay_fixture.json'


def fixture_path() -> str:
    return os.path.join(DATA_DIR, FIXTURE_FILE)


def _load() -> tuple[dict[str, Any], datetime] | None:
    """The fixture and its anchor (the file's modification time), or None without a usable file."""
    path = fixture_path()
    try:
        anchor = datetime.fromtimestamp(os.path.getmtime(path), UTC)
        with open(path, encoding='utf-8') as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning(f"MyAstroDisplay fixture {path} unreadable: {exc}")
        return None
    return (data, anchor) if isinstance(data, dict) else None


def _minutes(value: Any, default: float = 0.0) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


def _events(items: Any, anchor: datetime, tz: ZoneInfo) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        when = (anchor + timedelta(minutes=_minutes(item.get('in_min')))).astimezone(tz).replace(microsecond=0)
        events.append(
            {
                't': when.strftime('%H:%M'),
                'at': when.isoformat(timespec='seconds'),
                'kind': str(item.get('kind') or 'custom_event'),
                'title': str(item.get('title') or '')[:80],
                'bodies': event_bodies(item['bodies'] if isinstance(item.get('bodies'), list) else []),
                'importance': item.get('importance'),
                'alert_min': item.get('alert_min'),
            }
        )
    events.sort(key=lambda event: event['at'])
    return events


def _plan(spec: Any, anchor: datetime, now: datetime, tz: ZoneInfo) -> dict[str, Any] | None:
    """A plan whose progress moves with the clock: one target every ``target_min`` minutes.

    Upcoming before ``start_in_min``, in progress while its targets run, gone (None) once done.
    """
    if not isinstance(spec, dict):
        return None
    targets = [str(t) for t in spec.get('targets') or [] if isinstance(t, str)] or ['M 42']
    step = max(_minutes(spec.get('target_min'), 15.0), 1.0)
    start = anchor + timedelta(minutes=_minutes(spec.get('start_in_min')))
    end = start + timedelta(minutes=step * len(targets))
    elapsed = (now - start).total_seconds() / 60
    if elapsed >= step * len(targets):
        return None
    running = elapsed >= 0
    done = min(max(int(elapsed // step), 0), len(targets)) if elapsed >= 0 else 0
    current = done if running else None

    def hhmm(moment: datetime) -> str:
        return moment.astimezone(tz).strftime('%H:%M')

    return {
        'state': 'in_progress' if running else 'upcoming',
        'name': spec.get('name', 'Test rig'),
        'location_name': spec.get('location_name', 'Test site'),
        'target': targets[current] if current is not None else None,
        'target_ends': hhmm(start + timedelta(minutes=step * (current + 1))) if current is not None else None,
        'next': (targets[done + 1] if done + 1 < len(targets) else None) if running else targets[0],
        'starts': hhmm(start),
        'ends': hhmm(end),
        'progress_pct': int(max(elapsed, 0.0) / (step * len(targets)) * 100),
        'targets_total': len(targets),
        'targets_done': done,
        'others': int(_minutes(spec.get('others'))),
    }


def apply_fixture(summary: dict[str, Any], debug: bool, now: datetime | None = None) -> dict[str, Any]:
    """The summary with the fixture's events / plan swapped in; unchanged outside debug mode."""
    if not debug:
        return summary
    loaded = _load()
    if loaded is None:
        return summary
    data, anchor = loaded
    now = now or datetime.now(UTC)
    try:
        tz = ZoneInfo(str((summary.get('location') or {}).get('tz') or 'UTC'))
    except ZoneInfoNotFoundError, ValueError:
        tz = ZoneInfo('UTC')
    result = dict(summary)
    if 'events' in data:
        result['events'] = _events(data['events'], anchor, tz)
    if 'plan' in data:
        result['plan'] = _plan(data['plan'], anchor, now, tz)
    return result
