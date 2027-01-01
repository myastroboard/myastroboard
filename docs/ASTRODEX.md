# Astrodex

Astrodex is your personal astrophotography logbook - a Pokédex-style catalogue of every deep-sky object you have imaged.

---

## Where to find it

**Astrodex tab -> Astrodex sub-tab**

---

## Concepts

### Items and pictures

Each item represents **one target object** (a galaxy, nebula, cluster...). An item can have **multiple pictures** attached - one per session or per processing attempt.

Items are **per-user**: each account has its own private collection (database tables `astrodex_items` and `astrodex_pictures`, one row per item and per picture). Items from different users sharing the same target are merged into a combined view when browsing.

### Catalogue integration

When you add an item by name, Astrodex looks up the name in the SkyTonight catalogue alias table (`observation/catalogue_aliases.py`) to find the canonical identifier. This allows adding "M31", "Andromeda Galaxy", "NGC 224", or "Andromeda" - and they all resolve to the same record, preventing duplicates.

The **check duplicate** endpoint (`GET /api/astrodex/check/<name>`) lets the UI warn before adding a name that already exists.

For names the local SkyTonight dataset doesn't know (mostly stars, e.g. "Vega", "HIP 91262"), `GET /api/astrodex/catalogue-lookup` falls back to a SIMBAD TAP query (CDS first, then its IDIA and CfA Harvard mirrors - `object_info.SIMBAD_TAP_ENDPOINTS` - each backed off for a few minutes after a failure). The resolved name prefers SIMBAD's `NAME ...` proper name when the object has one (surfaced as `CommonName`, e.g. "Vega" rather than the obscure Flamsteed designation "* 3 Lyr"), then a Bayer-style designation ("* alf Lyr") over a bare Flamsteed number, then catalogue numbers (HD/HIP/SAO/TYC). The full set of resolved alternate names is captured client-side and submitted as `external_aliases` when the item is created, so the item detail popup's "Catalogue names" section - otherwise sourced live from the DSO dataset via `catalogue_aliases` and empty for any star - has something to show (see `enrich_item_with_catalogue_aliases()`).

---

## Features

### Browsing

The Astrodex grid shows all your objects with cover picture thumbnails. Items without pictures use a default placeholder image. Sort by name, type, date added or photo count, ascending or descending. Name and type sorts are numeric-aware, so catalogue identifiers order the way they read (`M 3` before `M 31` before `M 100`, not as plain strings).

**Constellation filter**: Objects are grouped by constellation, from the list of the 88 IAU constellations in `utils/constellation_names.py`, which also expands abbreviations to full names. You can filter to show only objects in a specific constellation.

**Type filter**: Filter by object type (Galaxy, Nebula, Cluster...).

### Adding objects

Three ways to add an object:

1. **From SkyTonight**: Every target in the SkyTonight report tables has an "Add to Astrodex" button. The name, catalogue, and type are pre-filled.
2. **From Plan My Night**: A "Add to Astrodex" button is available for each target in the plan.
3. **Manually**: Use the "+" button in the Astrodex tab to add any object by name.

### Editing objects

The object editor allows updating:
- Name and catalogue reference
- Object type and constellation
- Notes

### Managing pictures

