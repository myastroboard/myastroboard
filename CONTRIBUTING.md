# Contributing to MyAstroBoard

First off, thank you for considering contributing to MyAstroBoard! It's people like you that make MyAstroBoard such a great tool for the astronomy community.

This guide covers what is specific to MyAstroBoard. The rules shared by every repository of the
organization (branches, commits, changelog, AI disclosure, coding rules) are in the
[organization's contributing guide](https://github.com/myastroboard/.github/blob/main/CONTRIBUTING.md)
and the [organization standards](https://github.com/myastroboard/.github/blob/main/standards/ORG_STANDARDS.md).

## Table of Contents

- [Code of Conduct](#code-of-conduct)
- [Getting Started](#getting-started)
- [Development Process](#development-process)
- [How Can I Contribute?](#how-can-i-contribute)
- [Style Guidelines](#style-guidelines)
- [Testing](#testing)
- [Pull Request Process](#pull-request-process)
- [Community](#community)

## Code of Conduct

This project and everyone participating in it is governed by our [Code of Conduct](CODE_OF_CONDUCT.md). By participating, you are expected to uphold this code. Please report unacceptable behavior to the project maintainers.

## Getting Started

### Prerequisites

Before you begin, make sure you have:
- Docker and Docker Compose installed
- Python 3.15 or higher (for local development)
- Git for version control
- A GitHub account

### Setting Up Your Development Environment

1. **Fork the Repository**
   ```bash
   # Fork on GitHub, then clone your fork
   git clone https://github.com/YOUR_USERNAME/myastroboard.git
   cd myastroboard
   ```

2. **Add Upstream Remote**
   ```bash
   git remote add upstream https://github.com/myastroboard/myastroboard.git
   ```

3. **Set Up Development Environment**
   ```bash
   # Option 1: Using Docker (recommended)
   docker-compose -f docker-compose-dev.yml up --build

   # Option 2: Local Python environment
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   pip install -r requirements-dev.txt
   ```

4. **Verify Installation**
   - Access the application at http://localhost:5000
   - Check that all features load correctly

### Project Documentation

Please read through our documentation before contributing:
- [Installation Guide](docs/1.INSTALLATION.md)
- [Quick Start](docs/2.QUICKSTART.md)
- [Organization](docs/5.ORGANIZATION.md)
- [Cache System](docs/CACHE_SYSTEM.md)
- [Translations](docs/7.TRANSLATIONS.md)

## Development Process

### Branching Strategy

We use a simplified Git workflow:

- `main` - Production-ready code
- Feature branches - Named `feature/description` or `fix/description`

### Creating a Branch

```bash
# Update your main branch
git checkout main
git pull upstream main

# Create a feature branch
git checkout -b feature/your-feature-name
# or
git checkout -b fix/issue-description
```

## How Can I Contribute?

### Reporting Bugs

Before creating bug reports, please check existing issues to avoid duplicates.

When you create a bug report, include:
- **Clear descriptive title**
- **Detailed description** of the issue
- **Steps to reproduce** the problem
- **Expected behavior** vs actual behavior
- **Environment details** (OS, Docker version, Python version)
- **Screenshots** if applicable
- **Log files** from `data/myastroboard.log`

### Suggesting Enhancements

Enhancement suggestions are tracked as GitHub issues. When creating an enhancement suggestion:
- **Use a clear descriptive title**
- **Provide detailed description** of the suggested enhancement
- **Explain why this enhancement would be useful**
- **Include mockups or examples** if applicable

### Your First Code Contribution

Unsure where to begin? Look for issues labeled:
- `good first issue` - Good for newcomers
- `help wanted` - Extra attention needed
- `documentation` - Documentation improvements

MyAstroBoard is an opinionated core rather than a plugin platform: the self-contained ways to
add value - a translation, a target catalogue, a connector, an export formatter - are listed
with their step-by-step recipes in [docs/EXTENDING.md](docs/EXTENDING.md). Start there if you
want a bounded first contribution.

### Pull Requests

1. **Create an Issue First** - For significant changes, create an issue to discuss your approach
2. **Write Code** - Follow our style guidelines
3. **Add Tests** - Include tests for new functionality
4. **Update Documentation** - Update relevant documentation
5. **Update the changelog** - Required for any `feature/` or `fix/` branch, see below
6. **Submit PR** - Use our Pull Request template

### Changelog

Every notable change is recorded in [CHANGELOG.md](CHANGELOG.md), under the `## [Unreleased]`
section at the top of the file, in the matching subsection (`### Features`, `### Fixes`, or
`### Breaking changes`). Replace a subsection's `- None.` placeholder with your bullet, or add to
the existing list.

**Any PR from a `feature/` or `fix/` branch must include a CHANGELOG.md entry** - a CI check
(`Require Changelog Entry`) fails the PR otherwise. Branches under other prefixes (`chore/`,
`docs/`, `refactor/`, `test/`...) are not required to, though they may add one if the change is
user-visible.

**Keep entries short - one or two lines, not a novel.** A changelog bullet says *what* changed
and, if it's not obvious, *where* to find it (tab, menu, endpoint) - it is not the place for
paragraphs of rationale, a full design writeup, or a step-by-step walkthrough. If a feature needs
more explanation than that, put the detail in `docs/` and link to it from the bullet - the pattern
already used throughout the file (e.g. `docs/OBSERVATION_LOG.md`, `docs/LOCATIONS.md`).

On release, an automated PR moves the `## [Unreleased]` content to a new dated `## X.Y.Z
(YYYY-MM-DD)` section and resets `## [Unreleased]` to the empty template - the release notes are
generated directly from what was under `## [Unreleased]` at tag time, so an entry that reads like
a novel there ends up in the GitHub release too.

### CPU compatibility

The amd64 image must keep running on x86-64 CPUs without x86-64-v2 (no SSE4.2/POPCNT). In
practice that is a VM with a generic CPU model, e.g. Proxmox `kvm64` - the default of the Home
Assistant OS VM scripts, so a common setup, not a legacy one. Some PyPI wheels (current NumPy,
for one) require x86-64-v2 and crash at import there with "Illegal instruction".

The `CPU compatibility` workflow checks this on every PR that touches `requirements.txt` or the
`Dockerfile` (Dependabot included), and the release workflow runs the same check on the image it
is about to publish - a failure there blocks the release. Run it locally with:

```bash
docker build -t myastroboard:cpu-compat .
sh scripts/check_cpu_compat.sh myastroboard:cpu-compat
```

When it fails, the log names the root-cause package(s). Then, in order of preference:

1. **Stay on the current version** - close the Dependabot PR with `@dependabot ignore this minor
   version` (or add an `ignore` entry in `.github/dependabot.yml`). Right for most bumps.
2. **Rebuild the package from source** - add it to `REBUILD_FOR_OLD_CPUS` in the `Dockerfile`
   (e.g. `"numpy pandas"`), when the update is needed (security fix, Python support). The compiler
   defaults target any x86-64 CPU; a package that raises its own baseline (as NumPy does) also needs
   its build option in the rebuild loop, and one with extra build dependencies needs them in the
   builder stage.
3. **Drop support for these CPUs** - a maintainer decision, to be documented and announced.

## Style Guidelines

### Language Requirement

**IMPORTANT**: All code, comments, documentation, and user-facing text MUST be in English.

This includes:
- Variable names, function names, class names
- Comments and docstrings
- Error messages and UI text
- Documentation and commit messages
- Pull request descriptions

### Python Style Guide

We follow [PEP 8](https://pep8.org/) with these specifics:

#### Code Formatting
- **ruff** formats and lints (`pyproject.toml`, which extends the organization baseline
  `.github/org/ruff.base.toml`); quote style is left as written
- Maximum line length: **120 characters**
- Use **4 spaces** for indentation (no tabs)
- Use **f-strings** for string formatting
- Use **type hints** where beneficial

#### Example:
```python
from typing import Optional, Dict, List
from logging_config import get_logger

logger = get_logger(__name__)


def calculate_observation_score(
    altitude: float, magnitude: float, moon_separation: float, weather_quality: Optional[float] = None
) -> Dict[str, float]:
    """
    Calculate observation quality score for a celestial object.

    Args:
        altitude: Object altitude in degrees
        magnitude: Object visual magnitude
        moon_separation: Angular separation from moon in degrees
        weather_quality: Optional weather quality factor (0-1)

    Returns:
        Dictionary containing score components and total score
    """
    logger.debug(f"Calculating score for altitude={altitude}, mag={magnitude}")

    # Implementation here
    score = {
        'altitude_score': altitude / 90.0,
        'magnitude_score': max(0, 1 - magnitude / 10),
        'moon_score': moon_separation / 180.0,
    }

    return score
```

### Logging Guidelines

**MANDATORY**: Use centralized logging system

```python
from logging_config import get_logger

logger = get_logger(__name__)

# Use appropriate log levels
logger.debug("Detailed debugging information")
logger.info("General information about program execution")
logger.warning("Warning about unexpected situation")
logger.error(f"Error occurred: {error_details}")
logger.exception("Critical error with stack trace")
```

**NEVER**:
- Use `print()` statements for logging
- Import `logging` directly
- Create your own logger configuration

### JavaScript Style Guide

#### Tooling

Formatting is handled by **VSCode's built-in JS formatter** (no Node.js required).
Copy `.vscode/settings.json.example` to `.vscode/settings.json` (git-ignored), then open the project in
VSCode: formatting applies automatically on save.
The `.editorconfig` file enforces the same rules (indent, line endings, encoding) in any other editor.

There is no standalone JS linter today. Keep the code clean manually and follow the conventions below.

#### Naming conventions

| Thing | Convention | Example |
|---|---|---|
| File names | `snake_case` | `api_helper.js`, `plan_my_night.js` |
| Functions | `camelCase` | `fetchWeatherData()` |
| Private helpers | `_camelCase` | `_buildPaginationHtml()` |
| Variables / constants | `camelCase` | `currentConfig` |
| Module-level constants | `UPPER_SNAKE_CASE` | `API_BASE` |

#### Code style

- Use **ES6+** modern syntax
- Use **`const`** by default, **`let`** when reassignment is needed, never `var`
- Use **single quotes** for strings
- **4 spaces** indentation (enforced by `.editorconfig`)
- Keep functions small and focused
- Add JSDoc comments for public functions

#### Example:
```javascript
/**
 * Fetches observation data for a specific catalogue.
 * @param {string} catalogueName
 * @param {Object} options
 * @returns {Promise<Object>}
 */
async function fetchCatalogueData(catalogueName, options = {}) {
    const response = await fetchJSON(`/api/catalogue/${catalogueName}`, options);
    return response;
}
```

#### Modals

Open and close every Bootstrap modal with `openModal()` / `closeModal()` from
`static/js/utils.js` - never `new bootstrap.Modal(...)` or `instance.hide()` directly, and
never strip `.modal-backdrop` / `body.modal-open` by hand. The helper handles the
close-before-open rule (Bootstrap 5.3 can't stack modals), instance disposal on the shared
shells, the mid-transition `hide()` no-op, and Back-button dismissal. A detail opened from another
modal passes `returnToPrevious: true`, so that closing it shows that modal again. See
`.github/instructions/copilot.instructions.md` (Frontend -> Modals).

### CSS Style Guide

- Use **BEM** naming convention where applicable
- Group related properties together
- Use CSS variables for colors and common values
- Mobile-first responsive design

### HTML Templates Style Guide

Templates are in `templates/` (Jinja2/Flask) and `static/offline.html`. They are linted with **djlint**.

#### The main page and its fragments

`templates/index.html` holds the head, the navigation, the footer and the scripts, and includes the rest:

| Folder | One file per | Example |
|--------|--------------|---------|
| `templates/tabs/` | main tab | `#equipment-tab` -> `tabs/equipment.html` |
| `templates/tabs/my_settings/`, `templates/tabs/parameters/` | sub-tab of My settings, of App settings | `#backup-restore-subtab` -> `tabs/parameters/backup_restore.html` |
| `templates/modals/` | modal | `#location-edit-modal` -> `modals/location_edit.html` |

- A fragment is one whole element: it closes every tag it opens, and is named after the id of that element
  (`tests/test_template_fragments.py` checks it).
- It keeps the indentation it has in the page, and its `{% include %}` starts at the beginning of the line:
  the include adds nothing to the HTML that is served.
- New markup goes in the fragment of its tab or modal, not in `index.html`.

The public pages (`/u/...`) are in `templates/public/`. Outside `tabs/` and `modals/`, a name that starts
with `_` is a part that several pages include, never a page of its own.

#### Running the linter

`djlint` is included in `requirements-dev.txt` - no separate install needed if you already set up the dev environment.

```bash
djlint templates/ static/offline.html --profile jinja --lint --ignore H021,H023,H030,H031,J004,J018
```

#### Ignored rules and why

| Rule | Reason |
|------|--------|
| H021 | Inline styles are used intentionally for JS-driven show/hide (`style="display: none;"`) |
| H023 | HTML entity references (`&deg;`, `&amp;`) are valid and preferred over raw Unicode in content |
| H030 | `offline.html` is a PWA fallback page, not a public web page - meta description is irrelevant |
| H031 | Meta keywords are obsolete and ignored by all modern search engines |
| J004 | Static assets use versioned URLs (`/static/file.css?v={{ version }}`) for cache-busting instead of `url_for('static', ...)` |
| J018 | Form actions target explicit API routes (e.g. `/api/auth/login`), not Flask view functions |

#### Conventions

- Form `method` attribute must be **lowercase**: `method="post"`, not `method="POST"`
- Avoid consecutive blank lines inside markup (djlint H014)
- New templates should include a `<meta name="description">` unless they are internal/fallback pages
- **NEVER** use `innerHTML` in `static/js/**` (writes or reads for rendering).
- **NEVER** introduce new `DOMUtils.setTrustedHTML(...)` callsites.
- Build UI with explicit DOM APIs: `document.createElement`, `textContent`, `appendChild`, `setAttribute`.
- For text and API/user content, always use `textContent` (never HTML string interpolation).
- Before re-rendering containers, use `DOMUtils.clear(container)`.
- Preserve existing IDs/classes/data-attributes required by listeners and Bootstrap behavior.

#### Inline `style` attribute

**NEVER** add a `style="..."` attribute (in templates, or via `element.style.x = ...` / `setAttribute('style', ...)` in JS) to express *static* presentation - colors, sizes, spacing, font-size, etc. Put it in a CSS class in the relevant `static/css/bs_*.css` file instead, even if it means adding a small one-off utility class. A `<div>` that already carries a `class` and *also* carries a hardcoded `style` is the smell to avoid - the static declaration belongs in CSS, not duplicated inline.

Two narrow exceptions, both allowed:
- **JS-driven show/hide**: `style="display: none;"` in markup, or `el.style.display = 'none'` in JS, to toggle visibility at runtime. This is intentional (see djlint H021 above) - don't rewrite these to `classList.toggle('d-none')` unless you're already touching that code for another reason.
- **Genuinely per-instance dynamic values that can't be a static class**: e.g. Bootstrap's own documented progress-bar pattern (`<div class="progress-bar" style="width: 25%">`), or a computed pixel offset/color/width set at runtime from data. These are fine as direct `.style.x` writes; don't invent a CSS class per possible value.

If you're unsure whether a given `style` is "static" or "dynamic", check whether the value ever changes after initial render without a full class swap - if it doesn't, it's static and belongs in CSS.

### Git Commit Messages

Follow these conventions:

- Use present tense ("Add feature" not "Added feature")
- Use imperative mood ("Move cursor to..." not "Moves cursor to...")
- Limit first line to 72 characters
- Reference issues and pull requests when applicable

#### Format:
```
<type>: <subject>

<body>

<footer>
```

#### Types:
- `feat`: New feature
- `fix`: Bug fix
- `docs`: Documentation changes
- `style`: Code style changes (formatting, no code change)
- `refactor`: Code refactoring
- `test`: Adding or updating tests
- `chore`: Maintenance tasks

#### Examples:
```
feat: Add aurora prediction functionality

Implement aurora borealis predictions using space weather data.
Includes API endpoint, frontend display, and caching.

Closes #123
```

```
fix: Correct moon phase calculation for southern hemisphere

The moon phase calculation was not accounting for observer latitude.
Updated algorithm to properly handle southern hemisphere observations.

Fixes #456
```

## Testing

### Running Tests

```bash
# Run all tests
pytest

# Run specific test file
pytest tests/utils/test_utils.py

# Run with coverage
pytest --cov=backend --cov-report=html

# Run in Docker
docker-compose -f docker-compose-dev.yml run myastroboard pytest
```

### Writing Tests

- Place tests in the `tests/` directory, mirroring the `backend/` package layout (e.g. `backend/skytonight/foo.py` -> `tests/skytonight/test_foo.py`)
- Name test files `test_*.py`
- Name test functions `test_*`
- Use descriptive test names
- Include docstrings explaining what is tested
- Use fixtures from `conftest.py` (shared at the `tests/` root - applies to every subdirectory)
- Don't create top-level "coverage boost" files spanning several unrelated modules - add the test to the file for the module actually under test, even if that means several small edits across files

#### Example:
```python
import pytest
from backend.utils import parse_coordinates


def test_parse_coordinates_valid_input():
    """Test coordinate parsing with valid decimal degrees."""
    lat, lon = parse_coordinates("48.8566", "2.3522")
    assert lat == pytest.approx(48.8566)
    assert lon == pytest.approx(2.3522)


def test_parse_coordinates_invalid_format():
    """Test coordinate parsing handles invalid format gracefully."""
    with pytest.raises(ValueError):
        parse_coordinates("invalid", "coordinates")
```

### Browser E2E Tests

`tests/e2e/` drives a real Chromium browser (Playwright) against a real running
instance of the app, for behavior that only shows up in an actual browser
(navigation, URL hash sync, console warnings) rather than backend logic.
They are excluded from the default `pytest` run (`pytest.ini` deselects the
`e2e` marker) since they're slower and need a browser binary - the commands
above are unaffected.

```bash
# One-time setup
playwright install chromium

# Run only the e2e suite
pytest tests/e2e/ -m e2e
```

See `tests/README.md` for details on the fixtures (`live_server_url`, `login`,
`logged_in_page`).

### API Route Changes

`tests/blueprints/test_route_inventory.py` maintains the v1.0 API contract: it fails if any route is added, removed, renamed, or changes its HTTP method.

**If you add or rename an API route**, update `EXPECTED_ROUTES` in that file to match, and document the change in `CHANGELOG.md` (`## [Unreleased]`).

```bash
# Quick check after touching app.py or skytonight_api.py
pytest tests/blueprints/test_route_inventory.py
```

The failure output lists exactly which routes are unexpected or missing, so you know precisely what to update.

### Test Coverage

- Aim for **80%+ code coverage** for new code
- Test both success and failure paths
- Test edge cases and boundary conditions
- Mock external dependencies (Docker, APIs, etc.)

## Pull Request Process

### Before Submitting

1. **Update your branch** with latest main
   ```bash
   git checkout main
   git pull upstream main
   git checkout your-branch
   git rebase main
   ```

2. **Run tests and linting**
   ```bash
   pytest
   ruff format .
   ruff check .
   pyright
   djlint templates/ static/offline.html --profile jinja --lint --ignore H021,H023,H030,H031,J004,J018
   ```
   `ruff` covers the whole repository (`backend/`, `tests/`, `scripts/`). `pyright`, run bare,
   checks the scope set in `pyrightconfig.json`: `backend/` and `scripts/`, on top of the
   organization baseline (`.github/org/pyright.base.json`, synced - do not edit it). `tests/` stays
   out: test code leans heavily on `monkeypatch`, `MagicMock` and API JSON read without `None`
   checks, which gives about 1,550 errors that are not real findings (measured 2026-11-19).
   It must report 0 errors and 0 warnings, with the baseline unrelaxed: every parameter is
   annotated, and generics carry their type arguments (`dict[str, Any]`, not `dict`). A
   suppression names its rule and gives a reason (`# pyright: ignore[reportArgumentType]` with a
   comment above saying why), never a bare `# type: ignore`. Types used only in annotations that
   would close an import cycle are imported under `if TYPE_CHECKING:` (annotations are evaluated
   lazily on Python 3.15).
   `pyright` is the CLI equivalent of the Pylance errors VSCode shows inline - both come from
   `requirements-dev.txt` and read the same `pyrightconfig.json` at the repo root, so a clean
   `pyright` run means Pylance should show no problems either. If VSCode still shows
   stale errors after a config change, run "Python: Restart Language Server" from the command palette.
   For JavaScript, open the file in VSCode - formatting is applied on save automatically.
   No separate JS lint step is required.

3. **Update documentation** if needed

4. **Update VERSION** file if applicable (maintainers will handle for releases)

### Submitting the Pull Request

1. **Push to your fork**
   ```bash
   git push origin your-branch
   ```

2. **Create Pull Request** on GitHub:
   - Use the pull request template
   - Link related issues
   - Provide clear description of changes
   - Add screenshots for UI changes
   - Ensure CI checks pass (`codeql`, `validate-i18n`, `validate-html`, `docker-publish`,
     `cpu-compat` when `requirements.txt` or the `Dockerfile` changes - see
     [CPU compatibility](#cpu-compatibility) - and `require-changelog` for `feature/`/`fix/`
     branches)

3. **Address Review Comments**:
   - Respond to all feedback
   - Make requested changes
   - Push updates to the same branch
   - Re-request review when ready

### PR Checklist

The checklist lives in the [pull request template](.github/pull_request_template.md). It only lists
what CI cannot check for you: self-review, tests, a Docker run, docs, dependencies,
`docs/PRIVACY.md`, an Alembic revision for a change to `backend/db/schema.py` (see
[docs/DATABASE.md](docs/DATABASE.md#changing-the-schema)), and breaking changes.

### Review Process

- Maintainers will review your PR
- At least one approval required
- CI checks must pass
- Squash and merge strategy used

## Community

### Getting Help

- **Issues**: Check existing issues or create a new one
- **Discussions**: Use GitHub Discussions for questions
- **Documentation**: Read the [docs/](docs/) folder

### Recognition

Contributors will be acknowledged in:
- Release notes
- Project documentation
- GitHub contributors list

## Directory-Specific Contribution Notes

### Backend (`backend/`)
- All modules must use centralized logging
- Add type hints to function signatures
- Follow existing patterns for API endpoints
- Update relevant tests in `tests/`
- If you add or modify user-facing text, update the translation files - see [docs/7.TRANSLATIONS.md](docs/7.TRANSLATIONS.md)
- **No new cross-feature import cycles.** The per-domain packages (`skytonight/`, `observation/`,
  `equipment/`, `weather/`, `astroweather/`, `space/`, `cache/`) must not gain a new module-level
  `import` that closes a dependency loop between two of them. A shared helper goes in `utils/`; a
  genuine request-time call into another feature that would close a loop uses a commented lazy
  import inside the function. See [docs/EXTENDING.md](docs/EXTENDING.md#the-one-hard-rule-no-new-cross-feature-dependency-cycles).
- **Persistent data goes in the database** (`backend/db/`): per-user records through
  `db/documents.py`, install-wide values through `db/settings_store.py`, read-modify-write inside one
  `db.engine.transaction()`. No new JSON data file under `data/` (caches excepted). Schema changes
  need an Alembic revision - see [docs/DATABASE.md](docs/DATABASE.md#for-contributors).

### Frontend (`static/js/`, `static/css/`, `templates/`)
- Maintain vanilla JavaScript (no frameworks)
- Follow existing CSS structure (separate files per feature)
- Ensure mobile responsiveness
- Test in multiple browsers
- Equipment presets are edited in `presets/equipment/<type>/<manufacturer>.json`, then built into
  `static/data/equipment_presets.json` with `python scripts/build_equipment_presets.py` - see
  [docs/EQUIPMENT.md#adding-or-editing-a-preset](docs/EQUIPMENT.md#adding-or-editing-a-preset).
  A preset request without a pull request goes through the "Equipment preset" issue template.

### Documentation (`docs/`)
- The pages are published at [docs.myastroboard.org](https://docs.myastroboard.org/) by the
  *Documentation site* workflow; see [docs-site/README.md](docs-site/README.md). A new page must
  also be added to `docs-site/SUMMARY.md`, the site menu (a test checks it).
- **Every page is listed in [docs/README.md](docs/README.md)**, under the audience that reads it
  (using, running, contributing), and new tabs or sub-tabs go in its *Where is it?* table.
- **One subject, one page.** Link to the page that owns a subject instead of copying it: the file
  tree lives in `docs/5.ORGANIZATION.md`, cache TTLs in `docs/CACHE_SYSTEM.md`, routes in
  `docs/API_ENDPOINTS.md`, and the AI instructions point to them.
- **Feature pages read top-down**: what you see and do, then how it works, then the technical
  reference (routes, files, data model) at the end. Apply it to new pages and to sections you
  rewrite.
- **Name screens as the UI does** (`App settings -> Network`, `My settings -> Customize`), with
  `->` between levels.
- **No version tags in headings** ("(v1.2)"): they age, and they change the anchor when removed. Say
  "since 1.2" in the text when it matters.
- **Never describe a feature that does not exist**, and never state a time-bound fact ("has not
  changed since...") that will silently go wrong.
- **English, ASCII punctuation** (org standards): `-` not an en or em dash, `'` not a curly
  apostrophe, `->` not an arrow character, `...` not an ellipsis character.
- Add screenshots for visual features, in `docs/img/`, with no real location or personal data.
- `tests/test_docs.py` checks internal links and anchors, that every route is in
  `docs/API_ENDPOINTS.md`, and the punctuation: run it after any docs change.

### Tests (`tests/`)
- Mirror backend structure
- Use pytest fixtures from `conftest.py`
- Add integration tests for new features
- Mock external dependencies

### Target Catalogues (`backend/catalogues/`)
- Follow the JSON format of the existing catalogues (cross-reference map/list, or standalone
  object list) - full recipe in [docs/EXTENDING.md#target-catalogue](docs/EXTENDING.md#target-catalogue)
- Register the catalogue in `skytonight_catalogue_builder.py`, add it to
  `SKYTONIGHT_PREFERRED_NAME_ORDER`, document it in `docs/SKYTONIGHT.md`, and add a builder test
- Catalogue data must be verifiable against a published source - cite it

## Questions?

Don't hesitate to ask questions by:
- Creating an issue with the `question` label
- Starting a discussion in GitHub Discussions
- Commenting on relevant issues or PRs

Thank you for contributing to MyAstroBoard! 🌙✨
