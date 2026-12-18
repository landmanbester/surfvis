---
type: reference
title: Chi-squared browser
description: How surfvis serve links surfchi2 output to on-demand baseline waterfalls, the waterfall's correction / Stokes / flag-version controls, and the xarray-ms facts it depends on.
tags: [web, fastapi, htmx, xarray-ms, zarr]
timestamp: 2026-12-18
last_verified_commit: 32438ab
---

# Chi-squared browser

Source: `src/surfvis/web/` (store, msdata, render, app), `src/surfvis/cli/serve.py`,
and the zarr writer at the end of `src/surfvis/core/chi2.py`.

**Not a Stimela cab, and never will be.** A long-running GUI is not a batch
task. `serve` carries no `@stimela_cab` decorator, and `parse_module` skips
undecorated functions, so `generate-cabs` emits nothing for it.

## Data flow

```
surfvis chi2 --dataout chi2.zarr   →  chi2.zarr        (numbers, not pictures)
                                          ↓ store.py
surfvis serve --data chi2.zarr     →  heatmap grid + histogram
                                          ↓ click  → msdata.py
                                      canvas waterfall (read from the MS)
```

The MS's visibilities are read only when a waterfall is requested. Browsing the
grid reads the zarr plus two small MS subtables, `FIELD::NAME` for the field
menu and `ANTENNA::POSITION` for baseline lengths (both cached; if the MS has
moved they are left out rather than failing the page).

`Chi2Store.matrix` reads one product's `(antenna, antenna)` matrix, and groups
are opened with `cache=False`, so xarray never keeps a whole variable.

## The zarr contract

One group per `(field, spw, scan)`, holding that scan's totals:

```
chi2.zarr/field{F}/spw{S}/scan{N}
  chi2, counts        (product, antenna1, antenna2), summed over the scan
  attrs               ms, rcol, wcol, fcol, mcol, gtable, corr_labels, antenna_names,
                      autocorrelations (whether the scan has any; absent before c26cd15),
                      created (unix time chi2 started, before it read FLAG; absent before
                      step 4 of #16, when the zarr directory's mtime stands in),
                      recomputed_cells, recomputed_at (once serve has recomputed any)
  computed            (antenna1, antenna2) unix time each cell was computed; added by
                      serve's first recompute, absent until then (created stands in)
```

The upper scan menu controls both the grid and histogram. For `scan=all`,
`Chi2Store` offers the common products, aligns each scan by antenna name
and sums χ² and counts separately before division. Zero-count scans add
no weight. A pair without any valid samples stays blank. Each store keeps
lazy group metadata for its scans and the last eight matrices, including
individual scans. Readers check the root metadata file (`.zmetadata` for
Zarr 2 or `zarr.json` for Zarr 3) to detect a completed recompute by
another process. A local write also invalidates all readers of that path
in the process, even if consolidation fails after the arrays change.
Stale markers are the union of affected baselines by name. The note lists
the scans to select individually for recomputation.

`--ntimes` and
`--nfreqs` chunk the work in `chi2` (and its per-chunk PNGs), not the data
product: stores used to keep every `(time bin, freq bin)` chunk, with bin
bounds to outline the clicked chunk on the waterfall. That made the heatmap
a fragment of a scan, and `chi2` held every scan's dense cube in memory
until the end. Stores in the old layout still open: `store._scan_totals`
sums their bins one time bin at a time.

Two things are easy to get wrong here:

- **`product` holds labels** -- `XX`, `YY` for the default `--use-corrs`, then
  any `--stokes` (`I`, `V`). They are resolved from `POLARIZATION::CORR_TYPE`,
  not offsets into `--use-corrs`, and the waterfall forms the same label from
  the MS. Stores written before products existed have a `corr` axis instead;
  `Chi2Store.products` refuses them with a message to rerun `chi2`.

`surfchisq_products_plot` returns `(chi2, counts)`, each
`(nproducts, nant, nant)`, and does not say which chunk it was.
`core/chi2.py` therefore keys futures by `(ds, t, f)` in the parent --
`futures[fut] = (i, t, f)` -- and adds each into its scan's total.

## xarray-ms facts this depends on

Verified against the `0.4.0a*` line pinned in `pyproject.toml` (see
`tests/fixtures/ms.py`):

- Variables come out as `(time, baseline_id, frequency, polarization)`, which
  *is* the waterfall shape. No row-to-grid pivot is needed, unlike dask-ms.
- **The default partition schema is not what you want.** It is
  `OBSERVATION_ID/PROCESSOR_ID/DATA_DESC_ID/OBS_MODE_ID` — no `FIELD_ID`, no
  `SCAN_NUMBER`. `msdata.PARTITION_SCHEMA` is
  `("FIELD_ID", "DATA_DESC_ID", "SCAN_NUMBER")`, matching `pfb-imaging`'s
  default and surfchi2's `group_cols` exactly. One partition is then one
  (field, spw, scan), so a partition's time axis *is* the scan and the chunk
  can be addressed by integer ids via `partition_key` — no name lookup, no
  boolean filtering over `scan_name`.
- **xarray-ms is pinned to a commit of its `write-support` branch**
  (`0.4.0-alpha.16`, unreleased); see AGENTS.md for why and when to unpin.
- **Column names are MSv4 inside, MSv2 on screen.** xarray-ms's standard data groups are `base`
  (`DATA` → `VISIBILITY`), `corrected` (`CORRECTED_DATA` →
  `VISIBILITY_CORRECTED`) and `model` (`MODEL_DATA` → `VISIBILITY_MODEL`),
  all sharing `WEIGHT` (from `WEIGHT_SPECTRUM`) and `FLAG`.
  `DataGroup.resolve()` translates those MSv2 names and passes everything else
  through, so both spellings work on a URL; `msdata.msv2_name()` translates
  back for the menus (`available_columns`) and the plot title. It must never map
  `CORRECTED_DATA` to `VISIBILITY`: it once did, and choosing
  `CORRECTED_DATA` plotted `DATA`.
- **The data groups are constants; never open the datatree to learn them.**
  `msdata.data_group()` used to read `data_groups` from `open_datatree`,
  which opens every partition: on a real MS the first waterfall sat there for
  over ten minutes. A test pins that a waterfall never calls `open_datatree`.
  Per-scan reads use `open_dataset(partition_key=...)`.
- Columns that are *not* part of the MSv2 standard are surfaced automatically as
  secondary variables under their own names — which is exactly why `RESIDUAL` is
  plottable -- only once their cells are defined.
