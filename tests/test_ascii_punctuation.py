"""ASCII punctuation in source files: no dash or curly quote that looks like its ASCII counterpart.

The organization standards (section 3) forbid the en dash, the em dash and curly quotes in every
source and translation file: they look like `-` and `'` but break searches, diffs and tests. The
docs are checked by tests/test_docs.py; this test covers the code, templates, translations and
tests, including the backslash-u escape a JS or Python string turns into the same character.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SCANNED_DIRS = ('backend', 'scripts', 'static', 'templates', 'tests')
SKIPPED_DIRS = ('static/vendor',)
TEXT_SUFFIXES = {'.py', '.js', '.mjs', '.css', '.html', '.json', '.webmanifest', '.md', '.txt', '.ini', '.toml'}

# Built with chr() so this file does not trip its own check.
FORBIDDEN = {
    chr(0x2013): 'en dash (use -)',
    chr(0x2014): 'em dash (use -)',
    chr(0x2018): "curly apostrophe (use ')",
    chr(0x2019): "curly apostrophe (use ')",
    chr(0x201C): 'curly quote (use ")',
    chr(0x201D): 'curly quote (use ")',
}
# The \\u escape of each, which a JS or Python string literal turns into the same character.
_ESCAPE_RE = re.compile(r'\\u(201[3489CDcd])')


def _source_files() -> list[Path]:
    """Text files under the scanned directories, vendored third-party code left out."""
    files = []
    for top in SCANNED_DIRS:
        for path in (ROOT / top).rglob('*'):
            rel = path.relative_to(ROOT).as_posix()
            if path.is_file() and path.suffix in TEXT_SUFFIXES and not rel.startswith(SKIPPED_DIRS):
                if '__pycache__' not in path.parts:
                    files.append(path)
    return sorted(files)


def _problems(path: Path) -> list[str]:
    """Every forbidden character or escape in one file, as 'line N: <name>'."""
    try:
        text = path.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        return []
    problems = []
    for number, line in enumerate(text.splitlines(), start=1):
        for char, name in FORBIDDEN.items():
            if char in line:
                problems.append(f'line {number}: {name}')
        for match in _ESCAPE_RE.finditer(line):
            problems.append(f'line {number}: escaped U+{match.group(1).upper()} (use ASCII)')
    return problems


def test_source_files_use_ascii_punctuation():
    """No source, template, translation or test file carries a dash or curly quote lookalike."""
    failures = {}
    for path in _source_files():
        problems = _problems(path)
        if problems:
            failures[path.relative_to(ROOT).as_posix()] = problems
    assert not failures, '\n'.join(f'{name}: {", ".join(found)}' for name, found in failures.items())


def test_check_catches_literal_and_escaped_dashes(tmp_path):
    """The check flags a literal em dash and its backslash-u escape, and passes plain ASCII."""
    bad = tmp_path / 'bad.js'
    escaped = chr(92) + 'u2014'
    bad.write_text(f"const a = 'x {chr(0x2014)} y';\nconst b = '{escaped}';\n", encoding='utf-8')
    good = tmp_path / 'good.js'
    good.write_text("const a = 'x - y';\n", encoding='utf-8')

    assert _problems(bad) == ['line 1: em dash (use -)', 'line 2: escaped U+2014 (use ASCII)']
    assert _problems(good) == []
