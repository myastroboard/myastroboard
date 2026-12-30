"""Tests for what starting the application loads."""

import os
import subprocess
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / 'backend'


def test_starting_the_application_does_not_load_matplotlib(tmp_path):
    """matplotlib costs about 30 MB per process: only a request that draws a PDF loads it."""
    code = (
        'import sys, types\n'
        # Tells the application that it runs in a test: no background scheduler
        "sys.modules['pytest'] = types.ModuleType('pytest')\n"
        'import app\n'
        "print('loaded:', sorted(name for name in sys.modules if name.split('.')[0] == 'matplotlib'))\n"
    )
    result = subprocess.run(
        [sys.executable, '-c', code],
        cwd=BACKEND_DIR,
        env={**os.environ, 'DATA_DIR': str(tmp_path)},
        capture_output=True,
        text=True,
        encoding='utf-8',
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().endswith('loaded: []')