- **Reversed baselines are converted on read** (xarray-ms #201). Baselines are
  presented upper-triangular; a row stored as `ANTENNA1 > ANTENNA2` is
  conjugated with its cross-hands swapped (FLAG and WEIGHT: cross-hands
  swapped). So the waterfall follows xarray-ms's labels (`msdata.view_order`)
  for gains, cross-hand labels and the title. xarray-ms cannot orient a
  non-standard column, and drops it from any partition with a reversed row
  unless told: `_open_partition` passes `baseline_orientation` declaring every
  non-standard 2-D column (`_orientations`, from the table descriptor)
  `hermitian`, which is right for visibilities, weights and flags per
  channel and correlation.
- **`time` is decoded to unix seconds** (`attrs["format"] == "unix"`). Gain
  tables are keyed on the MS's MJD-second `TIME`, so `msdata.ms_times()`
  adds `MJD_UNIX_OFFSET` back before matching. Saved flags use MS row numbers.
- The partition's `polarization` coordinate already holds labels (`XX` ...),
  which is what `msdata.labels()` returns.
- Baselines are addressed by antenna *name*, via the `baseline_antenna1_name` /
  `baseline_antenna2_name` coordinates, hence the names stored in the zarr.
- **xarray-ms lays a regular (time, baseline) grid and fills gaps with NaN.**
  Those slots hold no data, so `waterfall()` folds `~isfinite` into the flag
  mask rather than letting them punch holes in the colour scale.

- **xarray-ms warns on every open** (imputed metadata, column shapes, UVW
  frame, irregular grids). `msdata` calls `utils.msv4.ignore_xarray_ms_warnings()`
  at module scope, the same filter set as pfb-imaging.

## Waterfall controls: product, model, gains, flag version

The waterfall panel has controls for scan, product, column, model, gain table,
flag version, quantity. They recompute **the waterfall only**. The heatmap is
what `chi2` measured, so the controls default to how it was formed (the zarr's
`rcol`/`mcol`/`gtable` attrs and the selected product), and the panel shows a
note once they no longer describe the same quantity. Recomputing the heatmap
on the fly was ruled out: it is every baseline across the whole scan, which
at MeerKAT scale is far too much to read per click.

The plotted quantity is `inv(G_p) column inv(G_q)^H - model` formed into the
product, via `utils/products.form` -- the same function `chi2` uses, so the two
cannot drift apart. The menus list MSv2 names, as `chi2` records them; a
column given by its MSv4 name is translated back, so it is never listed twice.

- **Gain table** is a menu, not free text: the term `chi2` used (the zarr's
  `gtable` attr), any passed as `serve --gtable` (repeatable), and the terms in
  `*.qc` directories next to the MS (`gains.find_terms`, re-scanned per
  request). Anything else in the query string is refused, with a message that
  does not reveal whether the path exists: the server has no authentication,
  and `--host 0.0.0.0` is common on compute nodes. Gains are read only for the
  antennas in the partition and apply on-grid only (see
  [chi2-pipeline.md](chi2-pipeline.md)). The term is cached on the
  directory's mtime, so a re-solve is picked up.
- **Antenna order follows the MS.** The grid is symmetric, so a cell can ask
  for `(q, p)` when the MS stores `(p, q)`. `msdata.waterfall` reads the
  stored row and swaps the names to match it before building gain indices,
  cross-hand labels and the title. Applying `G_p` and `G_q` from the request
  to the `(q, p)` row used to corrupt half the grid's waterfalls whenever
  gains were in play.
- **Flag version** lists CASA's `<ms>.flagversions/FLAG_VERSION_LIST`
  (`name : comment` lines) where `flags.<name>` exists. Version tables are
  row-aligned with the main table. The waterfall reads the same row numbers
  from either table using xarray-ms's existing row map. `FLAG_ROW` is ORed in and grid slots
  with no row are flagged. arcae returns these boolean columns as `uint8`, and
  wants a writable row-index array. The web layer needs no python-casacore.
  Only listed names are accepted, which also keeps the name from being a path.
  **none** (`msdata.NO_FLAGS`, the value `<none>`; angle brackets keep it
  apart from any version name) shows the data with no MS flags, to toggle
  the mask off and see what it hides. Gaps and unusable gains stay flagged.
  Drawing still works on it, as on a saved version: edits apply to FLAG (current).
- **The colour scale ignores the flags menu.** It is set once per plane from
  FLAG as it is when the plane is first drawn (the canvas route reads FLAG
  for it if a version or "none" is asked for first), and every flag version,
  "none" and later edits share it, so switching flags shows what changes
  rather than rescaling. The limits live in `msdata._LIMITS`, outside the
  byte-bounded plane LRU, so a plane evicted and read again after an edit keeps
  its first scale; only a data rewrite (`invalidate`, a new MS generation or a
  re-solved gain table) starts a new one. A baseline FLAG covers entirely scales by its data
  with no flags. `/waterfall.png` (tests only) still scales per request.
- **The column menu lists complex columns only.** The column is corrected and
  has a model subtracted, which means nothing for `WEIGHT`.
- **Problems appear in the panel.** A single scan gets a preflight check
  for columns, product, gains and flag version. The overview checks the
  gain path against the same allow-list and reports errors per band.
- **Choices survive a change of baseline.** The route marks each control whose
  value differs from the heatmap's default with `class="keep"`, and
  `static/app.js` adds those to a cell click's parameters in
  `htmx:configRequest` (an `hx-include` would warn on every click while
  nothing is marked). Only *changed* controls are
  carried, so a product left at its default follows the heatmap's product
  when that changes, while an explicit choice sticks.

## The grid

The matrix holds each baseline twice, as `(p, q)` and `(q, p)`, so the header
counts the upper triangle. Diagonal cells are auto-correlations, which `chi2`
does not measure, but whose waterfalls are worth seeing when flagging (RFI
and a misbehaving receiver show there first). When the scan's
`autocorrelations` attr is true, or absent (an older zarr), the diagonal is
hatched and clickable; otherwise it carries no `hx-get`. An older zarr over
an MS without autos gets a panel saying so (`_has_auto`, from
`msdata.has_baseline`).

For the waterfall to have them, `_open_partition` passes `auto_corrs=True`:
xarray-ms drops auto-correlations by default. On an MS without any, xarray-ms
pads one baseline per antenna as missing (NaN, flagged); cross baselines and
the time grid are unchanged, and everything looks baselines up by name
(`baseline_index`), never by position. An auto's panel names it "m004
auto-correlation", shows no χ²/dof and no "no longer shows what the heatmap
measured" note (the heatmap measured nothing there), and defaults the model
to none: a predicted model's auto-correlations mean nothing when hunting
RFI. Because of that different default, a model carried in from a
cross-correlation would look like a default on the auto's panel and be
dropped; `static/carry.mjs` holds it back and hands it on, unless the model
is changed on the auto panel. Every other control follows the panel exactly,
so resetting one on an auto takes effect (merging everything once let a
reset flag version come back). `app.js` is a module for that import.
Flagging an auto works as on any baseline; its rows are never reversed.

Fields are listed by `FIELD::NAME` (`msdata.field_names`, arcae), with the
`FIELD_ID` as the option value; the zarr stays keyed by ID. If the MS cannot be
read the menu falls back to IDs.

The grid and the histogram sit in two equal columns of one CSS grid, and the
histogram PNG is square, so the two render at the same size.

The waterfall title carries the baseline length: the distance between the two
`ANTENNA::POSITION` rows (ITRF metres), read once per MS with arcae
(`msdata.baseline_length`). Its time axis is labelled in UTC; pixels stay in
slot coordinates, since flagging selections use them.

The heatmap ships one JSON blob (`#grid-data`: antenna names, the χ²/dof
matrix, antenna positions) rather than attributes on every cell. `app.js`
reads it for:

- **the hover tooltip** at the cursor, mirrored in the readout under the grid:
  names with antenna numbers (the grid index is the `ANTENNA` row, since
  `chi2` records every antenna), χ²/dof, baseline length. A custom element,
  not `title=`, which shows only after a delay;
- **arrow-key navigation**: up/down change antenna1, left/right antenna2,
  skipping cells that plot nothing (the diagonal, unless it plots
  auto-correlations);
- **following the selection.** The selected baseline is held by antenna
  *names*, since another scan can hold a different antenna set. When the
  heatmap re-renders (field, scan, bin or product) and a waterfall is open, the
  same baseline is re-fetched there, with the carried settings. This hooks
  `htmx:afterSettle`, not `afterSwap`: htmx has not wired the new cells' `hx-get`
  at `afterSwap`, so a click there does nothing.

Antenna names label the grid: slanted at 60° along the top, horizontal down the
side. They sit in a gutter and band around the square (`.grid-frame`), sized to
the cell pitch with container query units (`100cqw / --n`); the histogram pads
by the same amounts, on its right, so the two squares stay equal.

While an htmx request is in flight, `#heatmap` and `#waterfall` show a spinner
over their dimmed content (the children are dimmed, not the region, so the
spinner stays opaque). Without it, the first click showed nothing in the
waterfall area: the per-PNG spinner only exists once a panel has rendered.

**Save as PNG** renders `<body>` in the browser with `static/html-to-image.js`
(html-to-image 1.11.11, MIT, vendored like htmx so a node without internet
still works). It goes through an SVG `foreignObject`, so the page comes out as
shown, scrolled-off parts included, at `pixelRatio: 2`. The library re-fetches
every `<img>` it embeds; for the waterfall that would mean reading the MS
again, so `savePng` first swaps each loaded image's `src` for a data URL of its
decoded pixels (the original is kept in `data-src`). Printing is no substitute:
browsers drop background colours by default, and every grid cell is one.

The histogram's axis covers the data; the χ²/dof = 1 reference is drawn only
when it falls inside, since forcing it in left most decades empty on
uncalibrated data.

## Loading feedback

Three layers, because the slow part is not always an htmx request:

- `#busy`, a bar across the top, is the `hx-indicator` for every htmx request
  (set once on `<body>`, inherited). It also stays lit while any `.plot.loading`
  exists (`body:has(...)`), since the waterfall's first block is the slow part and its
  panel is usually below the fold when a cell is clicked.
- The region a request will replace (`#heatmap`, `#waterfall`, `#selectors`)
  is dimmed between `htmx:beforeRequest` and `htmx:afterRequest`.
- The histogram PNG is not an htmx request. Its `<img data-plot>` sits in a
  `.plot.loading` wrapper showing a spinner; `app.js` `fetch`es it on
  `htmx:afterSettle` and sets a blob URL, so a failure's JSON detail arrives
  with the response (an `onerror` handler used to re-request the URL to read
  it). The canvas waterfall fetches its own blocks and clears its wrapper's
  `.loading` when the first one is drawn. An overview displays the scan
  layout immediately and reports progress within the panel.
- Cells and panel controls share `hx-sync="#waterfall:replace"` so a new
  request cancels the previous one across grid replacements. During scan
  navigation, the browser disposes of the previous edit tool and disables
  the old grid until the new heatmap settles. The selector form's `load`
  trigger loads the heatmap once.
- Changing field, spw or scan re-renders the selectors (`/scans`) and resets
  the waterfall to follow the summary. Product and scale are kept when available.

Static URLs carry `?v=<digest of the static files>`. `StaticFiles` sends no
`Cache-Control`, so browsers cached the stylesheet heuristically and served
the old one with new HTML after an upgrade: no indicators, an unsized
histogram.

The selected cell keeps an outline (`.selected`) across heatmap re-renders.

## Manual flagging (write path)

Design: issue #16, implemented in full (steps 1-5). Source: `web/flagging.py`, the `/flag*` routes in `app.py`,
and the selection tool in `static/wf/` (see "Selection on the canvas"). Terms
(selection, pending selection, edit, action, scope, backup) are in `GLOSSARY.md`.

- **Selections are polygons** in the waterfall's (time slot, channel) data
  coordinates; a rectangle is four vertices. `rasterise` selects a cell when
  its centre `(i, j)` is inside, by even-odd, with half-open edges, so a
  rectangle around slots `t0..t1` and channels `c0..c1` has corners at
  `t - 0.5` / `c + 0.5`. The server's mask is what is written; a client preview
  must use the same rule.
- **`POST /flag`** takes `{field, spw, scan, p, q, product, vertices,
  correlations, baselines, antenna, action, gtable, flagversion, dry_run}`: the
  polygon plus the panel's settings it was drawn on. `baselines` is the
  scope (step 4): `baseline` (the default, the panel's), `antenna` (every
  baseline of `antenna`, an index that must be `p` or `q`, else 400; its
  auto-correlation included) or `all` (every row of the scan, autos too).
  Every baseline of a scan shares its time grid and channels, so the same
  mask applies to each; wide scopes stay inside the scan.
  `msdata.scope_rows` finds their rows and marks each `reversed` when it is
  stored the other way round from how xarray-ms presents its baseline. `correlations` is `all` (the default: one flagged
  correlation should flag them all) or `product`, the correlations the plotted
  product is formed from, by the waterfall's own rule
  (`msdata.product_correlations`): XX and YY for I, and all four for
  anything corrected by a full-Jones gain table. An unset `gtable` means the
  term `chi2` used, as on `/waterfall`; it must be on the allow-list (403),
  and a term that is not a gain table is a 400. `flagversion` is ignored:
  an edit drawn over a saved version or "none" applies to, and is counted
  against, FLAG (current), and the panel says so. (It was refused with 409
  until unflagging, which needs to see the cells it clears.) Rows are found with
  `msdata.baseline_rows` and mapped to
  slots with `msdata.slot_index`. It returns the baseline's rows stored either
  way round plus a `reversed` mask; on reversed rows the chosen correlations
  are permuted by `msdata.reversed_correlations` (XY ↔ YX, RL ↔ LR), since
  `corr_idx` is in the waterfall's (converted) order. The flag-version
  reader applies the same permutation, so a saved version and the live FLAG
  agree. A test flags XY on a baseline stored both ways at alternate times.
  `FLAG_ROW`
  is only ever set (`FLAG_ROW | all(FLAG)`); recomputing it as `all(FLAG)`
  used to unflag rows flagged through FLAG_ROW alone. 403 without
  `--allow-flagging`; 400 for an empty or unformable selection; 422 for
  fewer than three vertices or a negative antenna index; 503 while the backup
  is being written.
- **Backup.** Before any write, FLAG and FLAG_ROW are saved as a CASA flag
  version, `surfvis_before_<UTC to the microsecond>` (seconds alone let two
  sessions collide). `serve --allow-flagging` starts it in a background
  thread at startup: copying the column takes minutes on a large MS (about
  335 M cells/s, so ~50 min for 8 h of 32k-channel MeerKAT data), far too long
  for one HTTP request. Writes answer 503 until it is done, `/flag/state`
  reports `backup_state`, and a failed backup disables writing. `Flagger`
  used directly takes it synchronously on the first write. It is written via `Table.from_descriptor` with the
  source's column descriptors, copied one `DATA_DESC_ID` run at a time in
  ~256 MB chunks. Keep arcae's `_c_order` hint in the descriptor: without it
  a tiled FLAG column's fixed cell shape is read transposed and the copy fails.
  TaQL `SELECT ... GIVING ... AS PLAIN` was rejected: it copies every subtable
  and labels the result a Measurement Set.
- **Unflag** (`action: "unflag"`; `flagging.ACTIONS`). An edit has an
  action; an unflag edit records the cells it turned *off* (`cells & FLAG`)
  in the same `Edit.changed` masks, and in `row_set` every row the
  selection reaches whose FLAG_ROW was set: `_baseline_flags` ORs FLAG_ROW
  in, so leaving it would hide the cleared cells. `Edit.on(undo)` says which
  way `_put_cells` goes: a flag edit applies by setting and undoes by
  clearing, an unflag edit the reverse, and the clear path's FLAG_ROW
  recompute (`all(FLAG)`) is then exactly "cleared" on apply. `changes` counts
  cells as a waterfall shows them (`FLAG | FLAG_ROW`): newly flagged ones
  for flag, flagged ones for unflag. The journal and the audit log carry
  `action` (absent means flag, so older journals still recover), and
  `recover` restores an edit's cells to before it was applied:
  `on=edit.on(undo=True)`. Unflag edits mark heatmap cells stale like flag
  edits, except one that cleared only FLAG_ROW: chi2 counts FLAG alone, so
  its audit entry has `flag_changed: false` and `stale_cells` skips it.
  Descriptions start `unflag `. Two consequences of clearing FLAG_ROW on
  every reached row: `changes` counts only selected cells, though such a
  row's other channels and correlations, where FLAG is clear, also stop
  showing flagged; and undoing an unflag sets FLAG_ROW again even if
  another tool has since unflagged cells of that row (undo restores the
  row as the edit found it). A server older than unflagging would recover
  an unflag's journal as a flag edit (completing, not rolling back, the
  unflag).
