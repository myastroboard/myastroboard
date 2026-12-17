# Imaging projects

**Astrodex tab -> Projects sub-tab** (new in 1.10)

A serious image is built over several nights, often several months, and filter by filter. An
imaging project records that commitment: one target, one equipment combination, an integration
goal and, optionally, one goal per filter ("20 h: 8 h H-alpha, 6 h OIII, 6 h SII"). Night after
night it shows where you stand, what is left, and how long the target stays in the sky.

A project is not a wishlist item. The [wishlist](SESSION_ANALYTICS.md) records an intent ("I
would like to image M 33"); a project is a measured commitment. A project can be born from a
wishlist item (the flag button on its row), then both live apart.

## Table of Contents

- [Creating a project](#creating-a-project)
- [How progress is counted](#how-progress-is-counted)
- [Linking log entries](#linking-log-entries)
- [Status](#status)
- [Visibility and season](#visibility-and-season)
- [Tonight in Plan My Night](#tonight-in-plan-my-night)
- [Saved framing](#saved-framing)
- [Final picture](#final-picture)
- [Data and privacy](#data-and-privacy)
- [API endpoints](#api-endpoints)

## Creating a project

**New project** in the Projects sub-tab, or the flag button of a wishlist row (prefilled with
that object). The form asks for:

- **Target**: a catalogue name (M 42, NGC 7000...). It is resolved against the SkyTonight
  dataset and frozen: aliases, constellation and position never change afterwards.
- **Equipment**: one of your combinations, or none. Changing it later breaks nothing.
- **Integration goal**, in hours. Left empty, it is the sum of the filter goals.
- **Goals per filter** (optional, up to 10): a filter name and a number of hours. The names
  of your equipment filters are suggested; a goal is matched to logged frames by its filter name,
  the same name a per-filter breakdown, a FITS `FILTER` header or an AstroBin acquisition carries.
- **Count my log entries already on this target** (ticked by default): the entries already in
  your Observation Log on that target, and not linked to another project, count towards the new
  project.

A user has at most 100 projects (`MAX_IMAGING_PROJECTS`).

## How progress is counted

Progress is never stored: it is computed on every read from the Observation Log entries linked
to the project, so editing or deleting an entry shows at once.

- **Total**: the integration of every linked entry.
- **Per filter**: from the entries' [per-filter breakdown](OBSERVATION_LOG.md). A row counts
  towards the goal on the same equipment filter, else the goal of the same name, else the only
  goal of the same filter type: a capture linked to your "Baader H-Alpha 7nm" fills the goal typed
  "Ha" (R, G and B are one type, so they match by name only). A filter you logged without a goal
  is still listed, with no percentage.
- **Without a filter breakdown**: integration logged on an entry with no breakdown counts towards
  the total only, and is shown on its own line.
- **Nights**: the distinct nights with a linked entry, and the last one. **Logged nights** lists
  them.

## Linking log entries

When you add an entry to the Observation Log (by hand or by importing a plan), it is linked
automatically to the **newest project in progress on the same target** (the target's aliases
count: an entry on NGC 1976 joins a project on M 42). When none is in progress, a project still
in preparation takes it, and moves to "In progress".

The link is yours afterwards: the entry form has an **Imaging project** field to choose another
project or none. A new entry defaults to "Automatic". Paused, done and abandoned projects never
collect entries on their own.

Deleting a project keeps its log entries; they are only unlinked.

## Status

| Status | Meaning |
|---|---|
| Preparing | Created, nothing captured yet. Collects entries when no project is in progress on the target. |
| In progress | The default. Collects new entries; proposed in Plan My Night when up. |
| Paused | Kept with its history; out of Plan My Night and of automatic linking. |
| Done | Goal reached or declared so. Offers to add the final picture to Astrodex. |
| Abandoned | Kept for the record, hidden from the default view. |

The status is changed by hand from the project's card. The list shows the open projects by
default (preparing, in progress, paused); the selector shows done, abandoned or all.

## Visibility and season

Each card says, for your active location:

- how long the target is up **tonight** (dark hours above your altitude limits and horizon);
- otherwise the **next window**: the first night with at least one useful hour;
- the **end of season**: the first week the target drops below one useful hour again ("Season
  ends in about 5 weeks"). Under four weeks, it is highlighted.

One night a week is sampled over the next 26 weeks, with the same night grids as the wishlist
and the visibility calendar. A planet or a comet has no fixed position: its card says so instead.

## Tonight in Plan My Night

At the top of Plan My Night, **Your projects up tonight** lists the projects in progress with at
least one useful hour tonight, the most urgent first: the fewest weeks left in the season, then
the most time left to shoot. Each row has an **Add to the plan** button and, when the project has
filter goals not reached yet, the filter to shoot tonight:

- under a moderate or bright Moon, a line filter (H-alpha first, OIII last: moonlight is
  scattered sunlight, strongest in the blue), or "wait for a darker night" when only broadband
  goals are left;
- on a dark or partly dark night, a broadband filter first, since those need the dark sky;
- within a family, the filter with the most time left.

The filter's family comes from its equipment type when the goal is one of your equipment
filters, else from its name (Ha, OIII, SII, L, R, G, B). The Moon levels are those of the
[Moon-aware filter advice](SKYTONIGHT.md#moon-aware-filter-advice).

## Saved framing

The framing button of a project opens the [framing simulator](SKYTONIGHT.md#framing-simulator) on the project's
target with **Save framing to the project**: the frame centre (absolute RA/Dec), the sensor
rotation and the combination are stored on the project. Opening the simulator from the project
again starts from that framing, so you shoot the same field night after night. A saved framing
shows as a badge on the card.

## Final picture

A done project with logged nights offers **Add the final picture to Astrodex**. It uses the
Observation Log's own flow on the project's last entry: the picture lands in Astrodex (metadata
stripped, as every upload) and the entry links to it.

## Data and privacy

Projects are private to their owner, like the Observation Log. They are stored in the database
(`imaging_projects`, `imaging_project_filter_goals`; the link is `observation_entries.project_id`),
deleted with the account, included in **Download my data** (`imaging_projects/`) and in the admin
backup. See [PRIVACY.md](PRIVACY.md).

## API endpoints

All routes are self-scoped; writes need the `user` or `admin` role.

| Method | Route | What it does |
|---|---|---|
| `GET` | `/api/imaging-projects` | Your projects with their progress; with the season outlook and tonight's Moon level unless `outlook=0` |
| `POST` | `/api/imaging-projects` | Create a project; `link_existing: true` links the earlier entries on its target |
| `GET` | `/api/imaging-projects/tonight` | Projects in progress up tonight, most urgent first, with the advised filter |
| `GET` | `/api/imaging-projects/<id>` | One project with its progress and the log entries that count towards it |
| `PATCH` | `/api/imaging-projects/<id>` | Change `status`, `combination_id`, `goal_minutes`, `filter_goals` or `notes` |
| `DELETE` | `/api/imaging-projects/<id>` | Delete; its log entries stay, unlinked |
| `PUT` | `/api/imaging-projects/<id>/framing` | Save the framing: `ra_deg`, `dec_deg`, `rotation_deg` (0-180), `combination_id` |
| `DELETE` | `/api/imaging-projects/<id>/framing` | Forget the saved framing |

Errors carry a key the interface translates: `missing_name`, `invalid_goal`, `invalid_status`,
`unknown_combination`, `invalid_framing` (400), `too_many_projects` (409).