- Upload pictures with drag-and-drop or file picker.
- On upload, EXIF/XMP/IPTC metadata (GPS position, camera serial numbers...) is stripped without
  re-encoding the pixels; the file must be a real JPEG, PNG, WebP or GIF, otherwise the upload is
  rejected with `400`. See [Privacy & GDPR](PRIVACY.md#photo-metadata).
- A file may be 100 MB, and the picture as large as the server can show: see
  [Picture size limits](#picture-size-limits).
- Reorder pictures; set one as the main (cover) picture.
- Delete individual pictures.
- Keep a picture off your [public page](PUBLIC_PAGE.md), if you opened one: a box in the add and edit
  forms, or the globe button of the picture. Without an open page, none of this is there.
- Pages that show many pictures at once (the Astrodex grid, the Community feed, montages) ask for a
  WebP preview (`?size=thumb`, 400 px, or `?size=medium`, 1080 px on the long side); the original file
  is served otherwise, at full resolution.
- Rate your own photos 0-5 stars (half-star steps) - lets you see which equipment combination
  produces your best results (average rating shown on the combination's card in the Equipment tab).
- Add/edit picture modal is organized into four sections: File, Date & Location, Equipment, and
  Photo information.

### Picture size limits

Showing a picture takes memory for each of its pixels, whatever the size of the file, and the amount
depends on the format. The server gives its pictures 450 MB in each worker process, enough on the
smallest supported host (1 GB), and refuses an upload it could never show (`413`; the page says why):

| Format | Largest picture |
|---|---|
| JPEG, standard | 178 megapixels |
| JPEG, progressive | 70 to 140 megapixels, depending on its colour sampling |
| PNG | 110 megapixels |
| WebP | 28 megapixels |

For a large mosaic, **save it as a standard JPEG** (untick "progressive" in the export dialog): the
server reads that format directly at a reduced size. No side may be longer than 65,535 pixels.

A picture stored before these limits existed stays as it is: it is shown and downloaded whole, without
a preview, and is left out of the PDF export, Astrodex Stream and MQTT. The same rules apply to the
images attached to an observation session, to profile pictures (8 MB) and to what MyAstroShine sends
back. For developers: every picture is opened by `backend/utils/image_decode.py`, never with
`Image.open` directly, and every upload is written by `backend/utils/uploads.py`.

### Re-processing with MyAstroShine

When the [MyAstroShine integration](MYASTROSHINE.md) is configured and enabled, each of your own
photos gets a <i class="bi bi-stars"></i> **Send to MyAstroShine** action. It opens MyAstroShine in
a new tab with an edit session pre-loaded from the photo and its metadata; when you send the result
back, a **new picture is added to the same object** (never a replacement), carrying the source
photo's metadata snapshot plus the immutable `enhanced_*` provenance fields. The Edit Photo modal
of an enhanced picture shows a discreet "Re-processed with MyAstroShine" note with a *view settings*
disclosure.

### Catalogue lookup

`GET /api/astrodex/catalogue-lookup?name=<name>` looks the name up in the SkyTonight target catalogue, then in SIMBAD (see [Catalogue integration](#catalogue-integration)), and returns the preferred name, object type, constellation and catalogue names (`source`: `local` or `simbad`). This auto-fills the form when adding a new item.

### Constellation list

`GET /api/astrodex/constellations` returns the names of the 88 IAU constellations (`utils/constellation_names.py`), used to build the constellation dropdowns.

### Photo Map

**Astrodex tab -> Photo Map sub-tab**

Shows every geotagged picture (one with `latitude`/`longitude` set via a location preset or manually-typed custom coordinates in the Add/Edit Picture modal) on a world map, with marker clustering: bubbles show a photo count and separate into individual pins as you zoom the map in, mirroring the Apple/Google Photos map view. Clicking a bubble opens the existing photo slideshow directly for every photo in that cluster; clicking a single pin opens the slideshow for that one photo.

This does **not** perform any EXIF GPS extraction - it only visualizes coordinates a user already entered manually. It is powered by a dedicated, lightweight endpoint:

`GET /api/astrodex/map` returns a flat list of geotagged pictures across all visible users, gated by its own **`config['astrodex']['map_private']`** flag (**App settings -> Identity & sharing** -> Astrodex and Community -> "Photo map private"; on by default for new installs, off for installs whose configuration predates the setting) - deliberately **independent** from the general `config['astrodex']['private']` sharing flag used by `/api/astrodex`. When `map_private` is off, every shared user's pictures appear on the map with their real coordinates, even though `/api/astrodex` itself always strips other users' exact coordinates for privacy in its own merged view. This app targets small trusted deployments (family/astro-club), so the map keeps its own, separately-labeled switch rather than being tied to the general sharing toggle; since real-world photo locations are often the observer's home, new installs start with it private.

---

## Catalogue Collection

**Astrodex tab -> Catalogue Collection sub-tab**

The Pokédex view. Pick a catalogue and see **every** object in it as a small card, whether
you have imaged it or not - captured objects in full colour with your own cover photo,
everything else greyed out with a sky-survey preview. Cards are display-only: nothing here
adds, edits or deletes anything, it only reflects state already owned by the Astrodex and
the SkyTonight catalogue.

### What you can browse

Every deep-sky catalogue of the SkyTonight dataset, plus a **Solar System** pseudo-catalogue:

| Group | Contents |
|-------|----------|
| Solar System | The 8 planets, the Moon and the Sun. The Sun is a synthetic entry - SkyTonight tracks it as the source of twilight, never as a target - and the whole group is unrelated to the `bodies` results table. |
| Human-scale catalogues | Messier, Caldwell, Famous objects (`CommonName`), Herschel 400, Pensack 500, Gary Imm, Arp, LBN, Sharpless, Barnard, vdB, Abell PNe |
| Reference catalogues | Abell galaxy clusters (~2 700), NGC (~13 300), IC (~5 500) |

Comets are deliberately absent: they are transient visitors, not a fixed set to complete.

The picker shows a captured count per catalogue (`Messier (12/109)`), and a progress bar
sits above the grid. An object present in several catalogues - M 31 is also NGC 224 - counts
as captured in each of them.

Each card shows its catalogue identifier, name, type, constellation, difficulty badge and
magnitude.

### Card images

| Situation | Image |
|-----------|-------|
| Captured, has pictures | The item's main (cover) picture, full colour |
| Captured, no pictures yet | The DSS2 preview, full colour |
| Not captured, deep-sky object | The DSS2 preview, greyscaled and dimmed |
| Not captured, solar-system body | Bundled artwork under `static/img/bodies/` - planets have no fixed coordinates, so no sky survey can supply their picture |

DSS2 previews reuse the existing `GET /api/object-image/<filename>` proxy, which fetches
from CDS hips2fits once (or, when CDS is down, renders it from a mirror of the DSS2 HiPS - see
[SKYTONIGHT.md](SKYTONIGHT.md#sky-image)) and caches the JPEG in `data/cache/object_images/`
(trimmed to 200 MiB, oldest first; a trimmed image is fetched again when next asked for). Thumbnails load through an
`IntersectionObserver` as their card nears the viewport, so browsing a 13 000-object
catalogue never fires more cold CDS fetches than the objects actually looked at.

### Captured detection

An object counts as captured when one of its catalogue identifiers or aliases matches an
Astrodex item of the **current user**. Matching runs through the same
`_extract_name_candidates()` extractor `is_item_in_astrodex()` uses, so an item saved as
`"M31 - Andromeda Galaxy"` is recognised, and the collection always agrees with the
"in Astrodex" badges shown elsewhere in the app.

### Filtering, sorting, paging

All three happen **server-side** (`backend/observation/catalogue_collection.py`) - the NGC
catalogue is far too large to hand to the browser at once. Pages hold 60 cards by default,
120 at most.

- **Filters**: free-text search (identifier and name), captured / not captured, difficulty, object type, constellation.
- **Sorts**: catalogue identifier (default, ordered naturally so `M 9` precedes `M 10`), name, captured, difficulty, magnitude, constellation, type - each reversible.
- Objects with no value for the sorted field (no published magnitude, no difficulty) stay grouped at the end in both directions, rather than jumping to the top when the order flips.
- The type and constellation dropdowns are built over the whole catalogue, not the current page, so they do not shrink as you filter or page. They are re-sorted client-side on the *translated* label, so the list reads alphabetically in the user's own language.

### Difficulty

Cards carry the same beginner / intermediate / advanced badge SkyTonight and the Astrodex
grid use, via the shared `createDifficultyBadgeNode()`.

The label comes from `skytonight_calculator.compute_difficulty_score()`, called directly on
the catalogue record. That scorer derives the label from magnitude and apparent size alone
and is explicitly independent of location and sky quality, so it can be computed for the
**whole** catalogue rather than only for the targets a given night's run happened to
evaluate - unlike `GET /api/astrodex`, which cross-references `dso_results.json` and
therefore leaves items unrated when they were not observable. Solar-system bodies have
neither magnitude nor size on record, so they get no badge instead of the scorer's neutral
"intermediate" default, which would be a guess.

> The `difficulty`/`difficulty_score` fields stored in `targets.json` are **not** used here:
> the offline dataset builder writes a placeholder (`0` / `intermediate`) for every object.

### Naming and translation

- **Constellations** are stored in the dataset as IAU abbreviations (`And`, plus PyOngc's
  `Se1`/`Se2` for the two halves of Serpens). The endpoint expands them to full names
  (`Andromeda`, `Serpens Caput`) so the frontend's existing `constellations.*` keys resolve;
  all 91 names in the dataset have a translation.
- **Object types** go through `skytonight.type_*`, as everywhere else.
- **Object names** are catalogue proper nouns and are shown as-is - SkyTonight does not
  translate them either. The one exception is the Solar System group, whose members have
  real translations and so go through the shared `planets.*` dictionary (`Moon` -> `Lune`).
  `planets.sun` was added for this view; the namespace previously only covered planets,
  since its only other consumer is the events aggregator.

---

## Shared items

When multiple users on the same instance image the same object, items are **merged** in the Astrodex view:

- Each user's pictures are listed under their own section.
- The `owner_username` field shows who added which picture.
- Users can only edit or delete their own items and pictures.
- The `is_owned_by_current_user` flag drives UI permissions.
- Of somebody else's picture you see the file, its date, how it was taken, the *name* of its location and its
  rating. The notes, the coordinates and any other field stay with the owner: only the fields listed in
  `_SHARED_ITEM_FIELDS` and `_SHARED_PICTURE_FIELDS` (`backend/observation/astrodex.py`) are shown to the others.

---

## Item data model

Each item of a user's Astrodex has the following fields:

| Field | Type | Description |
|-------|------|-------------|
| `id` | UUID string | Unique item identifier |
| `name` | string | Display name (e.g. "M31 - Andromeda Galaxy") |
| `type` | string | Object type: `Galaxy`, `Nebula`, `Cluster`, `Supernova Remnant`, `Unknown`, ... |
| `catalogue` | string | Source catalogue: `NGC`, `IC`, `Messier`, `Sharpless`, `Barnard`, `vdB`, ... |
| `constellation` | string | Constellation abbreviation (e.g. `And`, `Ori`) |
| `notes` | string | Free-text notes, processing ideas, next steps |
| `pictures` | array | List of picture objects (see below) |
| `location_id` | UUID string or `null` | v1.2: the location preset active when the item was created - best-effort link, only trusted while the preset still exists |
| `location_name` | string or `null` | v1.2: frozen plain-text snapshot of the location name at creation. The UI always trusts this field for display; it survives preset renames and deletions (Astrodex items are **never** deleted with a location - see [LOCATIONS.md](LOCATIONS.md)) |
| `external_aliases` | object or absent | `{catalogue_key: name}` alternate names captured at add-time for objects the local DSO dataset doesn't cover (mainly stars resolved via the SIMBAD fallback, e.g. `{"CommonName": "Vega", "HD": "HD 172167", "HIP": "HIP 91262"}`). Used as a fallback source for the "Catalogue names" popup section - see Catalogue integration above |
| `created_at` | ISO 8601 | When the item was added to the collection |
| `updated_at` | ISO 8601 | Last modification time |

Additionally, `catalogue_aliases` is attached to every item **at read time only** (never persisted) - either from the live SkyTonight DSO catalogue lookup, or, when that finds nothing, from the item's own `external_aliases`. It powers the item popup's "Catalogue names" section and the "use this name" switch action.

### Picture data model

Each picture attached to an item:

| Field | Type | Description |
|-------|------|-------------|
| `id` | UUID string | Unique picture identifier |
| `filename` | string | Stored filename under `data/astrodex/images/` |
| `is_main` | boolean | Whether this is the primary/cover picture |
| `caption` | string | Optional caption or session note |
| `owner_user_id` | UUID | The user who uploaded this picture |
| `created_at` | ISO 8601 | Upload timestamp |
| `combination_id` | UUID string or `null` | Linked [equipment combination](EQUIPMENT.md#equipment-combinations), resolved and access-checked server-side. Mutually exclusive with the free-text `device`/`filters` fields ("Other equipment" path) - never both. |
| `combination_used_components` | object or `null` | Frozen snapshot of which parts of the combination were actually used for this photo (e.g. `{"telescope": true, "camera": true, "filter_ids": [...]}`) - purely informational, set once at save time and never recomputed even if the combination is edited later. |
| `rating` | number or `null` | User's own 0.0-5.0 rating in 0.5 steps, or `null` if not yet rated. Feeds a combination's average-rating badge in the Equipment tab (see [EQUIPMENT.md](EQUIPMENT.md#equipment-combinations)). |
| `exposition_time` | integer (seconds) or `null` | Sub-exposure length. v1.3+: a validated whole number of seconds, entered through a dedicated number input - a picture created before v1.3 may still carry a free-text legacy value (e.g. `"1h (10sec)"`), shown as-is but never reinterpreted or accepted back from the edit form. |
| `frames` | integer or `null` | Number of sub-exposures. Validated server-side (v1.3+). |
| `integration_minutes` | number or `null` | Total integration time in minutes (v1.3+). Any two of `frames`/`exposition_time`/`integration_minutes` determine the third - the Add/Edit Picture modal computes the one you leave blank, mirroring the Observation Log entry model's own frame_count/sub_exposure_seconds/integration_minutes trio. |
| `public_excluded` | `true` or absent | Kept off the [public page](PUBLIC_PAGE.md#keeping-a-picture-off-the-page) of its owner. |
| `enhanced_by` | string or absent | `"myastroshine"` when this picture was produced by re-processing another one through [MyAstroShine](MYASTROSHINE.md). Absent otherwise. |
| `enhanced_at` | ISO 8601 or absent | When the MyAstroShine round-trip completed. |
| `enhanced_from_picture_id` | UUID or absent | The source picture this one was derived from. |
| `enhanced_parameters` | object or absent | The MyAstroShine parameter dict, verbatim. Shown (pretty-printed) behind a disclosure in the Edit Photo modal. |
| `enhanced_source_version` | string or absent | MyAstroShine version that produced it. |

The five `enhanced_*` fields are **immutable** - set once when the duplicate is created and absent
from `update_picture()`'s allowed fields.

Images are stored in `data/astrodex/images/` and served by `GET /api/astrodex/images/<filename>`.

All accounts share that folder, and the server names each upload `<user_id>_<uuid>.<extension>`. When
a picture is added, `filename` must be a file the same account uploaded (`400` otherwise). A stored
record that names the file of another account never deletes or exports it, and does not show it in
private mode. A file from before this naming (no account id) belongs to the account whose Astrodex
lists it.

Items and pictures of all members are listed, sorted and added up together, so their fields are
checked when they are saved: text fields are texts of a bounded length (200 characters for a name,
50,000 for notes), and an exposure stays within 1,000,000 frames, 86,400 seconds per frame and
1,000,000 minutes in total (`400` otherwise). A stored field that does not have its type reads as
empty; the item stays, and the stored value is only replaced when its owner saves the item.

### Equipment on a picture

The Add/Edit Picture modal's Equipment section is a single select: your enabled combinations (own +
shared) plus an **"Other equipment"** option.

- Picking a combination saves `combination_id` and reveals a checklist of that combination's actual
  components (telescope / camera / guide camera / each filter) so you can mark which ones were used for
  this specific photo - purely optional, stored as `combination_used_components`.
- Picking **"Other equipment"** falls back to free-text `device`/`filters` fields (with autocomplete drawn
  from your equipment names and previously-typed values).
- If a picture's linked combination is later disabled, it still appears in that picture's edit dropdown
  (and stays selected) - the same "stays visible if already selected" rule the Equipment tab itself uses.
- A combination can't be deleted while any picture (yours or another user's) still references it.

---

## Storage and backup

- Per-user collection: database tables `astrodex_items` and `astrodex_pictures` (one row per item and
  per picture; `astrodex/<user_id>_astrodex.json` inside a backup ZIP)
- Images directory: `data/astrodex/images/`
- Both are included in the **Backup / Restore** ZIP (see [CONFIGURATION.md](CONFIGURATION.md)).

### Pictures on a NAS (optional, advanced)

> **Optional, for advanced users.** Nothing here is needed to use MyAstroBoard: by default the
> pictures stay in `data/astrodex/images/` next to everything else, and that is the right choice
> for most installs. Only follow this if you are comfortable with Docker volumes, network shares
> and Linux file permissions.

You can keep the pictures on a NAS (or any network share) by mounting the share over the pictures
folder in `docker-compose.yml`. Only the pictures move: the rest of `data/`, and the database in
particular, **must stay on a local disk** (SQLite is slow and unsafe on NFS and SMB, see
[DATABASE.md](DATABASE.md#network-shares)). Never point the whole `./data` volume at the share.

If MyAstroBoard itself runs on the NAS (Docker on a Synology or QNAP, for example), the pictures are
already on the NAS's own disks: leave the default setup as it is.

**Option A - the host mounts the share.** Mount the share on the host first (in `/etc/fstab`, with
the `_netdev` option so it waits for the network), then add a second volume line under the first one:

```yaml
    volumes:
      - ./data:/app/data
      - /mnt/nas/astro/astrodex:/app/data/astrodex/images
```

**Option B - Docker mounts the share (SMB/CIFS).** Docker connects to the share itself, and the
container refuses to start when the NAS cannot be reached, instead of starting with an empty folder:

```yaml
services:
  myastroboard:
    # ...
    volumes:
      - ./data:/app/data
      - astrodex_images:/app/data/astrodex/images

volumes:
  astrodex_images:
    driver: local
    driver_opts:
      type: cifs
      device: "//nas.local/astro/astrodex"
      o: "credentials=/etc/myastroboard-nas.cred,uid=1000,gid=1000,vers=3.0"
```

`credentials=` points to a file on the host (`username=...` and `password=...` lines, readable by
root only), so the password is not written in `docker-compose.yml`.

Things to check:

- **Permissions.** The application runs as user id 1000 inside the container, and must be able to
  write to the share. On SMB, mount with `uid=1000,gid=1000` (as above). On NFS, give that user id
  write access on the NAS side (with `root_squash`, the container cannot fix permissions itself).
  At each start the container tries to give the whole `data/` tree, the share included, to that
  user; on a share this may fail (harmless) or take a while with a large library.
- **Share not mounted (option A).** If the host starts the container before the share is mounted,
  Docker uses the empty local folder: existing pictures seem gone and new ones land on the local
  disk. Make sure the mount is in place before the container starts, or use option B.
- **Use a mount, not a symbolic link.** For security, the application refuses any picture whose real
  path is outside `data/astrodex/images/`, so a symbolic link to the share makes every picture fail
  to load.
- **Backups.** The **Backup / Restore** ZIP still includes every picture, and is built in memory: with
  a large library it becomes very large and needs a lot of memory. Back the pictures up with the
  NAS's own tools instead. A restore unpacks the pictures on the share itself, in a `.restore` folder
  removed at the end, so the share needs the free space for them.
- **Other picture folders.** The same pattern works for observation log attachments
  (`/app/data/observation_sessions/attachments`) and profile pictures (`/app/data/avatars`).

### Write safety

`save_user_astrodex()` stamps `updated_at`, cleans the payload, runs `validate_astrodex_data()`, then
writes the user's rows in one database transaction (`documents.put_document()`): nothing is stored
when validation fails, and a failed write leaves the previous collection untouched. The database
handles concurrent writes from several request threads and Gunicorn workers (see
[DATABASE.md](DATABASE.md)).

---

## API endpoints

`user` means admin or user: a read-only account is refused (403).

| Method | Path | Auth | Description |
|--------|------|------|-------------|
| `GET` | `/api/astrodex` | login | List all items (merged across users sharing same objects) |
| `GET` | `/api/astrodex/map` | login | Flat list of geotagged pictures for the Photo Map sub-tab, gated by its own `map_private` flag (never strips coordinates when off) |
| `POST` | `/api/astrodex/items` | user | Create a new item |
| `GET` | `/api/astrodex/items/<item_id>` | login | Get a single item |
| `PUT` | `/api/astrodex/items/<item_id>` | user | Update item fields |
| `DELETE` | `/api/astrodex/items/<item_id>` | user | Delete item and its pictures |
| `POST` | `/api/astrodex/items/<item_id>/pictures` | user | Add a picture to an item (JSON metadata; the file is sent first to `/api/astrodex/upload`) |
| `PUT` | `/api/astrodex/items/<item_id>/pictures/<picture_id>` | user | Update a picture's metadata (date, location, equipment, rating, capture figures...) |
| `DELETE` | `/api/astrodex/items/<item_id>/pictures/<picture_id>` | user | Delete a picture |
| `POST` | `/api/astrodex/items/<item_id>/pictures/<picture_id>/main` | user | Set picture as main |
| `GET` | `/api/astrodex/images/<filename>` | login | Serve a picture file (`?size=thumb` / `?size=medium`: WebP preview) |
| `GET` | `/api/astrodex/check/<item_name>` | login | Check if name already exists |
| `GET` | `/api/astrodex/collection/catalogues` | login | List browsable catalogues for the Catalogue Collection sub-tab, with per-catalogue object and captured counts |
| `GET` | `/api/astrodex/collection` | login | One filtered/sorted/paginated page of a catalogue's collection cards |
| `GET` | `/api/astrodex/constellations` | login | List every IAU constellation |
| `GET` | `/api/astrodex/catalogue-lookup` | login | Look up an object in the SkyTonight catalogue, then SIMBAD |
| `POST` | `/api/astrodex/items/<item_id>/catalogue-name` | user | Set canonical catalogue name |
| `POST` | `/api/astrodex/upload` | user | Upload an image file (metadata stripped); returns its stored `filename` |