- **Undo** (`POST /flag/undo {"id": n}`) reverts exactly the cells edit `n`
  changed, reading the rows as they are now, and recomputes (flag) or sets
  again (unflag) FLAG_ROW only on the rows that edit changed it on. The stack is shared by every tab, so `n` must
  be the most recent edit (409 otherwise, and when empty): a button showing
  an older edit cannot undo another tab's newer one. Edit ids are
  microseconds since the epoch, so they are unique across restarts too.
  Apply, undo and `/flag/state` report each edit's `Edit.summary()`: id,
  description, field, spw, scan, `antennas` (the panel's baseline, in the
  waterfall's order), `scope`, `scope_antennas`, `baselines` and cell
  counts. One selection is one edit and one undo, whatever its scope. An
  edit records the cells it changed, not row snapshots: snapshots both wiped
  later writes by `flag-chi2`, CASA or another server, and cost ~59 MB per
  MeerKAT baseline-scan. It holds them as a bit mask over (its rows, the
  selection's channel range, correlation), zlib-compressed per chunk of
  rows (`Edit.changed`): cell indices cost 12 bytes per cell, hundreds of GB
  for a full-band rectangle over every baseline of a MeerKAT scan, and the
  mask of a polygon compresses to almost nothing. Reads and writes go in
  chunks of `CHUNK_CELLS` (2^24) and touch only the selection's channels
  (arcae takes a channel index); FLAG_ROW needs the rest of a row, read only
  for rows the selection leaves fully flagged within its channels. A test
  pins that a 37-cell chunk size writes what one chunk does. FLAG_ROW is set
  only on rows the edit changed: a row already fully flagged in FLAG but not
  FLAG_ROW (as many flaggers leave one) used to get FLAG_ROW, which undo
  then kept, across a whole scan for scope `all`. An apply that would change
  nothing is refused (400). A journal in step 3's format (cell indices) is
  still recovered.
- **Dry runs on wide scopes.** A full-band rectangle over every baseline of
  a MeerKAT scan is ~1e11 cells: reading FLAG to count it takes minutes,
  twice (dry run, then apply). Above `DRY_RUN_CELLS` (2^26) a dry run
  returns the cells selected with `changes: null` and the button
  reads "Flag up to N cells"; the apply reports the real count. Dry runs do
  not take the `Flagger` lock, and the browser aborts a superseded one.
  `baselines` counts those with rows in the selected slots. The stack is per process; the backup version is the durable
  fallback. `GET /flag/state` lists the edits. Apply and undo share one
  idempotent operation, `_put_cells(table, edit, on)`; the API's count is
  `changes` (it was `newly_flagged` before unflagging).
- **Crash safety: the journal.** casacore flushes a TiledShapeStMan (where
  real MSs keep FLAG) by truncating its header file `table.f<n>` (`O_TRUNC`)
  and writing it again, and fsyncs neither the header nor the tiles (strace).
  Killed in between -- reproduced with strace fault injection through the
  real `Flagger` -- the header is empty and neither casacore nor arcae opens
  the MS. A flag write leaves that header byte-identical (tiles are rewritten
  in place), so a copy taken just before the write restores it exactly. So
  `Flagger._write`: (1) writes `<ms>.flagversions/surfvis_journal/` -- the
  edit's rows, changed cells and FLAG_ROW rows, plus copies of the
  `table.f<n>` files (up to 64 MB, i.e. headers, not SSM data) of the storage
  managers holding FLAG and FLAG_ROW -- fsynced, built under a temporary name
  and renamed into place; (2) writes; (3) fsyncs every file of those storage
  managers and the MS directory; (4) retires the journal (renamed aside, then
  deleted). Even with a read handle held open (as xarray-ms does), casacore's
  flush happens inside `putcol`, never after `close` returns, so the window
  is fully covered. `flagging.recover(ms)` runs at `serve --allow-flagging`
  startup, before the backup: if the MS does not open it puts the saved
  headers back (keeping the files as found in `found/`), then puts the
  journalled cells back as they were before the edit (cleared for flag,
  set for unflag) -- which rolls back an apply and completes an undo -- and
  is itself safe to interrupt. A write that raises in-process runs the same
  recovery at once; if that fails too, `Flagger.broken` is set and writes are
  refused until a restart. 25 random `kill -9`s during a stream of edits (7
  of them mid-write) left every MS openable and no edit half-applied.
- **Another process's lock is refused, not waited on.** casacore makes a
  writer wait without limit for another holder of the table lock --
  including an idle python-casacore or CASA session that has read the MS,
  since auto-locking hands a lock over only when the waiting process
  registers a request in `table.lock` (all of arcae's `lockoptions` behave
  the same). A foreign *write* lock blocks reads too. So `Flagger.apply`
  (dry runs included), `undo` and `_write` first call `wait_unlocked`:
  `lock_holder` asks the kernel (`F_GETLK`, 64-bit Linux `struct flock`)
  which other process would block a lock on **byte 0** of `table.lock`
  (exclusive, or shared for a dry run), never reporting this process's own.
  Byte 1 is casacore's "table is open" lock, held shared by every process
  with the table open (arcae, xarray-ms, another `serve`, a running `chi2`)
  and blocking nothing; probing the whole file refused every write while any
  of those ran. It polls for `LOCK_WAIT` (5 s) for holders about to finish,
  then raises `MSLockedError` naming the pid and its command line (or
  "possibly on another host" when NFS or a container hides it), which the
  routes return as 409. Nothing is journalled, written or logged. Where
  fcntl locking is unavailable (NFS without lockd, Lustre without flock) it
  reports no holder. A lock taken between the check and the write still
  waits, inside `msdata.writing`, so waterfalls wait too until it is
  released. Waterfall reads do not check: under a foreign write lock they
  wait.
- **Audit log.** Every apply, undo and recovery rollback appends one JSON
  line to `<ms>.flagversions/surfvis_flags.jsonl` (fsynced), so a session's
  manual flags can be reviewed or replayed. An apply records time, user@host,
  edit id, backup, field/spw/scan, scope and its antennas, the panel's
  baseline, product, correlations, vertices, the slot and channel ranges and
  their UTC/MJD times and frequencies, and cell counts; undo and rollback
  name the id. The line is written after the storage managers are fsynced
  and before the journal is retired, and the journal records the edit's id
  and whether it was an apply or an undo: recovery from a crash after the
  line appends `rollback` (or completes the undo and appends `undo`), so the
  log never claims an edit the MS does not hold. A failed log write fails the
  edit and puts it back.
- **Stale cells.** Staleness is per cell. `Chi2Store.cell_times` is when each
  cell's χ² was computed: the group's `computed` array, else its `created`,
  else (an older zarr) the group directory's mtime, which is when `chi2`
  wrote it, so an edit made while it ran is missed. Not the root's mtime:
  every recompute re-consolidates at the root, which used to clear every
  other scan's stale marks. An audit line's `unix` is stamped when the write
  is complete (FLAG written and fsynced), not when the edit was built: a
  recompute that started during a slow write read the old FLAG, yet was
  newer than the edit's stamp, and its cells passed as fresh. `flagging.stale_cells` walks the
  audit log: a cell is stale if an edit touching it was applied after the
  cell's time and is still applied, or applied before and undone (or rolled
  back) after it; an apply and its undo both after cancel. The diagonal is
  never stale (autos have no χ²). All of this relies on `chi2` and `serve`
  sharing a clock. `GET /stale` returns `{edits, cells (upper triangle),
  recomputed, can_recompute, why_not, note}`, also embedded in `#grid-data`.
  The server supplies the same note for initial display and later updates.
  In All scans it lists which scans can be recomputed individually and
  which need a fresh `chi2` run. A read-only server offers only the latter.
  `static/stale.mjs` supplies markers for both triangles, the button label
  and the provenance line. `app.js` applies them on every
  heatmap render and fetches `/stale` again on `surfvis:flagged`, which
  `flagtool.mjs` dispatches after an apply or undo. Reading the log rather
  than the process's stack means edits by other sessions and from before a
  restart count. A read-only `serve` shows them too.
- **Recompute** (step 5): `POST /recompute {field, spw, scan}` forms the
  scan's stale cells again and writes them into the zarr, in a background
  thread, one job per server (`GET /recompute/state`: state, cells,
  rows_done/rows_total, error). Needs `--allow-flagging` (403): it writes.
  409 when nothing is stale, a job is running, or the group cannot be
  recomputed (`Chi2Store.recomputable`: per-chunk stores, or attrs missing
  `rcol`/`wcol`/`fcol`/`corr_labels`). `web/recompute.py::cells` follows
  `chi2`'s recipe, not the waterfall's: the zarr's columns, model, gains and
  products, read by row with arcae in chunks, formed by
  `utils/products.form`, `|r|^2 w` over samples unflagged in **FLAG only**
  (FLAG_ROW ignored, as `chi2` does), rows as stored (a baseline stored both
  ways contributes both orientations, as in `chi2`), and `1/σ²` computed in
  the column's float32 for `SIGMA_SPECTRUM` (float64 differed from `chi2` by
  1e-8). Tests pin agreement with `chi2` to 1e-9 for plain residuals, gains
  with Stokes I and V, random weights, `SIGMA_SPECTRUM` and reversed rows.
  Each pair of group indices is mapped through antenna names to MS row IDs
  before selecting baselines. Gains use MS antenna order. The result retains
  the group's pair order even if that scan omits or reorders antennas.
  Every product is recomputed for the stale cells.
  `Chi2Store.write_cells` sets both triangles of `chi2` and `counts`, stamps
  the cells' `computed` with the time the job **started** (before it read
  FLAG, so an edit made meanwhile stays stale; taken under the `Flagger`
  lock, so never mid-write), bumps `recomputed_cells`, records
  `recomputed_ms` (serve's `--ms` need not be the zarr's `ms`),
  and re-consolidates. Adding `computed` goes through xarray (for its
  dimension names), whose append mode replaced the group's attrs: they are
  saved through zarr and put back. `computed` is written last, so a kill
  mid-write leaves the cells stale, to be recomputed again (a heatmap read
  between the `chi2` and `counts` writes can see a mixed cell, still marked
  stale). The browser polls the job by its id (another tab's job or a
  restart ends the poll and re-enables the button). On completion it
  refreshes the heatmap and histogram if the current summary contains
  that scan, including All scans. It waits for any pending navigation
  and ignores responses for a superseded grid, even on the same scan.
  The waterfall stays in place. `--imagesout` PNGs are unchanged.
