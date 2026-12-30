# Observation Log

The Observation Log (v1.3) is the **Log** step of the `Plan -> Observe -> Log -> Astrodex` loop: a
private, chronological record of what actually happened on a given night, and what was actually
captured.

It lives as the 2nd sub-tab of the **Astrodex** main tab, after Astrodex and before Your Sky,
Progress, Wishlist, Photo Map and Catalogue Collection. The **Plan** step itself sits in the
**SkyTonight** tab, after Comets, next to the tables you build a plan from (since v1.10).

---

## Table of Contents

1. [Concept](#concept)
2. [Import from Plan](#import-from-plan)
3. [Import from FITS files](#import-from-fits-files)
4. [Multi-night sessions](#multi-night-sessions)
5. [Attachments](#attachments)
6. [PDF export](#pdf-export)
7. [The one-directional Astrodex relationship](#the-one-directional-astrodex-relationship)
8. [Deletion and reference counting](#deletion-and-reference-counting)
9. [Data model](#data-model)
10. [Storage and write safety](#storage-and-write-safety)
11. [API endpoints](#api-endpoints)
12. [Out of scope for v1.3](#out-of-scope-for-v13)
13. [Related documentation](#related-documentation)

---

## Concept

| Question | Answered by |
|---|---|
| "What do I want to shoot tonight?" | **Plan My Night** (planned durations, timeline, per-combination) |
| "What did I actually do on the night of X?" | **Observation Log** (this feature) |
| "Everything I have ever captured, as a gallery" | **Astrodex** |

A **session** is a trip: location, equipment combination and free-text (trip-level) notes, plus one
or more **nights** - each with its own actual start/end times and sky conditions (SQM, seeing,
transparency, moon illumination) and its own notes. The common case is one night; a multi-night dark-sky
trip is just a session with more than one. Within the session, an ordered list of **entries** (one
per target) each records the real numbers - frame count, sub-exposure length, integration minutes, a
0-5 rating and per-target notes - and is attributed to whichever night it was captured on. An entry can
also optionally override the session's own equipment combination, for the common case of switching
telescopes/cameras partway through a night - see [Multi-night sessions](#multi-night-sessions).

Sessions are **permanently private**. There is no `private_mode` toggle and no cross-user merged
view: this is a personal logbook, not a second Astrodex. (The storage mechanics are copied from
`astrodex.py`; the sharing model deliberately is not.)

### Access rules

- `admin` and `user` can create, edit and delete their own sessions and entries.
- `read-only` users can view the Observation Log but cannot mutate anything (the two list/detail
  routes are `@login_required`; every mutating route is `@user_required`).
- A session is only ever visible to its owner - there is no admin-wide view.

---

## Import from Plan

`POST /api/observation-sessions/from-plan`, body `{combination_id, session_id?}`:

1. Loads the plan via `plan_my_night.get_plan_with_timeline()`.
2. **Both `'current'` and `'previous'` plans are importable.** A plan flips to `'previous'` the
   moment `night_end` passes - which is exactly when a user sits down to log what they captured.
   Importing is a read operation from the plan's perspective; only `'none'` (nothing to import) is
   refused with a 404.
3. **No target session** (`session_id` omitted): creates a new session, seeding its location and
   combination from the plan's frozen fields, with one night built from the plan's date and
   nautical-twilight window.
4. **Existing target session** (`session_id` given): finds-or-creates the night matching the plan's
   date within that session (`_find_or_create_night_for_date()`) - reusing an existing night of the
   same date refreshes its start/end from the plan rather than creating a duplicate, so importing
   "day 2" of a multi-night trip's plan just adds a second night to the ongoing session. A different
   date always appends a new night.
5. Every imported entry is attributed to that night. Re-import is **idempotent** at the entry level
   too: any plan entry whose id already appears as a `source_plan_entry_id` in the target session is
   skipped.

`plan_my_night.py` itself is unchanged - this is a new blueprint route only.

In the UI, Plan My Night gains a **"Log this session"** button rendered in its own row (gated only
on the plan having entries, independent of state - unlike the CSV/PDF export block, which is
`'current'`-only). The Observation Log list has an equivalent **"Import from Plan"** entry point,
shown only when at least one importable plan exists. When exactly one session created today already
came from the same plan, the user is offered a merge into it instead of a second session for the
same night.

---

## Import from FITS files

New in v1.10. **Import FITS files** in the Log toolbar fills the log from the files your capture
software or smart telescope wrote: targets, filters, frame counts, sub-exposures and times.

- **The pictures never leave your machine.** The browser reads only the header of each file (a few
  kilobytes, `static/js/fits_import.js`) and sends the server one short record per file: `OBJECT`,
  `DATE-OBS`, `DATE-LOC`, `EXPTIME`, `FILTER`, `IMAGETYP`, `TELESCOP`, `INSTRUME`, `EQMODE`,
  `STACKCNT`, `TOTALEXP`. The observing site (`SITELAT` / `SITELONG`, or `OBSGEO-B` / `OBSGEO-L`) is never
  sent: the browser compares it with your locations and picks the one within 2 km, else offers
  **Somewhere else** with the position filled in (sent only if you keep that choice and save).
- **On a computer** you pick a whole folder or drop files; **on a phone** you pick files one by one.
- **Grouping**: by night (local noon to noon), then by target, then by camera. Nights and times are
  read at the site when the files carry `DATE-LOC` next to `DATE-OBS` (N.I.N.A. writes both): a
  remote telescope keeps its own nights and hours, without its position being sent. Without
  `DATE-LOC`, the time zone of the chosen location is used, else the browser's. Dark, flat, bias and offset frames are left out.
- **Filters**: one breakdown row per filter and sub-exposure, so the integration stays exact. A
  group whose files carry no `FILTER` keeps plain totals, and so does a group with a frame whose
  sub-exposure is unknown (no frame is lost; the integration is then left unknown). Next to named
  filters, frames without `FILTER` form a **No filter** row.
- **Mosaics**: `M31 panel 2`, `M 31 - Panneau 3`, `NGC 7000_P4` count for one entry on the
  target; the entry notes the number of panels.
- **Stacked files** (Seestar, Dwarf): the unit frames are counted; a stacked file is used only
  when its group has no unit frame, and then the largest stack (they are cumulative), with its
  `STACKCNT` (or `NCOMBINE`) and `TOTALEXP`. A file that says it holds one frame (`NCOMBINE = 1`) is
  a unit frame.
- **Review before saving**: each group shows the target found in the catalogue (editable), the
  frames per filter, and the combination for its camera. Untick a group to leave it out.
- **A night already logged** at the same date and place (the same location, the same place name
  typed under **Somewhere else**, or no place for both) is completed, never duplicated: an entry
  on the same target gains the filters it lacked, and per filter the larger frame count wins, so
  importing the same folder twice changes nothing, even when a `FILTER` value was linked to an
  equipment filter in between. Totals typed by hand above what the files hold are left as they
  are. Frames of unknown sub-exposure cannot join an existing per-filter breakdown: the import
  says how many were left out. The other nights go into one new session, each night with the
  Moon illumination of its own date.
- **Filters of your equipment**: each `FILTER` value can be linked to one of your equipment
  filters (own or shared). A filter with the same name is proposed, else the only filter of the
  family the value names (`Ha` -> your one H-Alpha filter, by its type or a word of its name such
  as `Baader H-Alpha 7nm`; same for `OIII`, `SII`, `L`, `R`, `G`, `B`); with two candidates, nothing
  is proposed. A linked row takes the equipment filter's name, as a row typed by hand would.
- **Remembered choices**: the combination chosen for a camera is remembered per `TELESCOP` and
  `EQMODE` (the same Seestar can sit in an alt-az and an equatorial combination), the equipment
  filter per camera and `FILTER` value (the `LP` of a Seestar is its built-in filter, not the LP of
  another setup), and the target typed for an `OBJECT` the catalogue does not know. The review
  shows what came from memory. The combination and filter links appear as a **FITS n** badge on
  the equipment card, where they can be forgotten (see [EQUIPMENT.md](EQUIPMENT.md#fits-badge));
  a remembered target is replaced by typing another one at the next import.
- **Size of an import**: 20,000 files, 400 nights and 3,000 groups at most. A larger selection is refused
  as a whole and nothing is saved: import it in several parts, one year at a time for example.
- Imported entries are linked to their [imaging project](IMAGING_PROJECTS.md) and registered in
  the Astrodex exactly like entries added by hand.

Code: `backend/observation/fits_import.py` (grouping, merge, mappings) and the two import routes
of `backend/blueprints/observation_sessions.py`.

## Multi-night sessions

A session always has **at least one night** and can have more - a week at a dark site is one session,
not one per night, so the trip stays grouped and its total integration is one number.

- **Location is session-level** (fixed for the whole trip), not per-night - a deliberate
  simplification: relocating mid-trip means starting a new session.
- **Every entry records its own equipment** (`entry.combination_id`), frozen from the session's own
  default at add time and editable afterwards - the session-level `combination_id` stays the trip's
  "usual" equipment, while an individual entry's own field is what actually gets displayed and counted
  for that target, whether or not it was changed from the default.
- **The equipment is frozen when it is chosen** (`equipment_snapshot`, see
  [Equipment snapshot](#equipment-snapshot)): editing a telescope or camera afterwards never rewrites
  what the log says was used.
- **Everything that changes night to night lives on the night**: date, actual start/end, SQM, seeing,
  transparency, moon illumination, and a per-night notes field (weather, mishaps specific to that
  night). The session's own `notes` field stays trip-level (gear problems, overall impressions).
- **Every entry is attributed to a night** via `night_id`. The same target can appear on several
  different nights of the same trip as separate entries - nothing dedupes across nights, matching
  "log what actually happened," not "log each object once."
- **Moon illumination is computed automatically**, never typed in. Unlike seeing/transparency (a
  7Timer *forecast*, only available same-day), it is a pure ephemeris calculation
  (`astroweather/moon_planner.py`'s `moon_illumination_percent()` - the same engine behind the 7-night
  Moon Planner forecast, for consistency app-wide), so it works for any date including the past -
  recomputed server-side whenever a night's date changes.
- **A night can be added, edited or deleted** independently
  (`POST`/`PUT`/`DELETE /api/observation-sessions/<id>/nights[/<night_id>]`). Deleting a night is
  refused while it's the session's last remaining one, or while any entry still points at it - move or
  delete those entries first. This mirrors the app's established delete-guard convention (blocked
  while referenced) rather than leaving a dangling `night_id` behind.
- **Existing single-night sessions upgrade transparently.** A session written before this existed has
  no `nights` field; `load_user_sessions()` synthesizes one `nights[0]` from its old scalar
  `date`/`start_time`/`end_time`/`sqm`/`seeing`/`transparency` fields (and stamps every entry with that
  night's id) on read. This is lazy - nothing is rewritten in the database until the session is next saved for
  any reason - and idempotent, so there is no separate migration step to run.
- **Importing a Plan My Night plan reuses a night of the same date** within the target session rather
  than duplicating it - see [Import from Plan](#import-from-plan).

---

## Attachments

A session can hold generic files - guiding graphs, subframe logs, planning notes exported from
another tool - separate from the entry -> Astrodex picture link above: an attachment never lives in
Astrodex, and the actual keeper photo attached through `.../astrodex-picture` never lives here. Two
independent upload paths into two different places, on purpose.

- **Allowed types**: `jpg`, `jpeg`, `png`, `webp`, `pdf`, `txt`, `doc`, `docx` - extension-only
  validation via `secure_filename()`, the same allow-list mechanism as Astrodex's own image upload
  (just a different, wider set of extensions), without MIME sniffing. Image attachments
  (`jpg`/`jpeg`/`png`/`webp`) must also be real images (`400` otherwise) and lose their EXIF/GPS
  metadata on upload, like Astrodex pictures - see [Privacy & GDPR](PRIVACY.md#photo-metadata).
- **Size**: 100 MB per file (`413` past it), and the
  [picture size limits](ASTRODEX.md#picture-size-limits) of the Astrodex for images. A file appears
  once it is complete; an upload that fails leaves nothing behind.
- **Storage**: `data/observation_sessions/attachments/` (flat, mirroring `data/astrodex/images/`),
  filenames regenerated as `{user_id}_{uuid4()}.{ext}`, never the original name. The directory path is
  computed by `observation_sessions.attachments_dir()` - a function, not a module-level constant, so
  it re-reads `OBSERVATION_SESSIONS_DIR` on every call and stays correct for test fixtures (and any
  future runtime reconfiguration) that swap that directory out.
- **Upload is one combined step** (`POST .../attachments`, multipart), unlike Astrodex's own
  upload-then-attach split - an attachment only ever belongs to the one session it's uploaded to, so
  there's no reason to separate "store the file" from "record it."
- **Download is ownership-checked**, not just login-checked: `GET /api/observation-sessions/
  attachments/<filename>` verifies the filename appears in one of the *caller's own* sessions before
  serving it (sessions are never shared, so this is simpler than Astrodex's own private/shared-mode
  check on `can_user_view_image()`). An unrecognized filename and someone else's real file both get
  the same 403, so the response never confirms whether a given filename exists. The response's
  `Content-Disposition` filename is `display_name` or else `original_name`, always with the extension of
  the stored file - never the on-disk `{uuid}.{ext}` storage name, which is what
  a browser would otherwise suggest since it's the last path segment of the URL.
- **Type**: a file is served under the type of its stored extension, whatever its name or the type the
  browser sent. Images, PDF and text open in a tab; `doc` and `docx` are downloaded.
- **Renaming** (`PUT /api/observation-sessions/<session_id>/attachments/<attachment_id>`, `{"name":
  "..."}`) only ever writes `display_name`. It never touches `filename` or `original_name`, so the file
  on disk and its storage key are untouched - purely a cosmetic label plus the download filename above.
  An empty/blank name clears `display_name` back to `null`, reverting the UI to `original_name`.
- **Deleting a session deletes its attachment files too** - unlike the entry -> Astrodex link (a soft
  reference into a *different* feature's data, deliberately left untouched on delete), an attachment
  file is owned entirely by its session, so `delete_session()` removes them from disk before removing
  the session record. A missing file on disk (already cleaned up by other means) doesn't block the
  deletion - only logged.
- **Covered by the admin backup ZIP**: `observation_sessions/attachments/` is one of the binary
  folders of `utils/backup_archive.py`, restored with the sessions themselves.

---

## PDF export

Two routes, both built on the same page-rendering code
(`backend/observation/observation_sessions.py`'s `_render_session_section()`), styled to match
Plan My Night's own PDF export (same header/footer bar, palette and A4 layout):

| Method | Path | Produces |
|---|---|---|
| `GET` | `/api/observation-sessions/<session_id>/export.pdf` | One session |
| `GET` | `/api/observation-sessions/export.pdf` | Every own session in an optional date range |

**Per-session PDF** - a button on the session detail view. First page: a common-information card,
then the logged targets. The card's shape depends on the session:

- **Single night** (still the overwhelmingly common case): unchanged from the original layout - date,
  location, equipment, start/end time, SQM, seeing, transparency, trip notes, plus a one-line summary
  (target count, average rating). Targets follow as a flat list.
- **Multiple nights**: a shorter card with only location, equipment, total integration (across every
  night) and night count, plus trip notes. Targets are grouped: each night that has at least one
  logged target gets its own compact sub-header (date, start/end, SQM, seeing, transparency, moon
  illumination, that night's own notes) immediately before its targets; an entry whose `night_id`
  doesn't resolve to any of the session's nights falls back to a final "Other" group rather than
  being silently dropped. Long nights/target lists paginate onto further pages exactly like the
  single-night list always did, without repeating a night's sub-header on the continuation page.

Every target row shows its attached Astrodex photo when it has one (a neutral "No photo" placeholder
otherwise) alongside its identity, capture numbers (frames, sub-exposure, integration) and notes -
this part is unchanged by the multi-night breakdown.

**Global PDF** - a button on the session list, shown only once at least one session exists (nothing
to configure otherwise). It opens a modal asking for a date range - prefilled with the earliest and
latest night dates across all of the user's sessions, so the untouched default is "every session" -
and a sort order (`asc`/oldest-first is the default, `desc` available). The resulting PDF is: a cover
page (title, date range or "All sessions", generation timestamp, and aggregate stats -
sessions/targets/integration/average rating), a summary table (one row per session: date **range**
for a multi-night session or a single date otherwise, location, equipment, target count, integration,
rating), then every session in the range rendered exactly like the per-session export, in the
requested order.

Both routes are `@login_required` (read action, no `@user_required` gate) and only ever operate on
the caller's own sessions. `from_date`/`to_date` match a session when **any** of its nights falls in
range (inclusive, string comparison against `YYYY-MM-DD`) - a multi-night trip straddling a filter
boundary still matches, and every one of its nights still renders regardless of which of them
individually fell inside the window. An empty range means every session. `lang` (or
`Accept-Language`) selects the PDF's own translated labels, independently of the query's paging.

An entry's photo is resolved by the blueprint layer (`_resolve_entry_image_path()`), never by the
storage module - `observation/observation_sessions.py` never imports `astrodex` (see its module
docstring), so the PDF generators receive a pre-built `{entry_id: absolute_file_path}` map instead of
resolving Astrodex links themselves. A picture whose file has since been deleted, or whose linked
Astrodex item/picture no longer resolves, degrades to the "No photo" placeholder rather than failing
the export.

---

## The one-directional Astrodex relationship

This is the decision most likely to be re-litigated later, so it is stated explicitly.

**A session entry is its own record.** It is the source of truth for "what happened this session",
independent of whether the target was ever processed into a keeper image. It is *not* a view onto an
Astrodex picture, and the two are never kept in sync.

Two distinct links exist, with deliberately different triggers:

### 1. Astrodex *item* registration is automatic

The moment an entry gets real capture evidence - `frame_count > 0`, or a picture attached - the
matching Astrodex item is found-or-created silently in the background (same dedup rules as Plan My
Night's existing `add-to-astrodex`), and its id is stored on the entry as `astrodex_item_id`.

There is no button for this. "Catch them all" is a keypoint of the app, and a manual push button
could simply be forgotten, silently defeating it. Auto-linking the *item* costs nothing (no picture
required - it is purely a catalogue-membership fact).

**It is never auto-reversed.** Editing `frame_count` back down to 0 leaves `astrodex_item_id` in
place. Once catalogued, always catalogued; removing an Astrodex item stays a deliberate, guarded
user action and no automated process undoes it.

### 2. Attaching the actual picture stays manual

Processing and stacking genuinely happen days after the session, so the photo is attached separately
via `POST /api/observation-sessions/<id>/entries/<id>/astrodex-picture`. (Astrodex picture location
was made editable rather than frozen for exactly this reason.) The picture takes the figures, the
equipment and the location of the entry, but not its notes: the log is private while an Astrodex may be
shared. Notes for the picture are written on the picture.

**No picture ever lives in Observation Log storage.** The only place an image file is uploaded is
the existing, unchanged `POST /api/astrodex/upload` route, which writes straight into Astrodex's own
image directory; the attach route then calls `add_picture_to_item()` and stores the resulting
`astrodex_picture_id` on the entry.

### Both links are one-shot, never a sync

Editing the entry afterwards does **not** update the linked Astrodex item/picture, and vice versa -
mirroring Plan My Night's existing one-shot copy behavior. If the linked item or picture is later
deleted through Astrodex's own UI, the entry's pointer simply stops resolving; nothing is repaired
or cascaded, and no reverse delete-guard is added to `astrodex.py`.

### The reverse link is display-only

The forward link (entry -> item/picture) is the only thing ever stored. Astrodex's own item/picture
detail views additionally show a **read-only "Logged on \<date\>" backlink** back to the session that
produced them, computed on every `GET /api/astrodex` request via
`observation_sessions.build_astrodex_session_backlink_index()` (a one-pass reverse scan of the
caller's own sessions, keyed by `astrodex_item_id`/`astrodex_picture_id`). This is purely a
navigation convenience - nothing is written back to either side, and it never crosses users (sessions
are private, so the scan only ever covers the requesting user's own sessions, regardless of whether
the item view itself is a merged multi-owner one).

### Consequence for v1.5 Session Analytics

Aggregation ("total integration hours", "objects captured") should read from Observation Log
sessions/entries as the **primary** source, not from Astrodex pictures. Astrodex's
`frames` / `exposition_time` / `integration_minutes` (v1.3+: validated numeric fields, mirroring
this module's own trio - see `docs/ASTRODEX.md`) are a *per-photo* record and may not cover every
entry (attaching a picture is a manual, optional step), whereas an entry's own
`frame_count` / `sub_exposure_seconds` / `integration_minutes` are set for every logged target.
Pre-v1.3 pictures may also still carry a legacy free-text `exposition_time` value that predates the
numeric field. Cross-reference Astrodex only for gallery/photo display.

---

## Deletion and reference counting

| Deleted object | Effect on sessions |
|---|---|
| **Equipment combination** | **Blocked** while any session (any user) references it - either as its own `combination_id` or as any entry's per-target override - `delete_combination()` returns `in_use_by_session`, joining the existing `in_use_by_picture` / `in_use_by_plan` guards |
| **Location preset** | **Never cascaded, never orphan-flagged.** `GET /api/locations/<id>/references` reports the count under `observation_sessions` for information only |
| **Astrodex item / picture** | Nothing happens to the session. The entry's pointer just stops resolving |
| **Night** | **Blocked** while it's the session's last remaining night, or while any entry still references it via `night_id` - move or delete those entries first (see [Multi-night sessions](#multi-night-sessions)) |
| **Session** | Its nights and entries go with it. Any Astrodex item or picture it linked to is left completely untouched |

The location choice is deliberate: a session, like an Astrodex picture, is a **historical record** -
its frozen `location_name` snapshot stays valid as display-only history. That is different from a
Plan My Night plan, which is an *active* object that needs a live location to keep computing
altitude data against, and is therefore cascade-deleted.

The reference counts (`count_sessions_for_combination`, `count_sessions_for_location`) are one
indexed SQL query each across every user's sessions (`db/queries.py`), like
`count_pictures_for_combination` / `count_plans_for_combination`.

`count_sessions_for_combination` counts a session once whether the match is its own session-level
`combination_id`, any entry's own per-target `combination_id` override, or both - a single session can
reference more than one combination across its different targets. An entry's separate
`combination_used_components` field is unrelated: it's a checklist of which parts of whichever
combination is *effective* for that entry (its own override, or the session's) were actually used.

---

## Data model

### Equipment snapshot

`equipment/equipment_snapshot.py` copies a combination's components at the moment it is chosen for a
session (create, edit, import from a plan) or for an entry:

| Key | Content |
|---|---|
| `captured_at` | When the snapshot was taken |
| `combination_name` | The combination's name |
| `telescope` | `name`, `aperture_mm`, `focal_length_mm`, `reducer_barlow_factor`, `effective_focal_length_mm`, `effective_focal_ratio`; `null` for a camera with a lens |
| `lens` | `focal_length_mm`, `focal_ratio` of a camera-only combination, else `null` |
| `camera` | `name`, `pixel_size_um`, `sensor_width_mm`, `sensor_height_mm`, `resolution_width_px`, `resolution_height_px`; `null` for a visual combination |
| `mount` | `name`, or `null` |
| `filters` | Filter names |
| `image_scale_arcsec_per_px`, `fov_h_deg`, `fov_v_deg` | Derived from the above, `null` when a figure is missing |

Rules:

- The snapshot (and `combination_name`) is kept while the record points to the same combination:
  re-saving a session or entry with the same `combination_id` keeps them, even if the equipment was
  edited in between. Choosing another combination takes a new snapshot; clearing it removes it.
- Only the server builds a snapshot; one sent by the client is ignored.
- A component the user can no longer reach (deleted, no longer shared) is left out rather than guessed.
- Sessions logged before snapshots existed are not backfilled: today's equipment would not tell what
  was used then. They keep showing the combination's current name, as before.
- The session card shows the recorded equipment in one line (optics, camera, image scale, field,
  mount, filters); each target's equipment badge shows the same line on hover.

### Session object

| Field | Type | Notes |
|---|---|---|
| `id` | str (uuid4) | |
| `location_id` | str \| null | Access-checked location preset id, resolved server-side |
| `location_name` | str \| null | Frozen snapshot: preset name, or a free-text "somewhere else" label |
| `location_latitude` / `location_longitude` / `location_elevation` | float \| null | Same 3-state preset/custom/none pattern as an Astrodex picture's location |
| `combination_id` | str \| null | Owned or shared equipment combination, access-checked server-side |
| `combination_name` | str \| null | Frozen snapshot |
| `equipment_snapshot` | dict \| null | The combination's components as they were when it was chosen, built server-side (see [Equipment snapshot](#equipment-snapshot)). `null` without a combination, or for a session logged before snapshots existed |
| `notes` | str | Trip-level notes (gear problems, overall impressions) - distinct from each night's own `notes` |
| `nights` | list[night] | See below. **Never empty** - a session always has at least one. Storage order is insertion order; sort/display always go through the earliest-date-first helpers (`_sorted_nights()`, `_primary_night()`, `session_date_range()`) rather than assuming list order is chronological |
| `entries` | list[entry] | See below. List order is entry order; there is no explicit position field (same convention as Plan My Night) |
| `imported_from_plan_combination_id` | str \| null | Provenance marker set by "Import from Plan" (`'default'` for the no-combination plan). Never re-resolved live |
| `created_at` / `updated_at` | iso8601 str | |

A session's "date" for sorting, filtering and display purposes is always **derived**, never stored:
the earliest night's date (`session_date_range(session)[0]`) for a single value, or the full
`[earliest, latest]` range where a range makes sense (list card, PDF summary table).

### Night object

| Field | Type | Notes |
|---|---|---|
| `id` | str (uuid4) | |
| `date` | str `YYYY-MM-DD` | Usually in the past (sessions are logged the morning after). **Required** - a night can never be undated, mirroring the pre-v1.3.1 session-level rule this replaced |
| `start_time` / `end_time` | str (iso8601) \| null | *Actual* observing start/end - distinct from Plan My Night's *planned* `night_start`/`night_end` |
| `sqm` | float \| null | Measured/estimated sky quality; pre-filled from the location preset's own `sqm` when the night is created and the user can use that preset, always editable |
| `seeing` | int 1-8 \| null | Same scale as `astroweather/seeing_forecast_7timer.py`'s `SEEING_SCALE` (1 = best ... 8 = worst) |
| `transparency` | int 1-8 \| null | Same scale as `TRANSPARENCY_SCALE` in `astroweather/seeing_forecast_7timer.py` (1 = worst ... 8 = best; 7Timer's raw value is flipped on reception, see [WEATHER.md](WEATHER.md#transparency-scale-7timer)) |
| `moon_illumination_percent` | float 0-100 \| null | **Server-computed**, never client-supplied - see [Multi-night sessions](#multi-night-sessions) |
| `notes` | str | This night's own notes (weather, mishaps specific to it) |
| `created_at` / `updated_at` | iso8601 str | |

### Entry object (one per target)

| Field | Type | Notes |
|---|---|---|
| `id` | str (uuid4) | |
| `night_id` | str \| null | Which of the session's nights this entry belongs to. Defaults to the most recently added night when the client doesn't specify one; validated server-side to resolve within the same session |
| `name`, `catalogue`, `type`, `constellation`, `ra`, `dec`, `mag`, `size` | mirrors Plan My Night's `_build_target_payload()` | **Frozen snapshot at add time** - never re-resolved live against SkyTonight |
| `catalogue_group_id`, `catalogue_aliases` | str / dict | Cross-catalogue identity (dedup + alias display), same purpose as in Plan My Night entries |
| `alttime_file` | str \| null | Key (not the embedded series) for the `GET /api/skytonight/alttime/<id>?location_id=` popup chart, exactly like Plan My Night. The underlying JSON is recalculated for "tonight" on every SkyTonight run and old files are purged, so the frontend only shows the chart button while `now` is within *this entry's own night's* `start_time`/`end_time` window - past that, the file no longer represents the logged observation |
| `source_plan_entry_id` | str \| null | Set only on Import from Plan; makes re-import idempotent |
| `planned_minutes` | float \| null | Frozen snapshot of the plan target's scheduled duration, carried straight from Plan My Night's own `planned_minutes` on import; `null` for a manually-added entry with no plan origin. Shown next to `integration_minutes` so what was scheduled can be compared against what was actually captured - never recomputed or reconciled server-side |
| `frame_count` | int \| null | |
| `sub_exposure_seconds` | float \| null | Optional; when present alongside `frame_count`, the frontend auto-computes `integration_minutes` as a convenience. Never recomputed server-side, except from a `filter_breakdown` |
| `integration_minutes` | float \| null | The one guaranteed-summable value for future aggregation, regardless of whether sub-exposure length was tracked |
| `filter_breakdown` | list | Optional per-filter detail (v1.10), one row per filter, stored in the `observation_entry_filters` table: `{id, filter, filter_id, frame_count, sub_exposure_seconds}`. `filter` is the name shown everywhere, frozen when the row is saved (at most 64 characters, e.g. `Ha`); `filter_id` optionally links the row to one of the user's equipment filters, own or shared (checked server-side like the entry's combination: an unknown id is dropped, and a known one sent without a name takes the filter's name). Deleting or renaming that filter later never changes the row. `frame_count` is an integer of at least 1, `sub_exposure_seconds` a positive number; at most 20 rows, an incomplete row is dropped, and a row keeps the `id` it is sent back with. Empty (`[]`, or absent on an entry logged before v1.10) means no breakdown. When it holds rows, the server derives `frame_count` (sum), `integration_minutes` (sum of frames x sub-exposure, 2 decimals) and `sub_exposure_seconds` (the common value, `null` when the rows differ) from it, overriding the values sent |
| `rating` | float \| null | 0-5 in 0.5 steps - the same widget and validation contract as Astrodex picture ratings (a deliberate correction of the roadmap's "1-5", so the app has exactly one rating convention) |
| `notes` | str | Per-target notes |
| `combination_id` | str \| null | The equipment actually used for this one target (e.g. switched telescopes mid-session). Resolved/access-checked server-side exactly like the session's own field. The Observation Log UI pre-selects and freezes the session's own combination as this value at add time - never a live reference - so editing the session's default equipment afterwards never silently reshapes an already-logged target's equipment history; `null` is only the fallback for entries added directly through the API without one, or logged before this field existed, and is displayed as "whatever the session's own equipment currently is" |
| `combination_name` | str \| null | Frozen snapshot of `combination_id`'s name at the time it was set |
| `equipment_snapshot` | dict \| null | Same as the session's, for this entry's own `combination_id` |
| `combination_used_components` | dict \| null | Optional checklist of which parts of the *effective* combination were used (the entry's own override if it has one, else the session's) - e.g. a filter swapped mid-session. Same shape as Astrodex's picture field; `null` means "everything in the effective combination" |
| `project_id` | str \| null | The [imaging project](IMAGING_PROJECTS.md) the entry counts towards (v1.10). Without one in the add request, the server links the entry to the newest project in progress on the same target (a project in preparation when none is in progress); `null` sent explicitly means none. An id must be one of the user's own projects. Deleting the project sets it back to `null` |
| `astrodex_item_id` | str \| null | **Auto-populated** on first capture evidence; never auto-cleared (see above) |
| `astrodex_picture_id` | str \| null | Set only by the manual attach-picture action; `null` is the normal state for an entry with no keeper image yet |
| `created_at` / `updated_at` | iso8601 str | |

Only the "what actually happened" fields (`night_id`, `frame_count`, `sub_exposure_seconds`,
`integration_minutes`, `filter_breakdown`, `rating`, `notes`, `combination_id`, `combination_name`,
`combination_used_components`, `project_id`) are writable through the update route - `night_id` is reassignable both
when adding an entry and afterwards (unlike the frozen identity fields), so a target logged under the
wrong night can be moved. The target identity snapshot is frozen, and the two `astrodex_*` pointers are
set through `link_entry_to_astrodex()` rather than by a client payload.

A figure outside what a night allows (above 1,000,000 frames, 86,400 seconds per frame or 1,000,000
minutes) is dropped on save and counts for nothing when it is already stored: these minutes are added
up in Your Sky, My Progress and the Community.

### Attachment object

| Field | Type | Notes |
|---|---|---|
| `id` | str (uuid4) | |
| `filename` | str | The regenerated on-disk name (`{user_id}_{uuid4()}.{ext}`) - never the original, mirroring Astrodex's own upload convention |
| `original_name` | str | The filename as the user's browser sent it, at most 200 characters, extension kept |
| `content_type` | str | MIME type of the extension, used only to pick a display icon (on older attachments, the type the browser sent) |
| `display_name` | str or null | Optional user-set custom name, shown in the UI (and used as the download filename) in place of `original_name` when set. `null` by default - upload never sets it, only the rename route does |
| `uploaded_at` | iso8601 str | |

Attachments are **session-level**, not per-night or per-entry - a guiding graph or a subframe log
belongs to the whole night's session, not one specific target. See [Attachments](#attachments).

---

## Storage and write safety

Mechanically identical to `backend/observation/astrodex.py`:

- Database tables `observation_sessions`, `observation_nights`, `observation_entries`,
  `observation_entry_filters` (an entry's per-filter rows) and `observation_attachments`, one row per object (`observation_sessions/<user_id>_sessions.json`
  inside a backup ZIP).
- Attachment files: `data/observation_sessions/attachments/` (flat, mirroring `data/astrodex/images/`)
  - see [Attachments](#attachments).
- Document shape: `{user_id, username, created_at, updated_at, sessions: [...]}`.
- `load_user_sessions()` never raises to the caller: an unreadable or malformed stored value yields
  an empty payload (replaced on the next save).
- `save_user_sessions()` stamps `updated_at`, runs `validate_sessions_data()` (root is a dict, has
  `username`, has a list `sessions`; each session has `id` and a non-empty `nights` list, each night
  has `id` and `date`; any entry's `night_id`, if set, must resolve within that session's own nights)
  and writes the user's rows in one transaction - nothing is stored when validation fails.
- The observation log and its attachments are included in the admin backup ZIP
  (`GET /api/backup/download`) and restored by `POST /api/backup/restore`.

`backend/observation/observation_sessions.py` never imports `astrodex` or `plan_my_night` at module
scope - resolving an entry to an Astrodex item is the blueprint layer's job.

---

## API endpoints

All routes are self-scoped to the caller. Mutating routes return
`{"status": "success", "data": ...}` on success and `{"error": "..."}` with the matching HTTP status
on failure.

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/observation-sessions` | login | List own sessions (newest date first) + `stats` |
| `GET` | `/api/observation-sessions/<session_id>` | login | One session with nights + entries (bare object; 404 if not owned) |
| `POST` | `/api/observation-sessions` | user | Create a session manually (201). Body's `date`/`start_time`/`end_time`/`sqm`/`seeing`/`transparency` seed its first night |
| `PUT` | `/api/observation-sessions/<session_id>` | user | Update trip-level fields only (location, equipment, notes) - a night's own fields go through the routes below |
| `DELETE` | `/api/observation-sessions/<session_id>` | user | Delete session + all nights/entries (Astrodex untouched) |
| `POST` | `/api/observation-sessions/from-plan` | user | Seed/merge a session from a Plan My Night plan; reuses an existing night of the same date or appends a new one |
| `POST` | `/api/observation-sessions/import/preview` | user | Group FITS header records (`frames`, at most 20,000) into a reviewable import: nights, targets, filters, suggested combination, nights and entries an import would complete; `location_id` / `location_name` and the browser `timezone`. `400` with `too_many_files` or `import_too_large` beyond the [size of an import](#import-from-fits-files) |
| `POST` | `/api/observation-sessions/import` | user | Apply a reviewed import (201): `nights` with each group's `target_name`, `combination_id`, `include`, plus the session location fields. Returns `session_ids`, `created_entries`, `updated_entries`; `400` with `import_too_large` beyond the same limits |
| `GET` | `/api/fits-mappings` | login | Cameras, filters and names remembered by the FITS import |
| `DELETE` | `/api/fits-mappings/<kind>/<mapping_id>` | user | Forget one (`kind` = `equipment`, `filters` or `objects`) |
| `POST` | `/api/observation-sessions/<session_id>/nights` | user | Add another night (201). `date` required; `moon_illumination_percent` always server-computed |
| `PUT` | `/api/observation-sessions/<session_id>/nights/<night_id>` | user | Update one night's conditions/notes |
| `DELETE` | `/api/observation-sessions/<session_id>/nights/<night_id>` | user | Refused (400) while it's the session's last remaining night, or while any entry still points at it |
| `POST` | `/api/observation-sessions/<session_id>/entries` | user | Add one entry. **Side effect**: auto-links the Astrodex item when `frame_count > 0`. `night_id` optional - defaults to the most recently added night |
| `PUT` | `/api/observation-sessions/<session_id>/entries/<entry_id>` | user | Update one entry. **Side effect**: same auto-link whenever `frame_count` newly becomes `> 0` |
| `DELETE` | `/api/observation-sessions/<session_id>/entries/<entry_id>` | user | Remove one entry (linked Astrodex item/picture kept) |
| `POST` | `/api/observation-sessions/<session_id>/entries/<entry_id>/astrodex-picture` | user | Manual attach-picture action; body `{filename}` plus optional metadata overrides |
| `POST` | `/api/observation-sessions/<session_id>/attachments` | user | Upload + record a session attachment in one step (201); multipart `file` field |
| `GET` | `/api/observation-sessions/attachments/<filename>` | login | Serve an attachment file - ownership-checked, not just login-checked |
| `PUT` | `/api/observation-sessions/<session_id>/attachments/<attachment_id>` | user | Rename an attachment (`{"name": "..."}`, sets `display_name` only) |
| `DELETE` | `/api/observation-sessions/<session_id>/attachments/<attachment_id>` | user | Remove the attachment record and its file |
| `GET` | `/api/observation-sessions/<session_id>/export.pdf` | login | One session as a PDF (see [PDF export](#pdf-export)) |
| `GET` | `/api/observation-sessions/export.pdf` | login | Every own session in an optional `from_date` / `to_date` range, as a PDF |

`GET /api/observation-sessions` also returns a deliberately minimal `stats` block -
`{total_sessions, total_entries, total_integration_minutes, average_rating}` (`average_rating` is
`None` until at least one entry has been rated). Full analytics is v1.5 Session Analytics' job, not
this feature's.

---

## Out of scope for v1.3

- ~~**Per-filter sub-exposure breakdown**~~ - shipped in v1.10 as the entry's optional
  `filter_breakdown` (see [Entry object](#entry-object-one-per-target)).
- **Session sharing / multi-user visibility.** Sessions are always private; there is no
  `private_mode` toggle and no merged view.
- **Full analytics** (integration hours over time, equipment usage breakdowns, sky-coverage maps) -
  shipped in v1.5 Session Analytics, built on this module; see
  [SESSION_ANALYTICS.md](SESSION_ANALYTICS.md).

---

## Related documentation

- [SESSION_ANALYTICS.md](SESSION_ANALYTICS.md) - the v1.5 aggregations built on this log
- [PLAN_MY_NIGHT.md](PLAN_MY_NIGHT.md) - the plan this log imports from
- [EQUIPMENT.md](EQUIPMENT.md) - combination deletion guards
- [LOCATIONS.md](LOCATIONS.md) - preset deletion workflow
- [API_ENDPOINTS.md](API_ENDPOINTS.md) - full endpoint inventory
