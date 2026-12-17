"""Tests for scripts/cpu_compat_smoke.py: the hot paths it runs inside the image complete.

The application import is replaced by a stub module here (the test process already has
the app loaded under its own name); the compiled libraries themselves run for real.
"""

import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

_SPEC = importlib.util.spec_from_file_location('cpu_compat_smoke', ROOT / 'scripts' / 'cpu_compat_smoke.py')
assert _SPEC is not None and _SPEC.loader is not None
smoke = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(smoke)


def test_main_runs_every_hot_path_and_reports_ok(monkeypatch, tmp_path, capsys):
    """The app is imported, then numpy, pandas, astropy, matplotlib, Pillow and sgp4 all run."""
    stub = types.ModuleType('cpu_compat_stub_app')
    monkeypatch.setitem(sys.modules, 'cpu_compat_stub_app', stub)
    monkeypatch.setattr(smoke, 'APP_MODULE', 'cpu_compat_stub_app')
    monkeypatch.setattr(smoke, 'APP_DIR', str(tmp_path))
    monkeypatch.setattr(sys, 'path', list(sys.path))

    assert smoke.main() == 0
    assert sys.path[0] == str(tmp_path)
    assert capsys.readouterr().out.strip() == 'cpu-compat smoke test: OK'