- **Never open a possibly broken MS in the server process.** `_opens()`
  probes in a child process: a failed arcae open of the broken MS left a read
  lock in casacore's in-process lock registry (`FileLocker::acquire` waits on
  a condition variable, not fcntl), and the recovery write then hung, in 5 of
  8 runs.
- **Exit waits for a write in flight.** An atexit handler takes each live
  `Flagger`'s lock (up to 120 s): FastAPI runs the write in a daemon worker
  thread, which Ctrl-C does not interrupt but interpreter exit would kill.
- **The backup is written as `.flags.<name>.partial`**, fsynced and renamed,
  and only then listed in `FLAG_VERSION_LIST`, so a backup cut short never
  looks usable.
- A write is wrapped in `msdata.writing(ms)` and clears nothing: no cache
  holds FLAG (see "Plane cache"), so the next waterfall reads the new flags
  by row (about 0.03 s on com08) and keeps the open partition and the cached
  plane. On exit `writing` records the MS's new storage fingerprint as seen,
  so `_open` does not take the write for another program's rewrite and
  rebuild the scan (it did, 24 s per edit on the ESO137-006 MS). If the
  fingerprint had already moved before the write, that change is left for
  `_open` to find. `_open`'s fingerprint check takes the same lock, so a
  request never sees a half-done write of ours.
