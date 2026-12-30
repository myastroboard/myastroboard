# Extending MyAstroBoard

MyAstroBoard is an **opinionated core, not a plugin platform** (see
[ROADMAP.md - Architecture direction](../ROADMAP.md#architecture-direction)). You extend it
through a small set of **narrow, well-bounded extension points**. Each is a self-contained unit
a contributor can add, and a maintainer can review, without having to learn the whole codebase.

If what you want to add is a whole new vertical feature - its own tab, its own storage, its own
i18n namespace, its own cache jobs - that is a core change, not an extension. Open a
[discussion](https://github.com/myastroboard/myastroboard/discussions) first.

| Extension point | What it adds | Status | Recipe |
|---|---|---|---|
| Translation | A new UI language, or fixes to an existing one | Available | [7.TRANSLATIONS.md](7.TRANSLATIONS.md) |
| Target catalogue | Cross-references or standalone deep-sky objects in SkyTonight | Available | [below](#target-catalogue) |
| Connector | A bridge to an external astronomy tool, surfaced in the app tabs it declares | Available | [CONNECTORS.md - Adding a new connector](CONNECTORS.md#adding-a-new-connector) |
| Export formatter | A new format in the Export menus: a target list for another tool, or an acquisition to paste | Available | [below](#export-formatter) |

Every extension follows the project-wide rules in
[CONTRIBUTING.md](../CONTRIBUTING.md): English only, all 7 i18n files, centralized logging, tests
that mirror the backend layout, and the validation block before you call it done.

---

## Target catalogue

Two shapes, depending on whether your catalogue *tags existing objects* or *adds new ones*.

### Cross-reference catalogue

Adds a `catalogue_names` entry and a `source_catalogues` tag to existing NGC/IC records. It
never adds coordinates and never changes the preferred display name (OpenNGC / Messier /
Caldwell always win). Examples: Herschel 400, Pensack 500, LBN, Arp.

1. Add `backend/catalogues/<name>.json`, in one of the two existing formats:
   - a **map** `{ "NGC 1234": "<Cat> 5", ... }` (LBN, Arp style), or
   - a **list** `[ "NGC 1234", "IC 5678", ... ]` when the source name is not needed (Pensack 500
     style).
2. Register it in `_build_cross_ref_map()` in
   `backend/skytonight/skytonight_catalogue_builder.py` - one `_load_json_catalogue(...)` block
   modelled on the existing ones, keying with `_ngc_ic_match_key()`.
3. Add the catalogue id to `SKYTONIGHT_PREFERRED_NAME_ORDER` in `backend/utils/constants.py`.
   Position matters: put it after the authoritative catalogues, near the other cross-refs.
4. Add a row to the catalogue table and a source note in [SKYTONIGHT.md](SKYTONIGHT.md).
5. Add a test in `tests/skytonight/test_skytonight_catalogue_builder.py`: a known NGC record
   gains the tag.

### Standalone catalogue

Creates new target records with their own coordinates, for objects with no NGC/IC identifier.
Examples: Sharpless, Barnard, vdB, Abell PNe.

1. Add `backend/catalogues/<name>.json` as a list of objects:
   ```json
   {
     "name": "Sh2-155",
     "ra_hours": 22.951,
     "dec_degrees": 62.616,
     "size_arcmin": 50.0,
     "type": "Emission Nebula",
     "description": "Cave Nebula",
     "mag": null,
     "constellation": "Cepheus",
     "extra_catalogues": []
   }
   ```
2. Register it with `_build_standalone_targets_from_json('<name>.json', '<Cat>')` in
   `skytonight_catalogue_builder.py` (next to the existing `standalone_*` calls).
3. Steps 3-5 are the same as for a cross-reference catalogue.

### After either

```bash
python scripts/build_skytonight_catalogue.py      # or POST /api/skytonight/dataset/rebuild
pytest tests/skytonight/
```

Catalogue data must be verifiable against a published source - cite it in the SKYTONIGHT.md
note and in the PR description.

---

## Connector

A connector is a Python class extending `BaseConnector`
(`backend/connectors/base_connector.py`), registered in `backend/connectors/__init__.py`,
exposing one or more independently-toggleable modules. Its data appears in the app tabs it
names in `target_modules` - `["observatory"]` for AllSky, and legitimately `[]` for a
self-contained connector that feeds no existing tab.
Full recipe: [CONNECTORS.md - Adding a new connector](CONNECTORS.md#adding-a-new-connector).

A connector is the safest kind of third-party contribution because its contract is narrow: talk
to an external system (through [`utils/outbound.py`](#the-other-hard-rule-one-way-out-to-the-network)),
return data. It does **not** own UI, user storage, or an i18n namespace of its own beyond its
settings labels.

There is no public SDK or external plugin repository planned - that idea was dropped (see
[ROADMAP.md - Architecture direction](../ROADMAP.md#on-the-former-connector-sdk-and-mab-plugins-was-v16)).
New connectors land directly in `backend/connectors/` by PR, same as AllSky and MyAstroShine.

> **A connector is a connector.** MyAstroShine
> ([MYASTROSHINE.md](MYASTROSHINE.md)) is bidirectional and owns UI in the Astrodex tab, but it
> is still an optional bridge to an external service that the user switches on or off - so it is
> a `BaseConnector` in the `REGISTRY`, listed by `GET /api/connectors`, and rendered by the same
> card as AllSky. What differs is carried declaratively: `SECRET_FIELDS` for its credentials,
> `CONFIG_FIELDS` for its extra settings, `target_modules = ["astrodex"]` for where its data
> lands, and an empty `MODULES` because the round-trip has no independently-toggleable parts.
>
> Anything that writes back into MyAstroBoard data or owns its own screen still needs a core
> change alongside the connector - open a discussion first.
>
> A connector may also *push* rather than be polled: the MQTT / Home Assistant connector
> ([HOME_ASSISTANT.md](HOME_ASSISTANT.md)) owns a background publisher thread
> (`connectors/mqtt_publisher.py`, started from `app.py` like the other schedulers) and reaches
> feature packages only through lazy imports, because `cache/` and `observation/` already import
> `connectors/` at module level.

---

## Export formatter

The Export menus of Plan My Night, the Wishlist, SkyTonight, the Observation Log and Astrodex are
built from a small registry (`backend/exports/`); what each format does for the user is in
[EXPORTS.md](EXPORTS.md). A format reads neutral rows and returns text, so it never knows which
feature the rows came from:

- a **targets** format renders `list[ExportTarget]` (designation, common name, J2000 position or
  none for a moving target, type, constellation, magnitude, size, planned times) as a file;
- an **acquisition** format renders an `Acquisition` (target, equipment names, one
  `AcquisitionRow` per night and filter) as text to paste.

To add one:

1. **Read the receiving tool's own definition of the format** - its documentation or, better, the
   code that imports it - and write it down in the module docstring with where it came from. A
   format written from memory is not accepted: if the tool publishes nothing, the format waits
   (see SkySafari in [EXPORTS.md](EXPORTS.md#not-available)).
2. Create `backend/exports/formats/<name>.py` with a `render(rows, context)` function and a
   module-level `FORMAT = ExportFormat(key=..., kind=KIND_TARGETS or KIND_ACQUISITION,
   extension=..., mimetype=..., render=render)`. Set `needs_coordinates=True` when moving targets
   must be left out, `paste=True` for text to paste. Write coordinates with
   `exports.coordinates` (it carries rounded seconds into minutes). Words the user reads come
   from `context.labels`, filled by the route through i18n.
3. Add `FORMAT` to `_FORMATS` in `backend/exports/registry.py`; the order is the menu order. The
   routes and the menus pick it up from there.
4. Add `exports.format_<key>` and `exports.format_<key>_hint` (and `exports.format_<key>_howto` for
   a paste format) to the 6 files in `static/i18n/`.
5. Add the exact expected output to `tests/exports/reference/` and its case to
   `tests/exports/test_formats.py`. The reference files are compared byte for byte
   (`.gitattributes` keeps their line endings).
6. Document it in [EXPORTS.md](EXPORTS.md), with the source of the format, and add a
   `CHANGELOG.md` line.

---

## The one hard rule: no new cross-feature dependency cycles

The backend is split into per-domain packages (`skytonight/`, `observation/`, `equipment/`,
`weather/`, `astroweather/`, `space/`, `cache/`, `utils/`). A handful of import cycles between
these already exist and are being unwound one at a time. **Do not add new ones.**

- A shared helper two features both need belongs in `utils/` (or a new small shared module), not
  imported feature-to-feature.
- If feature A genuinely must call into feature B at request time and B does not already depend
  on A, a **lazy import inside the function** is acceptable as a deliberate, commented exception
  (this is how `plan_my_night` reaches `equipment_profiles` today). A new module-level
  `import` that closes a cycle is not.
- When in doubt, ask in the PR - a reviewer will tell you whether the edge is already there or
  you are creating one.

This keeps every feature reviewable and testable on its own, which is the whole point of the
extension-point model above.

## The other hard rule: one way out to the network

Every HTTP request of the server goes through `backend/utils/outbound.py`, which decides where it may
lead and what its answer may cost. Pick the function after where the address comes from:

| Address | Function | Redirects |
|---|---|---|
| Written in the code, or saved by an administrator | `outbound.get()`, `outbound.head()` | Followed on the same server only |
| The same, for a file handed over to the browser as it arrives | `outbound.stream()`, then `outbound.pieces()` | Followed on the same server only |
| Found in the data of an external service | `outbound.get_public()` | https on the public Internet only, at each step |
| Typed by an administrator, before it is saved | `outbound.probe()` | Never followed |
| Used by a library that sends the requests itself | the session `outbound.LibrarySession` or `outbound.BriefSession` | Never followed |

**Every answer has two limits**: a time for the whole exchange (`seconds`, 30 by default - the `timeout`
of requests starts again each time something arrives) and a size once decompressed (`max_bytes`, 2 MB by
default). Give both when an answer is normally much smaller or larger. Past them the request fails; when
a server leaves two requests unfinished, the next ones to it fail at once until they end.

A refused address raises `outbound.AddressRefused`, and an answer past its limits another
`requests.RequestException`: handle them like any other failed request. `tests/utils/test_outbound.py`
fails when another module calls `requests` directly. The one exception is Skyfield, whose own loader
downloads the `de421.bsp` ephemeris from JPL when the file is missing.

**Check what an answer holds before keeping it**: its type, its ranges (`float()` accepts `nan`), the length
of its texts and lists. A bad answer is a failed request, so that the next source is asked or the last good
data stays; one odd record is left out without the others. Data that replaces a stored file is read
first, then moved into place. In a test, `tests/http_answers.py` gives answers the way `requests` does.

## Pages, data and links

- **Every answer that is not a page of the app** (JSON, pictures, videos, attachments, exports) gets
  `X-Content-Type-Options: nosniff` and a `Content-Security-Policy` under which nothing runs, from
  `backend/utils/response_headers.py`. A new route needs nothing. A new *page* is added to
  `PAGE_ENDPOINTS` there, or it shows without its style and scripts.
- **The type of a file comes from the server** - its stored extension, or a list of accepted types -
  never from a name a member chose or from what another server declares.
- **An address received from an external service** goes through `web_link()` in
  `backend/utils/web_links.py` before it reaches a page as a link: `http(s)://` only.

## Pictures, uploads and large requests

- **Opening a picture** goes through `backend/utils/image_decode.py`: `fit_inside()` for a reduced
  copy, `fill_frame()` for a cropped one, `check_picture()` to accept or refuse a file without decoding
  it. They take the bytes of a picture, or `PictureFile(path)` for one already stored. The module knows what each format costs and keeps the pictures of the whole process within
  450 MB. Never call `Image.open` elsewhere on a file the application did not make itself.
- **Receiving a file** goes through `store_upload()` in `backend/utils/uploads.py`: size, image check,
  metadata removal, and a file that only appears once it is complete.
- **A route that receives more than 2 MB** is listed with its own limit in
  `backend/utils/request_limits.py`; otherwise it answers `413`.
- **A result that is costly to make** and kept in a cache is computed once, however many requests ask
  for it together: `StripedLocks` in `backend/utils/striped_locks.py`.
