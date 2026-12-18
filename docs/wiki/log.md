---
type: log
title: Wiki changelog
description: Chronological record of what changed in the wiki and why.
timestamp: 2026-12-18
last_verified_commit: 32438ab
---

# Wiki changelog

## 2026-12-18 — Remote waterfalls (verified at `32438ab`)

Updated [web-app.md](web-app.md) for optional overview bin limits, compressed blocks, windowed live flag reads, reader and writer coordination, preload priority and profiling.

## 2026-12-17 — Waterfall batches (verified at `c51f826`)

Updated [web-app.md](web-app.md) with χ²-ranked prefetching, the shared cache and concurrency limits, optional startup preload, ordered browser requests and profiling counters.

## 2026-12-17 — All-scan loading and profiling (verified at `50002e0`)

- Updated [the web app](web-app.md) for lazy scan metadata, cached baseline row indices, cache invalidation after recomputes, live flag reads during edits and profiling in the server and browser.

## 2026-12-17 — Scan navigation and recomputation (verified at `2a68dd0`)

- Updated [the web app](web-app.md) for failed navigation, pending edits,
  interrupted flag refreshes and recomputing reordered scans in a combined summary.

## 2026-12-17 — Configurable waterfall cache (verified at `f478126`)

- Documented [the server cache](web-app.md#plane-cache), its memory budget
  and how `serve --cache-gib` reaches the reload worker.

## 2026-12-17 — Observation summaries (verified at `55481a6`)

- Updated [the web app](web-app.md) for pooled scan totals, histogram endpoints,
  independent waterfall navigation and scan-local flagging.

## 2026-12-15 — All-scans waterfall (verified at `6c18742`)

- Updated [the web app](web-app.md) for progressive scan bands, row-map reads,
  the byte-bounded plane cache, navigation and the single-scan editing boundary.

## 2026-12-15 — hip-cargo 0.5.0 (verified at `5bf9f57`)

- Updated [the CLI contract](cli-contract.md) for dependency checks, fallback,
  round-trip discovery, YAML help strings and on-demand branch images.

## 2026-11-29 — unflagging (verified at `8a94270`)

- **web-app.md:** edits have an action (flag or unflag); unflag clears
  FLAG_ROW on the rows it reaches; recovery follows the journalled action;
  `/flag` no longer refuses a selection drawn over a flag version or
  "none"; the Flag | Unflag toggle and `u`; the count key is `changes`.
- **GLOSSARY.md:** Edit generalised; new term Action.

## 2026-11-28 — flagging complete, docs brought up to date (verified at `1c29b94`)

- **web-app.md:** the lock check (`wait_unlocked`, 409 naming the holder;
  byte 0 only, since every open table holds byte 1);
  issue #16 marked implemented in full.
- **index.md:** web-app.md's coverage now lists flagging, shutdown,
  profiling and the canvas waterfall.
- **chi2-pipeline.md:** the `created` attr and the recompute that must
  follow chi2's recipe.
- Removed `docs/superpowers/` (the canvas-waterfall spec and plan): specs
  are not retained, and web-app.md covers what was built.

## 2026-11-28 — stopping serve cleanly (verified at `c84ad30`)

- **web-app.md:** new section on `web/server.py`: SIGHUP/SIGINT/SIGTERM all
  shut down gracefully within seconds, writes in progress finish, then
  `os._exit` past reading threads.
- **web-app.md:** after review: nohup respected, flag writes waited for
  without a cap, the probe's death signal set inside the probe.

## 2026-11-28 — "none" in the flags menu (verified at `7f526ca`)

- **web-app.md:** the waterfall's flags menu offers **none**, which hides
  MS flags and keeps FLAG's colour limits.
- **web-app.md:** one colour scale per plane, from FLAG when first drawn,
  shared by every flag version, so switching flags never rescales.

## 2026-11-27 — recomputing stale cells (verified at `2cca15c`)

- **web-app.md:** step 5 of #16: staleness per cell against the zarr's new
  `computed` array; `POST /recompute` and `web/recompute.py`, which follows
  chi2's recipe (FLAG only, rows as stored, float32 `1/σ²`); how
  `write_cells` keeps chi2's attrs and stamps cells with the job's start.
  `GLOSSARY.md` redefines stale per cell and adds recompute.

## 2026-11-27 — wider scopes, audit log, stale heatmaps (verified at `b17b49a`)

- **web-app.md:** step 4 of #16: a selection's scope (the panel's baseline,
  every baseline of one of its antennas, or every baseline in the scan),
  one edit per selection; edits stored as compressed bit masks over the
  selection's channel range, written in chunks; the audit log
  (`surfvis_flags.jsonl`) and how the journal keeps it honest across a
  crash; the zarr's `created` attr and the heatmap's stale markers.
  `GLOSSARY.md` redefines edit and scope and adds audit log and stale.