- `Flagger` serialises apply/undo with a lock: FastAPI runs sync routes in a
  thread pool.

## Stopping `serve` (`web/server.py`)

`serve` runs over ssh, so a dropped connection (SIGHUP), Ctrl-C (SIGINT) and
`kill` (SIGTERM) must all stop it within seconds and leave no process behind.
uvicorn alone did neither: it ignores SIGHUP, whose default action killed the
server mid-write with no cleanup, and on the others it waited without limit
for open requests, after which the interpreter waited for every non-daemon
thread (anyio's request workers, the scan warm-up). One waterfall read of a
large MS kept a "stopped" server alive for minutes.

`server.run` maps SIGHUP onto uvicorn's graceful shutdown, gives open requests
`GRACE` (3 s), then calls `app.state.shutdown`: a recompute stops at its next
chunk without writing, and a zarr write or flag write in progress finishes
however long it takes (it says so on stderr), with both locks then held so
none starts. Then `os._exit`, the only way past a worker thread blocked in a
read; reads lose nothing. A signal during that wait exits at once, leaving
the interrupted flag write to the journal. Under `nohup` (SIGHUP already
ignored) a hangup stays ignored. The MS probe child (`flagging._PROBE`) sets
`PR_SET_PDEATHSIG` itself, so it dies with the server even on SIGKILL; a
`preexec_fn` would be unsafe in the threaded server. `tests/test_shutdown.py`
runs the real command with a request in flight and sends each signal, checks
nohup, and kills a probe's parent. `--reload` (development only) still runs
plain `uvicorn.run`, so it has none of this.

## Profiling (`serve --profile DIR`)

`web/profiling.py`. Off by default, and then a `span()` costs one context
variable lookup. With a directory:

- `ProfileMiddleware` gives each request a span list in a `ContextVar`.
  Starlette copies the context into the worker thread a sync route runs in, so
  `span()` / `@timed()` anywhere in `msdata`, `store` or `app` lands on the
  request that caused it. Spans nest (indent = depth) and are listed in the
  order they *finished*, so a parent follows its children.
- Each response carries `Server-Timing` (the browser's network panel draws
  it); one block per request goes to stderr and a JSON line to
  `DIR/spans.jsonl`. `python -m surfvis.web.profiling DIR` totals by span.
- Routes are wrapped in `@profiling.cprofiled`, which runs cProfile in the
  route's own thread (cProfile sees only the thread that enabled it) and dumps
  `DIR/<time>-<route>.prof` when the request took over `SLOW` (1 s). One
  profiler at a time: an overlapping request just isn't cProfiled.

Start with `--profile DIR --no-cprofile` to measure latency without
tracing Python calls. The JSON log separates dataset setup (`TASK startup`)
and background partition opens (`TASK warm`) from requests. Each line
records its query, status, total, nested spans, counters and whether
cProfile ran. A warm-up can overlap HTTP requests. Summed durations
measure work across requests and can exceed wall time.

`python -m surfvis.web.profiling DIR` groups routes by median, maximum
and total duration. A request that missed the plane cache at least once
is a miss even if a second lookup hit. The span table ranks by `self s`,
excluding direct children. `total s` includes them. `outside spans` is
the remainder of each request or task. Repeated spans are combined in
the response header and grouped by name and depth on stderr. The JSON
log keeps each call. `TASK preload selection` selects the pooled outliers,
and `TASK preload` tracks each background scan. `scan read slot` measures
queueing at the shared miss limit. `baselines_read` counts the pairs read
from the main visibility column, including additional pairs. The cache
counts `prefetched_planes`, `prefetch_hits` on first use, and
`prefetch_skipped` if viewed planes leave no room. A failed batch retried
for just the requested pair increments `batch_fallbacks`. A disconnected
request detected before starting an MS read increments `cancelled_reads`
and records HTTP 499.

- Compare `zarr: open group`, `zarr: scan totals`, `stale markers` and
  `render template` on the first and repeated heatmap.
- For a new baseline, compare `open_partition`, `open_partition: wait`,
  the column reads, masking, product formation, reduction and encoding.
  On hits, look at the separate arcae table and FLAG/FLAG_ROW timings.
  `flag writer wait` times admission to the live overlay, `flag read slot`
  times the concurrency limit, and `preload yield` measures time spent
  giving interactive waterfall requests priority.
- Counters include plane hits, misses, evictions and bypasses (over budget
  or disabled). Byte counts describe the arrays returned and the response
  body. Physical disk reads can be much larger due to MS tiling.
- In the browser console, enable debug messages and filter for `[surfvis]`.
  Each successful band reports milliseconds. `toHeaders` includes
  `server`. `body` measures the wait for the remaining response,
  `decode` parses it, `waitForOrder` measures waiting for earlier bands
  after decoding and `render` covers canvas commands up to the
  return from drawing. `elapsed` starts with the current batch of visible
  bands. `transfer` reports the response Content-Length and `bytes` the
  decoded length. The server counts these as `transfer_bytes` and
  `block_bytes` across waterfall requests. Browser measurements stay in the console.

Requests are only printed when they finish, so a watchdog thread reports any
request running longer than `STUCK` (10 s), every 10 s, with the spans it is
inside; `kill -USR1 <pid>` dumps every thread's stack via `faulthandler`.
`templates.TemplateResponse` is wrapped as a `render template` span. cProfile
roughly doubles pure-Python time (Jinja especially), so read totals from a
`--profile` run as upper bounds.

First finding, on com08: the first `/waterfall` hung for over ten minutes in
`data_group` → `open_datatree` (see "xarray-ms facts" above), and opened it
twice. Fixed by not opening the datatree at all.

Second round, same MS (10.9 M rows, 64 antennas, 9 secondary columns):

| Cost | Where | Now |
|---|---|---|
| 4.6 s per heatmap | `render.cell_colours` called the matplotlib norm per cell, through numpy masked arrays | one vectorised call; a test pins it matches `to_hex(cmap(norm(v)))` cell for cell |
| 7.5 s x 2 per waterfall | `baseline_rows` ran a TaQL query over the whole main table, twice when the click was in the unstored order | `scan_rows()` reads (ANTENNA1, ANTENNA2, ROWID, TIME) for the scan once; `baseline_rows` selects from it |
| 37 s per scan | `open_partition`: 22.6 s building xarray-ms's structure (once per MS; 15 s of it partitioning the rows), 14.4 s `secondary_variables` row-shape `np.unique` per column (every scan) | hidden: `/heatmap` warms its scan in the background |

**Scan rows** are keyed on `table.dat`'s mtime and size, not the storage
fingerprint, and `invalidate()` leaves them: rows only move when `table.dat` does.

**Warm-up.** `/heatmap` calls `msdata.warm()`: one worker thread opens the
partition and builds the xarray-ms index while the heatmap is on screen. Only the
latest request runs (a queued one that was overtaken is skipped), so flicking
through scans does not queue reads. `create_app(warm=False)` turns it off.
With profiling on, the `TASK warm` query identifies the field, spw and scan.

**Coalescing.** `msdata._Coalescer.hold(key, what)` gives `_open`,
`scan_rows` and `cached_plane` a per-key lock, so a request that arrives while
the warm-up is reading waits for it instead of repeating it; the wait shows as
`<what>: wait` (only when it actually waited).

**Third round: the row-shape check is gone upstream.** On the full
ESO137-006 MS (10,876,320 rows, 64 antennas, 2016 cross-correlation baselines,
1024 channels, 2 correlations, 24 scans of about 453,600 rows, and 16 secondary
columns, all `TiledColumnStMan` FixedShape), cProfile of reopening one scan
with 0.4.0a12 gave 25.0 s, 24.6 s of it `np.unique` in `secondary_variables`.
(The 14.4 s above was an earlier, unexplained figure.) xarray-ms #183 replaced
the sort with a comparison against the first row and reads one row's shape
for FixedShape columns: with 0.5.14, which carries the same code, the reopen
took 0.06 s and the first open 23.1 s instead of 48.2 s. surfvis now pins the
write-support commit that carries it.

**Earlier single-scan measurements** (com08, ESO137-006, profiled 2026-11-26): a
plane-cache hit 26 ms; a new baseline in a warmed scan about 5.8 s, all of it
the two complex column reads (about 2.9 s each; FLAG 0.05 s); changing
model, flag version or product about 2.7-3 s (one read). The reads are slow
because of the MS's tiling, not surfvis: `CORRECTED_DATA` is a
`TiledColumnStMan` with tiles of 2 corr x 16 chan x 4096 rows (1 MB),
`MODEL_DATA` 2 x 2 x 4096, and one baseline's rows are 2016 rows apart, so a
baseline over a scan touches thousands of tiles to return 3.7 MB. The
warm-up costs 23.7 s to open the first partition (xarray-ms's structure, once
per MS) and 9.4 s for the scan's row query.

**Flag writes no longer reopen.** The flagger used to call `invalidate()`
after every write, which cleared xarray-ms's multiton, so the next waterfall
rebuilt its structure and reopened the scan -- about 24 s on that MS. Now a
write, an undo or a switch of flag version costs one FLAG read for the
baseline: 0.03 s warm, 0.23 s cold, plus 0.01 s to open the table (com08).

## Colour scaling

Default is **log**. chi-squared/dof spans orders of magnitude, and on a linear
scale one bad baseline renders every other cell black — which defeats the point
of looking at the grid. The same applies to the histogram: linear bins collapse
the bulk into a single bar, so log bins follow the log norm. `geomspace`
keeps both extrema exactly, including the highest outlier. `robust` (2nd-98th
percentile) and `full` remain available; note that `robust` is degenerate when
there are few antenna pairs, since the 98th percentile lands inside the
outliers.

## The fork deadlock

`core/chi2.py` builds its `ProcessPoolExecutor` with an explicit **spawn**
context. `dask.config.set(pool=ThreadPool(...))` has already started threads by
that point, and forking a process with live threads deadlocks the children —
the parent sits in `as_completed` forever. This was reproducible on every run
before the fix.

Spawned workers re-import matplotlib, so `utils/plotting.py` forces `Agg`.
Otherwise a forwarded `DISPLAY` selects TkAgg, and when the X connection drops
(a closed SSH session under `screen`) every worker dies on an XIO error and the
parent raises `BrokenProcessPool`.

## Testing

`tests/fixtures/ms.py` writes a real Measurement Set with python-casacore, small
enough to build in well under a second. Three subtables have to be populated or
xarray-ms refuses to construct the MSv4 view: `FEED` (validated against
`ANTENNA1`/`ANTENNA2`), `STATE`, and the `FIELD` direction columns
(`PHASE_DIR`/`REFERENCE_DIR`/`DELAY_DIR`). The fixture plants an inflated
residual on one baseline, and the tests follow that outlier all the way to the
rendered grid. Its columns are mutually consistent --
`DATA = G_p MODEL_DATA G_q^H + RESIDUAL` and
`CORRECTED_DATA = inv(G_p) DATA inv(G_q)^H`, with diagonal gains varying in
time, channel and antenna -- so the corrections are checked exactly.
`write_gain_table` writes those gains as a QuartiCal term and
`add_flag_version` writes a CASA flag version.

Tests skip cleanly without the `[full,web]` extras; `tests/conftest.py` carries
the `needs_ms` / `needs_web` markers.

## Canvas waterfall

The page no longer shows `/waterfall.png` (the route is kept, unused by the
page). `templates/_waterfall.html` renders a `.wf` root with a `<canvas>`;
`app.js` imports `static/wf/widget.mjs` on `htmx:afterSettle` of `#waterfall`
and calls `mount(root)`.

### All scans and single-scan navigation

The two antenna menus use the same cell click as keyboard navigation. Expand
hides the grid and histogram, leaving their controls and selection active.
The waterfall menu submits `wf_scan`, a scan number or `all`. It defaults to
the top `scan` selection and persists across baselines until that selection
changes. Older `overview=true` requests still open the overview.
The overview covers `Chi2Store.scan_numbers(field, spw)` in actual start-time
order. Missing partitions are listed. A scan matching multiple partitions
is ambiguous and rejected.

- Starting a panel request immediately retires the previous edit tool.
  A failed request replaces the panel with a retry hint. Failure to load
  the selectors or heatmap clears both summary plots and hides the baseline
  picker until a new selection succeeds.
- `/waterfall` embeds the channel frequencies and per-scan UTC times in
  `.wf-layout`. `msdata.waterfall_layout` reads the existing MS structure
  via `CommonStoreArgs` and the open dataset's encoding. This depends on the
  pinned xarray-ms backend. If the MS lacks the selected scan, another scan
  supplies the layout and menus while the selected matrix still defines
  antenna names and defaults. The 32-entry
  partition cache holds lazy datasets.
- A plane keeps a copy of one column of the partition's `row_map` and
  the corresponding `flipped` entries. This allows `_baseline_flags` to
  skip negative rows and swap cross-hands after partition eviction. Boolean
  indexing gives arcae writable row IDs. Missing row slots are grey on
  the canvas even with the overlay off. Only the writer and recompute
  still need the separate TaQL scan index.
- `static/wf/bands.mjs` lays out consecutive slot ranges, compressing
  time between scans. It clips a viewport to each visible scan, translates
  slots to local indices and apportions vertical pixels. Each request to
  `/waterfall.bin` carries the reference `scan` for antenna names and recipe,
  plus `band` for the actual MS scan. Each band uses that scan's own gains.
  The binary format still has a JSON header, float32 values and uint8 flag
  fractions. The header includes `scan`, `missing_slots` and a `data_stamp`
  for the MS generation and gain table modification time. `meta=true`
  still supplies times and frequencies for other callers.
- `--overview-bins` sets a target across the visible bands. Zero (default)
  and views containing just one band use the original screen resolution.
  For larger overviews the widget scales the time and channel budgets down
  together, with at least one bin per scan. The usual peak, circular mean
  and flag fraction rules still apply. The server negotiates gzip for
  binary blocks of at least 1 KiB and sends the smaller representation.
- The canvas pipelines up to `--scan-concurrency` visible band requests
  (default 2, range 1–6). Each worker takes its next job as soon as a
  fetch finishes. `readBands` yields results in selection order,
  starting with the selected scan when visible, so network timing cannot
  change the colour scale. A new viewport aborts the in-flight requests and
  discards queued jobs. An unavailable band is
  labelled and the rest continue. The first successful band sets one colour
  range for the panel. The browser remembers this range per baseline, reference
  scan, recipe and data stamp, even when changing flag sources with that band
  offscreen. Lock colours retains the limits across baselines until
  unlocked or the field, spw or quantity changes. Flag overlay repaints locally.
- Wheel zoom follows the cursor on the chosen axes. Shift-drag or middle-drag
  pans. Reset view or `0` restores full extent. The viewport survives baseline
  changes, separately for the overview and individual scans. After 150 ms of
  rest the widget requests visible blocks at screen resolution subject to
  the optional multi-scan bin budget. A new batch
  or panel aborts old fetches and drops queued reads. The server checks
  for a disconnect after waiting on a batch or a read slot. An MS read already
  running in a server thread can still finish.
- Clicking a band changes only the waterfall. The heatmap and histogram
  retain their original scope. A single-scan waterfall resolves flag indices
  by antenna name in the displayed scan, including when the summary uses a
  different order. The overview omits `data-flag`, drops pending selections
  and never attaches the selection tool. All edits stay within a single scan.

### Selection on the canvas

Step 3 of #16. With `--allow-flagging` the panel carries `data-flag` (the
JSON `/flag` needs: field, spw, scan, p, q, product, gtable, flagversion) and
`data-names`, and `widget.mjs` imports `flagtool.mjs`.

