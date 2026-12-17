"""Export formatter registry: send a target list or an acquisition to another tool.

Two kinds of export, each a small set of formats registered in ``exports.registry``:

- ``targets``: a list of targets (Plan My Night, the Wishlist, the SkyTonight results) as a
  file another tool imports - a plain CSV, a N.I.N.A. target list, a Stellarium observing list;
- ``acquisition``: what was captured on a target (an Observation Log entry, or every entry
  linked to an Astrodex object) as text to paste - an AstroBin acquisition CSV, a caption.

Each format is one module under ``exports/formats/`` holding one ``ExportFormat``; adding a
format is that module, its line in the registry and its reference test
(docs/EXTENDING.md#export-formatter). ``exports/sources.py`` turns each feature's records into
the neutral ``ExportTarget`` / ``Acquisition`` rows the formats read, so a format never knows
where its rows came from.
"""
