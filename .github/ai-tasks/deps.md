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

The task runs the `maj-dependances` skill in `auto` mode.

## Schedule

Weekly, on Monday early morning (Europe/Paris). Exact times per repository:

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