- **Gestures** (`selection.mjs`, plain left button only): drag makes a
  rectangle snapped outwards to the cells it touched (`dragRectangle`); clicks
  add polygon vertices; clicking the first vertex (8 px), double-clicking or
  Enter closes it. A closed shape is a **pending selection**; only a second
  Enter or the button applies it. Backspace drops a vertex, Esc cancels, a
  new press replaces a pending selection -- except the second press of a
  double-click on the first vertex (500 ms, 8 px), which once threw away the
  polygon it had just closed.
- **Never one key press from drawing to writing.** Key auto-repeat (`e.repeat`)
  and modified keys are ignored: holding Enter used to close a polygon and,
  once its count arrived, apply it. A canvas press blurs the focused control
  (pointerdown's `preventDefault` otherwise left focus on, say, the
  checkbox, which swallowed Enter and Esc), and buttons blur after a click,
  so Enter cannot also click a focused button.
- **Preview and count.** `select.mjs::rasterise` is a port of the server's
  rule returning row spans (a full mask is 15 MB at 32k channels); the same
  expression in the same order, pinned by 206 cases Python writes to
  `tests/js/rasterise_cases.json` (thirds, tenths and integers nudged by
  1e-3 catch a reordered interpolation, which plain integer cases did not).
  Counts come from a `/flag` dry run, which also returns the correlation
  names for the label. No cells, or a failed count, leaves nothing to
  confirm. Changing "all correlations" or "baselines", or undoing,
  re-counts. A wide scope's label adds `· N baselines`, and the undo label
  names the scope.