## 2026-11-27 — auto-correlation waterfalls (verified at `c26cd15`)

- **web-app.md:** the heatmap's diagonal plots auto-correlation waterfalls:
  the zarr's `autocorrelations` attr, `auto_corrs=True` and the padded
  baselines it adds to an MS without autos, an auto's defaults (no model, no
  χ², no mismatch note), and settings carried through the diagonal.

## 2026-11-26 — selection on the canvas (verified at `2497dec`)

- **web-app.md:** step 3 of #16: drawing, previewing, confirming and undoing
  selections on the canvas; the `/flag` contract with the panel's settings,
  all correlations by default, and undo by edit id; the review findings
  that shaped it (key auto-repeat, focus, double-click on the first vertex,
  near-tie rasteriser cases). `GLOSSARY.md` holds the flagging terms.

## 2026-11-26 — crash-safe flag writes (verified at `2199c48`)

- **web-app.md:** casacore's truncate-and-rewrite of a TiledShapeStMan header
  can brick an MS if a write is killed; flag writes are now journalled and
  fsynced, and `serve --allow-flagging` rolls back an interrupted edit at
  startup. Broken-MS probes run in a child process (casacore's in-process
  lock registry); exit waits for a write in flight; backups are renamed into
  place when complete.

## 2026-11-26 — flag writes keep the open scan; MSv2 names on screen (verified at `ebd836a`)

- **web-app.md:** FLAG is read by row on every request and never cached, so
  a flag write, undo or flag-version switch costs one FLAG read instead of a
  24 s partition rebuild (`msdata.writing`); the plane cache is keyed on a
  generation and holds no FLAG; menus and titles use MSv2 column names.

## 2026-11-26 — checked against a live server on com08 (verified at `33069db`)

