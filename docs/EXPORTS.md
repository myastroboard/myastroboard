# Exports to other tools

Prepare in MyAstroBoard, run the night in your capture software, publish on AstroBin: an
**Export** menu sends a target list or what you captured to another tool, without retyping
names, coordinates or exposure times.

| Where | What is exported | Formats |
|---|---|---|
| Plan My Night | The current plan, in plan order, with its planned times | N.I.N.A., Stellarium (the plan's own CSV and PDF stay next to it) |
| Wishlist | Every wishlist target | CSV, N.I.N.A., Stellarium |
| SkyTonight - Deep Sky Objects | The targets listed, filters applied (up to 1000) | CSV, N.I.N.A., Stellarium |
| Observation Log - a target | What was captured on it that night | AstroBin acquisition CSV, caption |
| Astrodex - an object | Every logged night of that object together | AstroBin acquisition CSV, caption |

A target list downloads as a file; an acquisition opens as text to copy (or download), since
AstroBin and forums take pasted text. Every coordinate is **J2000**. Each target is looked up in
the SkyTonight dataset for its catalogue designation ("M 42", "NGC 7000", "Sh2-155"), its common
name and its position; a target the dataset does not know keeps the position it was saved with.

## Target lists

### CSV

For a spreadsheet or a script: one line per target, with fixed English column names (they do
not follow the interface language, so formulas keep working):

`designation, common_name, type, constellation, ra_j2000, dec_j2000, ra_deg, dec_deg, magnitude,
size_arcmin, planned_start, planned_end, planned_minutes`

Planets and comets are listed without coordinates: their position changes through the night.

A name that starts with `=`, `+`, `-` or `@` gets an apostrophe in front, here, in the plan's own CSV and in the
N.I.N.A. list: a spreadsheet then shows it as text instead of computing it as a formula. Numbers and coordinates are
written as they are.

### N.I.N.A.

N.I.N.A. imports a target list in its **legacy sequencer**: *Sequencer -> Import targets*, then
pick the file. Each target becomes a sequence target with its name and J2000 coordinates; the
position angle is left at 0. The file is the observing-list CSV of Telescopius, the one format
that importer reads, so other tools that read Telescopius lists accept it too.

Planets and comets are left out: N.I.N.A. needs a fixed position.

### Stellarium

In Stellarium's **Observing lists** window (*Alt+B*), choose *Import* and pick the `.sol` file:
the list appears with all its targets, ready to highlight on the sky or to center one by one.
Stellarium finds each object by its designation, and uses the stored coordinates for any object
it does not know. Exporting the same list again (same plan date, or the Wishlist) and importing
it offers to replace the earlier copy instead of adding a second one.

## Acquisitions

### AstroBin acquisition CSV

On AstroBin, in your image's acquisition details, choose the import from CSV and paste the text.
One line per night and filter: date, filter, number of frames, sub-exposure in seconds, and the
night's SQM when you logged one. The frames come from the target's
[per-filter breakdown](OBSERVATION_LOG.md#entry-object-one-per-target) when you filled it, else
from its frame count and sub-exposure. A night whose date is not a real one is exported with an empty date.

AstroBin identifies a filter by its own number, not by its name. Enter it once on your filter in
**Equipment -> Filters -> AstroBin ID**: the number in the address of the filter's page on
AstroBin, or that whole address pasted (only the number is kept). A filter without one is left
empty in the export, and you pick it on AstroBin after the import.

### Caption

One line to paste under a picture on a forum or a social network:

```
NGC 7000 (North America Nebula) | Evolux 62ED + ASI2600MM Pro + AM5 | Ha 40x300s, OIII 15x300s | Total integration: 4h 35m over 2 nights
```

The equipment comes from the equipment snapshot of the log entry (or its session); frames of the
same filter and sub-exposure are summed over the nights. The last part follows the interface
language.

## Not available

- **SkySafari**: its `.skylist` format is not published, and lists that do not match its
  database exactly are dropped on import. A list exported from SkySafari shows the layout, but
  each object also carries SkySafari's internal `ObjectID`, which MyAstroBoard cannot compute. It
  will come once an import of a list without it can be checked in the app.
- **ASIAIR**: it has no target-list import (only mosaic plans), so there is nothing to export to.

## Where the formats come from

Each format was written from the receiving tool's own definition, not from memory:

| Format | Source |
|---|---|
| N.I.N.A. | Its importer, `ImportTargets` in `NINA/ViewModel/Sequencer/SimpleSequence/SimpleSequenceVM.cs` ([github.com/isbeorn/nina](https://github.com/isbeorn/nina)). It reads the declination from a column named exactly "Right Ascension" when one exists, so the coordinate headers always carry "(J2000)". |
| Stellarium | Its observing-list dialog, `src/gui/ObsListDialog.cpp` ([github.com/Stellarium/stellarium](https://github.com/Stellarium/stellarium)), file version 2.1 |
| AstroBin | [Importing acquisitions from CSV](https://welcome.astrobin.com/importing-acquisitions-from-csv) |

The reference file of each format is in `tests/exports/reference/`; adding a format is described
in [EXTENDING.md](EXTENDING.md#export-formatter).

## API

| Route | Answer |
|---|---|
| `GET /api/exports/formats` | The formats per kind (`targets`, `acquisition`), as the menus list them |
| `GET /api/plan-my-night/export/<format>?combination_id=` | The plan as a file |
| `GET /api/wishlist/export/<format>` | The wishlist as a file |
| `POST /api/skytonight/export/<format>` | `{targets: [{name, catalogue, ra, dec, type, constellation}]}` as a file |
| `GET /api/observation-sessions/<session_id>/entries/<entry_id>/export/<format>` | `{format, content, filename}` |
| `GET /api/astrodex/items/<item_id>/export/<format>` | `{format, content, filename}`, every log entry linked to the object |

`?lang=` sets the language of list titles and captions. An unknown format is a 400; nothing to
export (no placed target, no frames logged) a 404 with `reason: "empty"`.