- **Scope menu** (`.wf-scope`): "this one", "every baseline of" each of the
  panel's antennas (one on an auto panel) and "all baselines". It has no
  `name`, so it is neither part of the panel's form nor carried: every
  panel starts at "this one", so a wide scope cannot follow you to the next
  baseline. A carried pending selection is still carried; it is the scope
  that resets.
- **Action toggle** (`.wf-action`, Flag | Unflag, or the `u` key, which
  is ignored on auto-repeat and with modifiers). Switching never writes; with
  a selection pending it re-counts, and the confirm button stays disabled
  until the count is for the current action (`dry.action === action`).
  Unflag draws the selection in cyan (`COLOURS`) and colours the toggle and
  confirm button to match (`.wf[data-action="unflag"]`); labels say
  "Unflag N flagged cells" and "Undo unflag of ...". A panel starts on flag,
  except that a carried pending selection brings its action: otherwise
  arrow, Enter would flag on the next baseline the patch being unflagged.
  Switching with nothing pending does not change a carried, already applied
  selection's action. `u` and `U` (Caps Lock) both switch.
- **After apply or undo** the waterfall re-fetches in place (`api.reload`),
  keeping zoom and colours. It discards the old pixels and request signature
  immediately so a zoom or reset interrupting that read still gets fresh
  flags. Editing resumes once the read succeeds. If it fails, Reset view
  retries. An undo of another baseline only reports.
