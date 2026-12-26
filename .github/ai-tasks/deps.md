# AI scheduled task: deps

Declared under the "declared scheduled tasks" exception of the organization standards
(section 1).

**This file is synced.** Its source of truth is `standards/ai-tasks/deps.md` in
[myastroboard/.github](https://github.com/myastroboard/.github). Do not edit the copy. The
maintainer approves the task by merging it there, then merging the sync pull request in each
repository; until then, that repository is not covered.

## Goal

Update the backend and frontend dependencies, one tested batch at a time, without changing
behavior. Each update is either applied and verified, or left out with a concrete reason.
Pinned versions are documented in `DEPENDENCY_PINS.md` and re-checked on every run.

The task runs the `maj-dependances` skill in `auto` mode. Its reference copy is
[standards/skills/maj-dependances](https://github.com/myastroboard/.github/tree/main/standards/skills/maj-dependances).

## Runner

| Repository | Runs in | Signed by |
|---|---|---|
| myastroboard | GitHub Actions, [ai-deps.yml](https://github.com/myastroboard/.github/blob/main/.github/workflows/ai-deps.yml) | `myastrobot[bot]` |
| myastrocast, myastroshine, myastroshot | Claude scheduled task, until they move to the workflow | the maintainer's account |

In GitHub Actions the assistant only has a read-only token: it commits locally and writes the text
of the pull request. A second job, without AI, checks the commits against this file, then pushes the
branch and opens the pull request (or the issue) as MyAstroBot. During the move, a Claude scheduled
task may still run on myastroboard; it follows the same rules.

## Schedule

Weekly, on Monday early morning (Europe/Paris). Times per repository (the workflow's cron is in UTC,
so it runs one hour later in summer, and GitHub may start it late):

| Repository | Time |
|---|---|
| myastrocast | 05:07 |
| myastroboard | 05:17 |
| myastroshine | 05:27 |
| myastroshot | 05:37 |

## Branch

`chore/ai-deps-<YYYY-MM-DD>`, created from an up-to-date `main`. Suffix `-2`, `-3`... if a
branch of that name already exists on `origin`.

## Allowed paths

- Dependency manifests and lockfiles: `package.json`, `package-lock.json` (or the repository's
  other JS lockfile), `requirements*.txt`, `pyproject.toml`, `uv.lock` / `poetry.lock`, at any
  depth
- Vendored third-party libraries (for example `static/vendor/<library>/`), only for a library
  already vendored in the repository, under these conditions:
  - Before replacing it, the vendored copy is checked identical to the official release of its
    current version (npm package or upstream release asset). If it differs (local patch, unknown
    origin), the library is not updated and the difference is reported in the pull request.
  - The new files come from the official release of the target version, never from a CDN mirror
    or a rebuild. The set of vendored files stays the same, apart from renames that carry the
    version in the file name; a file the new release adds is vendored only if the project loads
    it.
  - The license file shipped with the release is updated alongside.
  - Source files that reference the vendored files (script and style URLs, version strings) are
    updated to match, each one listed in the pull request.
- `DEPENDENCY_PINS.md`
- `docs/deps/<YYYY-MM-DD>.md` (the run report)
- Source files, only for minimal changes required by a breaking change of an updated
  dependency, each one listed with its reason in the pull request

Never changed: tests, CI workflows, Dockerfiles and base images, runtime versions (`engines`,
`.nvmrc`, `requires-python`), `.github/`, `CHANGELOG.md`.

## Done

The run commits only when the whole Definition of done (standards, section 14) passes and the
test count is not lower than the baseline taken before any change. Otherwise it commits nothing,
pushes nothing, and opens an issue titled `chore(deps): scheduled update blocked <YYYY-MM-DD>`
with the blocking condition and the failing output. If no dependency needs updating, it does
nothing and opens no issue.

## Pull request

- Title: `chore(deps): update dependencies <YYYY-MM-DD>`
- The description states it was opened by a scheduled task and names this file.
- Review requested from the maintainer. The task never approves, merges, closes, or enables
  auto-merge, and never pushes to `main`.
- An earlier open `chore/ai-deps-*` pull request is left untouched and mentioned in the new one.
