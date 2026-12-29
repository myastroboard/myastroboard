"""When the GitHub Actions workflow that runs after a release starts."""

import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[1]
_REPOSITORY = 'myastroboard/myastroboard'
# What GitHub sends once the image of a release tag is published
_RELEASE_RUN = {
    'conclusion': 'success',
    'event': 'push',
    'head_branch': 'v1.10.2',
    'head_repository.full_name': _REPOSITORY,
}


def _starts(event_name: str, run: dict[str, str] | None = None) -> bool:
    """Evaluate the condition of the job, made of comparisons joined by ``&&`` and ``||``."""
    workflow = (_ROOT / '.github' / 'workflows' / 'post-release-cleanup.yml').read_text(encoding='utf-8')
    condition = re.search(r'^    if: (?:>-\n)?(.+?)^    runs-on:', workflow, re.MULTILINE | re.DOTALL)
    assert condition, 'the job has no condition'
    values = {'github.event_name': event_name, 'github.repository': _REPOSITORY}
    values.update({f'github.event.workflow_run.{name}': value for name, value in (run or {}).items()})
    expression = re.sub(
        r"'[^']*'|github[\w.]*",
        lambda found: found[0] if found[0].startswith("'") else repr(values.get(found[0], '')),
        ' '.join(condition[1].split()),
    )
    return eval(expression.replace('&&', 'and').replace('||', 'or'), {'__builtins__': {}})


@pytest.mark.unit
def test_the_changelog_is_archived_after_a_release():
    assert _starts('workflow_run', _RELEASE_RUN)
    assert _starts('release')
    assert _starts('workflow_dispatch')


@pytest.mark.unit
@pytest.mark.parametrize(
    'change',
    [
        {'conclusion': 'failure'},
        {'event': 'pull_request'},
        {'event': 'workflow_dispatch'},
        {'head_repository.full_name': 'someone/myastroboard'},
        {'event': 'pull_request', 'head_repository.full_name': 'someone/myastroboard'},
    ],
)
def test_no_other_run_archives_the_changelog(change):
    """Only a tag pushed to this repository is a release, whatever the name of the branch of the run."""
    assert not _starts('workflow_run', {**_RELEASE_RUN, **change})