- **Carrying.** A pending selection is module state in `flagtool.mjs`, carried
  to the next panel of the same (field, spw, scan) and shown pending there
  (with a fresh count); it is kept after an apply, so arrow, Enter, arrow,
  Enter flags one patch across baselines. Esc or a new gesture discards it.
  Either scan selector drops it immediately, even when the destination fails
  to load or lacks the baseline. While a shape is being drawn the panel has
  `data-drawing="1"` and `app.js` ignores the arrow keys.
- **Any flags shown.** Drawing works whatever the flags menu shows ("none"
  is how one sees what to unflag); the status line then says counts and
  edits are against FLAG (current). Confirming waits for the backup,
  polled from `/flag/state` every 3 s.
  Layers added through `api.addLayer(fn)` draw clipped to the plot area.
- **Cache:** static files are served `Cache-Control: no-cache`
  (`RevalidatedStaticFiles`), because imports between ES modules cannot carry
  the `?v=` digest.
- Save as PNG captures the canvas too (a canvas is rasterised by html-to-image).
- **Wheel units:** `wheelFactor` normalises `deltaY` by `deltaMode` (Firefox
  reports lines, not pixels) and clamps each event, so zoom feels alike across
  browsers. The widget aborts a superseded fetch, skips a refetch when the
  block on screen was fetched with the same window and bin counts (so the first
  load makes one request), and drops a drag when pointer capture is lost.

### Plane cache

`serve --cache-gib` sets the per-server limit for the least-recently-used
waterfall plane cache. The default is 0.5 GiB (512 MiB). Fractional values
are allowed and zero disables retention. The CLI passes bytes to
`create_app` directly or via `SURFVIS_SERVE_CACHE_BYTES` for `--reload`.
Each app shares one `msdata.PlaneCache` across all browser sessions and
uses it for both display and colour-limit reads. It grows on demand.
Direct callers of `msdata.cached_plane` without a cache use a separate
default cache. A plane larger than the budget bypasses the cache. The budget covers
complex values, intrinsic flags, times, frequencies and baseline row indices
including any orientation mask. Transient allocations
during formation are separate. The key is
the MS's generation (bumped by `_generation` when the storage fingerprint moves for a
reason other than our own flag write), the gain term's mtime, and the baseline and
settings (field, spw, scan, antennas, product, column, model, gtable). **FLAG is
not in the entry.** The entry's flags are only what the data implies (grid gaps,
gain flags). Independent live overlays read FLAG and FLAG_ROW concurrently.
A writer prevents admission of new live readers and waits for existing
ones to finish before writing or rolling back. Generation checks can
proceed during reads. A saved flag version bypasses the writer lock.
The canvas and PNG routes share a separate `--scan-concurrency` allowance for flag reads.
Arcae reads only required correlations unless reversed rows require a
permutation. After the initial full live colour scale, zoomed windows
read just their rows and channels. Saved versions only need that window. Selecting no overlay skips the read.
That is exact: `products.form` flags a product wherever any correlation it
reads is flagged, and the plane's values do not depend on flags. The key sorts the two antenna names while the data follows xarray-ms's order, so
the two mirrored cells of the heatmap share an entry: keyed on the clicked
order, the second cell re-read the MS (5.8 s on com08). It is **not** keyed on quantity or on the heatmap's product, so
another quantity, or the same baseline reached from another heatmap, hits the
cache, and so does a flag edit or another flag version. After `invalidate(ms)`
the next open advances the MS generation, so prior entries cannot be reused.
An entry holds the plane as complex64 and the flags as
bool, `values` is dropped: about 9 bytes per cell, so 450 x 32768 is ~130 MB and
24 scans of 225 x 1024 occupy about 48 MiB for one baseline. Colour limits are cached per quantity and plane in `_LIMITS`
(handed out as `Waterfall.limits`), whatever the flag version and beyond the
entry's eviction, so colours do not move on
zoom, on a flag edit or on a switch of flag version (what changes on screen
is the flags), and are not recomputed.

### Batched reads and preload

`Matrix.ranked_pairs` ranks finite cross-correlations by descending χ²/dof
for the upper heatmap. Pairs use sorted antenna names. A cache miss reads
the clicked pair first in a list of up to `--batch-baselines` (default 32),
filling the other slots from uncached pairs in that ranking. Auto-correlation
requests, a disabled cache or a batch size of 1 skip the additional pairs.
A missing neighbour or a padded baseline is skipped. The actual selection
uses one xarray-ms outer index per visibility or model column, so baselines
can share MS tiles. Each product is formed separately in the partition's
own antenna order with its own row indices, gaps and gains. Batch input
arrays can be freed after formation. Both data and model inputs reject
FLAG and FLAG_ROW, including in the recorded recipe used for preloading.

The server divides the retention budget by scan count and the input buffer
allowance by concurrency to limit speculative reads. The requested pair
always loads. Only the capacity left after accounting for viewed planes
can go to speculative reads. Background preloading skips a scan if even
one plane cannot fit its allowance. Admission rechecks the budget in rank
order in case another request filled the cache during I/O.
The limit on retained bytes excludes active work and library
caches. Unused prefetched planes have a separate eviction queue and move
to the ordinary LRU on first use. A viewed plane always takes priority.
Overlapping misses for one scan and recipe share a lock and recheck the
cache after waiting. A server-wide semaphore bounds concurrent miss reads
across panels. Hits bypass this queue and use the separate flag read allowance.

`--preload` starts a daemon thread for one pass across scans, using
the first field and spectral window, the first product common to all scans,
the pooled matrix ranking and its recorded recipe. The row map filters
out pairs absent from each scan before picking its batch. It shares the same
read limit and cache with interactive requests and skips the flag overlay.
Before opening each partition and before loading its planes, the preloader
waits for active waterfall requests to finish and a two-second quiet period
for follow-up bands. It checks again at read admission. A new request
causes the preloader to release its slot and recipe lock before retrying
(`preload_deferrals`). An in-flight native read runs to completion.
A scan error is reported and the pass continues. Shutdown wakes any idle
preloader and stops the pass
between scans. In-progress reads use the same process exit path as other
waterfall reads. No separate reader process is started.

The widget registers its document-level listeners with one
`AbortController` and tears them down (with its `ResizeObserver` and any
in-flight fetch) on the `htmx:beforeSwap` that replaces the panel. Until the
next keypress, an old panel used to stay reachable from a `keydown` listener,
holding its blocks and offscreen canvas.
`planes._binned` skips its padded copy when the window divides evenly.