- **web-app.md:** mirrored heatmap cells share a plane-cache entry; what a
  waterfall costs on a MeerKAT MS, and why the column reads are slow (the
  MS's tiling).

## 2026-11-26 — xarray-ms write-support branch (verified at `9ef9390`)

- **web-app.md:** xarray-ms pinned to a write-support commit; the
  corrected/model data groups (`VISIBILITY_CORRECTED`, `VISIBILITY_MODEL`);
  reversed baselines converted on read, `stored_order` replaced by
  `view_order`, cross-hands swapped on reversed rows by the flag writer and
  the flag-version reader; non-standard columns declared `hermitian`; the
  third profiling round (row-shape check: 25 s to 0.06 s per scan open).

## 2026-11-06 — warm-up, per-scan rows, vectorised heatmap colours (verified at `5c7561c`)

- **web-app.md:** the second profiling round on a 10.9 M-row MS: heatmap
  colours, `scan_rows()`, the background warm-up and `_Coalescer`; and the
  open problem that `invalidate()` after a flag write reopens the scan.

## 2026-11-06 — the first waterfall no longer opens the datatree (verified at `29b63fb`)

- **web-app.md:** `data_group()` returns the MSv2 backend's constant `base`
  group instead of opening every partition; the profiler's stuck-request
  watchdog, `SIGUSR1` stack dumps and `render template` span.

## 2026-11-06 — request profiling (verified at `8741113`)

- **web-app.md:** new "Profiling" section for `serve --profile DIR`: spans via a
  `ContextVar`, `Server-Timing`, `spans.jsonl`, cProfile dumps of slow
  requests, and the first finding (the datatree opened twice on the first
  waterfall).

## 2026-11-05 — flagging review fixes; whole-scan heatmaps (verified at `00cccac`)

- **Updated** `web-app.md`: FLAG_ROW only ever set; undo clears only the
  cells an edit set; failed writes put back; the backup taken in the
  background at startup (503 until done), named to the microsecond; antenna
  order from the MS (`stored_order`), since xarray-ms mislabels reversed
  baselines; plane misses coalesced; widget teardown on swap.
- **Updated** `web-app.md`, `chi2-pipeline.md`: the zarr holds per-scan
  totals `(product, antenna1, antenna2)`; the viewer drops the time and
  frequency bins and the chunk outline; old stores are summed on read.

## 2026-11-05 — serve-ui review fixes merged up (verified at `023dc05`)

- **Updated** `web-app.md` and `chi2-pipeline.md`, via serve-ui: antenna order
  of reversed cells (which the canvas plane and `/waterfall.bin` share), the
  gain-table allow-list (also on `/waterfall.bin`), index checks (`/flag`
  rejects a negative antenna index, which would have wrapped to another
  baseline), output safety in `chi2`, and zero weights.

## 2026-11-05 — review decisions merged up from serve-ui (verified at `02a50cf`)

- **Updated** `chi2-pipeline.md` and `migration.md`, via serve-ui: hipped's
  `flag-chi2` fixes and the `surf --opdir` default.

## 2026-11-05 — review fixes merged up from serve-ui (verified at `c57e964`)

- **Updated** `chi2-pipeline.md` (via serve-ui): `--nfreqs -1` is resolved per
  dataset. No canvas or flagging page changed.

## 2026-10-16 — plane cache and widget fixes (verified at `d4a40a0`)

- **Updated** `web-app.md`: "Plane cache" section (key, memory, colour limits),
  `wheelFactor`, single first fetch, fetch abort.

## 2026-10-16 — canvas waterfall widget (verified at `dfee997`)

- **Updated** `web-app.md`: new "Canvas waterfall" section (route, wire format,
  modules, interactions, `no-cache` static header); loading-feedback bullet.

## 2026-10-16 — flagging write path (verified at `3eb66e8`)

- **Updated** `web-app.md`: new "Manual flagging (write path)" section --
  polygon rasterisation, `/flag`, the backup flag version (and why `_c_order`
  stays in the descriptor), undo, cache invalidation.

## 2026-10-16 — Save as PNG (verified at `1ab4f7c`)

- **Updated** `web-app.md`: in-browser page capture with vendored
  html-to-image, and why loaded images are passed as data URLs.

## 2026-10-16 — antenna labels and tooltip (verified at `366256a`)

- **Updated** `web-app.md`: slanted antenna labels around the grid, a cursor
  tooltip with antenna numbers, and a region spinner for the first click.

## 2026-10-16 — README and agent files for PR #17 (verified at `a811509`)

- **Updated** `index.md`: web-app.md now covers navigation and loading.
- README gains "Corrected residuals on the fly"; CLAUDE.md and
  `.claude/rules/architecture.md` describe `web/`, its JS sharp edges, and
  point at the flagging design (#16).

## 2026-10-16 — browser navigation (verified at `3cd34f5`)

- **Updated** `web-app.md`: hover readout and arrow keys from a per-heatmap
  JSON blob; the waterfall follows the selected baseline (by name) into a new
  field/scan/bin, hooked on `afterSettle`; UTC time axis; histogram axis
  limited to the data; complex-only column menu.

## 2026-10-16 — static cache busting (verified at `1950c3f`)

- **Updated** `web-app.md`: static URLs are versioned; the busy bar also
  covers PNG loads.

## 2026-10-16 — browser usability (verified at `461673f`)

- **Updated** `web-app.md`: fields listed by name; loading feedback (request
  bar, dimmed targets, PNG spinners); waterfall controls changed from the
  heatmap's defaults persist across baselines; histogram sized to the grid.

## 2026-10-15 — first run on real data (verified at `fb5c6ae`)

- **Updated** `web-app.md`: `chi2` workers force matplotlib's `Agg` backend
  (a dropped X forward killed the pool); the grid's diagonal is not
  clickable and the header counts each baseline once.
- **Updated** `web-app.md`: the waterfall title shows the baseline length.
- **Updated** `web-app.md`: xarray-ms's per-open warnings are filtered.

## 2026-10-15 — write-line pins, 3.10 CLI-only (verified at `1dbfc61`)

- **Updated** `chi2-pipeline.md`: dropped the claim that arcae is what makes
  `chi2` need 3.11 -- all native execution needs 3.11 now; 3.10 is CLI plus
  container only. The xarray-ms/arcae write-line pins are recorded in
  CLAUDE.md's sharp edges.

## 2026-10-14 — arcae for new table reads (verified at `85c6bcd`)

- **Updated** `web-app.md` and `chi2-pipeline.md`: flag versions and the
  spectral setup are read with arcae, not python-casacore; arcae's `uint8`
  booleans and its read-only-index refusal; `chi2` now needs Python 3.11+.

## 2026-10-14 — corrections, Stokes and flag versions (verified at `81f37f1`)

Issues #12, #13 and #14, on the browser branch.

- **Updated** `chi2-pipeline.md`: the `inv(G_p) R inv(G_q)^H - M` formula behind
  `--mcol`/`--gtable`, exact Stokes weights (and why radiomesh's imaging
  weights are not used), on-grid QuartiCal gains, one task per (time, freq)
  forming every product, new image names, and the inherited bug that made
  every per-correlation image identical.
- **Updated** `web-app.md`: the zarr's `product` axis and new attrs, the
  waterfall controls and why they leave the heatmap alone, CASA flag versions,
  the `CORRECTED_DATA` resolve bug, and xarray-ms decoding TIME to unix seconds.
- **Updated** `migration.md` (new chi2 options, image names) and `index.md`.

## 2026-09-19 — chi-squared browser (verified at `0070303`)

- **Added** `web-app.md` for `surfvis serve`: the zarr contract written by
  `chi2 --dataout`, the xarray-ms behaviour it relies on (partition schema,
  MSv4 column resolution via `data_groups`), why the colour scale is log, and
  the spawn-vs-fork deadlock.
- **Updated** `chi2-pipeline.md`: `--dataout` is no longer vestigial.

## 2026-09-19 — conversion review pass (verified at `c3bd176`)

- **Revised** `cli-contract.md`: the typer dialect is closed and enforced at
  parse time by hip-cargo 0.4.0, and writing the cab is the recommended
  direction — `--ms` and the absent short flags are properties of the format,
  not compromises. Replaced the "two quirks" section with the help-string cases
  that still emit silently-wrong YAML (a help ending in a colon becomes a dict;
  non-ASCII survives as a literal escape), verified end to end rather than
  assumed. The `-1` quirk is fixed upstream; `| None = None` stays on its own
  merits.
- **Added** `chi2-pipeline.md` §The fork deadlock: the process pool needs a
  spawn context, and why the failure is intermittent.

## 2026-09-18 — wiki created alongside the hip-cargo conversion

Initial bundle, written while converting surfvis from three `optparse` console
scripts to a single hip-cargo/Typer app.

- **Added** `index.md`, `cli-contract.md`, `chi2-pipeline.md`, `migration.md`.
