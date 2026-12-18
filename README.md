# surfvis

Per-baseline time/frequency and chi-squared diagnostics from a Measurement Set.

`surfvis` is a [`hip-cargo`](https://github.com/landmanbester/hip-cargo)
package: one Typer CLI whose commands double as
[`stimela`](https://github.com/caracal-pipeline/stimela) cabs, backed by a
container image on the GitHub Container Registry.

![](http://i.imgur.com/wHeA9JT.jpg)

## Installation

```bash
pip install surfvis
```

That is the **lightweight** install — the CLI and the cab definitions, nothing
else. It is safe to install alongside `stimela` and `cult-cargo`. Commands run
inside `ghcr.io/ratt-ru/surfvis` via container fallback, so you need a
container runtime (apptainer, singularity, docker or podman) but not the
scientific Python stack.

To run natively instead, install the heavy dependencies
(`python-casacore`, `arcae`, `dask-ms`, `numba`, `matplotlib`, `astropy`,
`xarray`, `dask`); native execution needs Python 3.11 or newer:

```bash
pip install 'surfvis[full]'
```

The four batch commands take `--backend` (`auto`, `native`, `apptainer`,
`singularity`, `docker`, `podman`) and `--always-pull-images`. In `auto` mode,
a missing dependency during startup prints a diagnostic and triggers container
fallback. Once execution starts, errors propagate without retrying the command.
`surfvis serve` requires the `full` and `web` extras.

## Usage

```bash
surfvis --help
```

| Command | What it does |
|---|---|
| `surfvis summary` | Print the FIELD, SPECTRAL_WINDOW and ANTENNA tables of an MS. |
| `surfvis surf` | One time/frequency PNG per baseline. |
| `surfvis chi2` | Per-(time, freq, product) chi-squared images plus a per-scan combination. Can form the corrected residual on the fly and add Stokes products. |
| `surfvis flag-chi2` | Flag visibilities whose chi-squared exceeds a threshold. Modifies the MS in place. |
| `surfvis serve` | Browse chi-squared output in a browser and plot baseline waterfalls on demand. |

### Examples

```bash
# What is in this MS?
surfvis summary --ms /data/my.ms

# Amplitude waterfalls for every baseline in field 0, SPWs 0 and 1
surfvis surf --ms /data/my.ms --datacolumn CORRECTED_DATA --plot amp --field 0 --spw 0,1

# A single baseline, phases, no flag overlay
surfvis surf --ms /data/my.ms --i 4 --j 17 --plot phase --noflags

# Chi-squared images, 8 workers, 64 channels per chunk
surfvis chi2 --ms /data/my.ms --rcol RESIDUAL --wcol WEIGHT_SPECTRUM \
    --nthreads 8 --nfreqs 64 --imagesout /scratch/chi2

# The same, without a RESIDUAL column (see below)
surfvis chi2 --ms /data/my.ms --rcol DATA --mcol MODEL_DATA \
    --gtable /data/gains.qc/NET --imagesout /scratch/chi2

# Flag anything above chi2 = 5, leaving baselines to antennas 0 and 1 alone
surfvis flag-chi2 --ms /data/my.ms --flag-above 5 --respect-ants 0,1
```

Comma-separated list options (`--spw`, `--use-corrs`, `--respect-ants`) take a
single argument with no spaces: `--use-corrs 0,3`.

## Corrected residuals on the fly

`surfvis chi2` no longer needs a `RESIDUAL` column. Give it the data, the model
and the gains, and it forms the corrected residual itself, per 2x2 visibility:

```
r = inv(G_p) D inv(G_q)^H - M
```

where `D` is `--rcol`, `M` is `--mcol` and `G` is the QuartiCal gain term in
`--gtable`. Nothing is written back to the MS.

```bash
surfvis chi2 --ms /data/my.ms \
    --rcol DATA --mcol MODEL_DATA --gtable /data/gains.qc/NET \
    --wcol WEIGHT_SPECTRUM \
    --dataout /data/chi2.zarr --imagesout /data/chi2
```

Which options to pass depends on what the MS already holds:

| The MS has | Pass |
|---|---|
| a residual column your pipeline wrote | `--rcol RESIDUAL` (the default) |
| `DATA`, `MODEL_DATA` and a QuartiCal gain solution | `--rcol DATA --mcol MODEL_DATA --gtable gains.qc/NET` |
| gains already applied to `CORRECTED_DATA` | `--rcol CORRECTED_DATA --mcol MODEL_DATA` |

Things to know:

- **`MODEL_DATA` is the uncorrupted model.** It is subtracted *after* the
  gains are removed, so do not pass a model that already has the gains applied.
- **The gain term** is a QuartiCal output directory such as `gains.qc/NET`
  (pfb-imaging's `gains.qc::NET` spelling also works). Use the net gains if you
  solved for several terms.
- **Gains must be on the data's grid.** Each gain axis has to match the scan's
  times and the channel frequencies exactly, or have length one. Solutions on
  coarser intervals are rejected, not interpolated, so write net gains at the
  data's resolution. Antennas missing from the table are flagged.
- **Weights are propagated through the correction exactly**, and gain flags are
  ORed into the data flags. For diagonal gains the chi-squared is therefore the
  same as for the uncorrected residual `D - G_p M G_q^H`; the gains matter for
  what you *see* in the waterfall and for Stokes products.
- **`--stokes I,V`** adds Stokes products, formed from the corrected
  correlations, alongside `--use-corrs`. Each needs the correlations it is
  formed from (V from linear feeds needs `XY` and `YX`).
- The zarr from `--dataout` records `--rcol`, `--mcol` and `--gtable`, so
  `surfvis serve` plots waterfalls of the same quantity by default.

## Browsing chi-squared interactively

`surfvis serve` turns `surfchi2` output into a browsable page: an
antenna-by-antenna chi-squared grid for one or all scans, the histogram over all
antenna pairs beside it, and a click on any cell plotting that baseline's
waterfall straight from the Measurement Set.

This is a GUI, so it is deliberately **not** a Stimela cab and never will be.

### 1. Produce the dataset

The browser reads the zarr written by `chi2 --dataout`, not the PNGs. If you
have only ever run `surfchi2` for its images, you need one more run:

```bash
surfvis chi2 --ms /data/my.ms \
    --dataout /data/chi2.zarr \
    --imagesout /data/chi2 \
    --rcol RESIDUAL --wcol WEIGHT_SPECTRUM \
    --nthreads 16 --nfreqs 128
```

`--dataout` and `--imagesout` are **deleted and recreated** on every run, so
point them somewhere you do not mind losing. The zarr costs roughly 4 MB per
scan for 64 antennas at `--nfreqs 128`; a long observation is a few hundred MB.

The Measurement Set path is recorded inside the dataset, so `serve` finds it on
its own. Pass `--ms` only if the MS has moved since.

To browse corrected residuals without a `RESIDUAL` column, form them on the
fly as described in [Corrected residuals on the fly](#corrected-residuals-on-the-fly):
add `--rcol DATA --mcol MODEL_DATA --gtable gains.qc/NET` to the command above.

The waterfall panel can switch product (correlation or Stokes), subtract a
model column, apply a QuartiCal gain term (`gains.qc/NET`) and overlay a saved
CASA flag version, or no flags at all (**none**, to see what the mask hides),
all on the fly. The colour scale comes from the current FLAG whichever flags
are shown, so switching flags never rescales. Those controls change the waterfall only;
the heatmap is what `chi2` computed, and the panel says when the two differ.

### 2. Start the server

```bash
pip install 'surfvis[full,web]'
surfvis serve --data /data/chi2.zarr
```

Then open <http://127.0.0.1:8000>.

Useful flags:

| Flag | Default | Notes |
|---|---|---|
| `--data` | *required* | The zarr from `chi2 --dataout`. |
| `--ms` | from the dataset | Override if the MS moved. |
| `--gtable` | none | A gain term the waterfall may offer (repeatable). The term `chi2` used, and terms in `*.qc` directories next to the MS, are offered anyway; no other path is opened. |
| `--host` | `127.0.0.1` | Use `0.0.0.0` in a container, or to accept remote connections. |
| `--port` | `8000` | Change if the port is taken. |
| `--cache-gib` | `0.5` | Waterfall plane cache limit in GiB per server. Fractional sizes work. Use `0` to disable it. |
| `--batch-baselines` | `32` | Maximum baselines per scan read, including the one you clicked. Set to `1` to turn off batching. |
| `--scan-concurrency` | `2` | Scans to request together in the overview and maximum simultaneous cache misses being read across sessions. Range 1–6. |
| `--overview-bins` | `0` | Target total bins across visible scans on a slow link. Zero uses screen resolution. |
| `--preload` | off | Start reading one batch of high χ² baselines per scan when the server starts. |
| `--allow-flagging` | off | Let the browser write FLAG (see below). |
| `--reload` | off | Development only. |
| `--profile DIR` | off | Record startup, scan warm-up and request timings in `DIR/spans.jsonl`. The browser receives `Server-Timing` headers. Slow requests can also leave Python call profiles. |
| `--no-cprofile` | off | Skip Python call tracing during profiling for more representative timings. |

### Faster baseline comparisons

Many Measurement Sets store thousands of rows in a tile. Reading one
baseline can then cost nearly as much as reading dozens together. On a
cache miss, the canvas requests the clicked baseline and the server also
reads uncached pairs with the highest χ²/dof in the upper heatmap. They
share one read per column. Changing the flag source or zooming reuses
these planes and reads the flags afresh.

For a large observation on a server with ample RAM, try

```bash
surfvis serve --data /data/chi2.zarr --cache-gib 32 \
    --batch-baselines 160 --scan-concurrency 2 --preload
```

`--preload` makes a single background pass using the **all-scans**
ranking for the first field, spectral window and first common product,
with the original heatmap recipe. Waterfall requests take priority. A scan
read already in progress finishes, then the preloader waits until the
waterfall has been idle for two seconds.
It can take minutes and uses disk bandwidth. Leave it off to load only
scans you visit. For storage that slows down with simultaneous reads,
try `--scan-concurrency 1`.

Over a slow SSH connection, add `--overview-bins 100000`. The browser
reduces time and frequency resolution when several scans are visible.
Amplitude bins keep peaks, and the hover readout shows the bin size.
Zoom into one scan or open it to restore screen resolution. The setting
leaves the underlying data and flagging coordinates unchanged. Waterfall
blocks also use lossless gzip when the client supports it and it saves bytes.

The cache grows on demand and is shared across sessions. It discards
unused prefetched planes before evicting the least recently viewed ones.
Allow roughly 9 bytes per time slot per channel per baseline per product,
plus coordinates and row indices. For example, 160 baselines over 24 scans
of 225 slots × 1024 channels take about 7.5 GiB for one product.
The server reduces the batch size to fit the cache across scans and
protects previously viewed planes from speculative reads. Preloading
skips a scan if even one plane exceeds its share of the budget.
`--cache-gib 0` disables retention, batching and startup preload.
The cache limit covers retained planes only. Leave extra RAM for column
buffers, active requests, the MS index and storage manager caches.

`--host 127.0.0.1` means nothing outside the machine can reach it. That is the
right default; to view it from your laptop, forward the port rather than
binding to `0.0.0.0` on a public interface. **The server has no
authentication**: on `0.0.0.0`, anyone who can reach the port can browse the
Measurement Set.

### Measuring all-scan loading

Use a fresh directory for each run. Keep the cache size and baseline fixed
when comparing runs.

```bash
surfvis serve --data /data/chi2.zarr --cache-gib 64 --profile /data/tmp/surfvis-run1 --no-cprofile
```

Select **All scans**, click one baseline and wait for every band to load.
Select a single scan in the waterfall, then return to all scans. Repeat
with another baseline. In a second shell, run

```bash
python -m surfvis.web.profiling /data/tmp/surfvis-run1
```

Compare `/waterfall.bin (miss)` with `(hit)`. Hits reuse the complex data
and still read the selected flags. `baselines_read` counts pairs in column
reads, `prefetched_planes` counts speculative insertions and `prefetch_hits`
counts first uses. Compare `block_bytes` with `transfer_bytes` for waterfall
payloads before and after compression. `flag_bytes` counts the FLAG and
FLAG_ROW arrays returned by arcae. `TASK preload` records startup reads separately. Concurrent
durations can overlap. Use the browser's last `elapsed` measurement for
wall time across the whole viewport. Check `plane_evictions` and
`plane_bypasses` if a repeat visit misses. The slowest steps by
`self s` exclude time in nested steps. The browser console's debug
messages tagged `[surfvis]` show how long each band took to receive,
decode and draw. Leave out `--no-cprofile` for a second run if a slow
Python step needs investigation. The logs include query strings, which
can contain local paths.

### Running where the data lives

The Measurement Set is usually on a compute node, not your laptop, and moving a
few hundred GB to look at it is not an option. Run the server next to the data
and forward the port.

**On a remote machine you can ssh to directly:**

```bash
# on the remote machine
surfvis serve --data /data/chi2.zarr --port 8000

# on your laptop, in another terminal
ssh -N -L 8000:localhost:8000 you@remote
```

Then open <http://localhost:8000> on your laptop. `-N` means "no remote
command", so the tunnel just sits there; `Ctrl-C` closes it.

**On a compute node behind a login node** (the usual Slurm case), forward
through the login node in one hop:

```bash
# on the compute node, e.g. inside your job
surfvis serve --data /data/chi2.zarr --host 0.0.0.0 --port 8000

# on your laptop -- note the node name, not localhost, on the right of the colon
ssh -N -L 8000:compute-node-042:8000 you@login.cluster
```

`--host 0.0.0.0` is needed here because the connection arrives from the login
node, not from the compute node itself.

If the cluster only allows one hop, use `-J`:

```bash
ssh -N -J you@login.cluster -L 8000:localhost:8000 you@compute-node-042
```

**Inside a container**, publish the port and bind to all interfaces:

```bash
docker run --rm -p 8000:8000 -v /data:/data ghcr.io/ratt-ru/surfvis \
    surfvis serve --data /data/chi2.zarr --host 0.0.0.0 --port 8000
```

This needs no local dependencies at all. `-v /data:/data` mounts the data with
the *same path inside the container*, which matters because the MS path
recorded in the dataset is resolved inside the container. If you mount
somewhere else, pass `--ms` to match.

Combine the two when the container runs remotely: publish the port on the
remote host, then forward it to your laptop exactly as above.

If port 8000 is already taken, pick another and keep both sides consistent:
`--port 8042` with `-L 8042:localhost:8042`.

**Stopping it.** Ctrl-C, `kill`, or a dropped ssh connection all stop the
server within a few seconds and leave no process behind. A flag write in
progress is finished first (signal again to abandon it; the next start rolls
it back). To keep the server running after you disconnect, start it under
`tmux`, `screen` or `nohup`; under `nohup` a hangup is ignored.

### Using the interface

**Save as PNG** (top right) saves the whole page, including whatever is
scrolled out of view, as a PNG at twice screen resolution. The file is named
after the current selection, e.g.
`surfvis_J1331+3030_scan1_t0_f0_XX_m009-m051.png`.

A bar across the top of the page runs while anything is loading. The part being
replaced dims, and plots show a spinner until they arrive; reading a waterfall
from the MS is the slow part.

**Find outliers across an observation.** Choose **All scans** in the top
**Scan** menu for the selected field and spectral window. The grid and
histogram now show one χ²/dof value per baseline across those scans.
Each value is the sum of χ² divided by the sum of counts, so scans with
more unflagged samples contribute more. A short burst can be diluted in
the combined value. Use the waterfall to see when it occurred.

**Choose a baseline** using the two antenna menus and **Plot**, or click a
heatmap cell. **Expand** hides the heatmap and histogram to give the waterfall
more space. The antenna menus and arrow keys still work in this view.

**Waterfall** initially follows the top scan selection. Its own menu lets
you choose any individual scan or all scans independently. If the grid
covers a single scan, a triangle marks it in the overview. Time runs upwards, with gaps
between scans compressed. Hover for the scan, UTC, local slot, channel,
frequency, value and flag fraction. A grey stripe marks a missing MS row.

The visible scans load progressively, starting with the selected scan when
visible. Each band has its own time grid and gain solutions. The first
available band supplies a common colour scale, labelled above the plot.
Select **Lock colours** to keep the limits when comparing baselines. Changing
field, spectral window or quantity releases the lock.

**Click a band** to open just that scan in the waterfall. The grid and
histogram keep their selection. The overview is read-only.
Only a single scan offers manual flagging, and entering the overview discards
any pending selection. Choose **All scans** again to return to the same view.

**Zoom** with the wheel over the plot. Choose both axes, time only or frequency
only. Shift-drag or middle-drag pans, and `0` or **Reset view** restores the full
extent. The window follows you between baselines. **Flag overlay** toggles
shading locally. **Flag source** changes the flags used to reduce the data.

**The controls along the top** choose what you are looking at: field (listed
by name), spw, scan, then the product. The grid covers every time and channel
in the selected scans. `--ntimes` and `--nfreqs` only split the work in `chi2`
(and set the per-chunk PNGs it writes).

**The grid** is chi-squared per degree of freedom for every antenna pair, the
same quantity as the `surfchi2` images. Rows are antenna1, columns antenna2,
and it is symmetric. Cells along the diagonal are auto-correlations, which
carry no chi-squared. When the MS has them the diagonal is hatched, and
clicking a cell there plots that antenna's auto-correlation waterfall (with
no model subtracted, by default), which is often where RFI shows first;
otherwise it is dark grey. Dark grey anywhere else means every visibility for
that pair was flagged. Antenna names label both axes. Hovering a cell shows
both antennas' names and numbers, the chi-squared/dof and the baseline length. A single bad antenna
shows up as a bright row *and* column -- that cross is the pattern worth
looking for, and it is why the grid is worth keeping rather than just ranking
the worst pairs.

**The histogram** beside the grid is the whole distribution over antenna pairs,
with a dashed line at chi-squared/dof = 1 when that falls within the data. This is how you judge whether a
scan has outliers at all: a single clean peak means the colour scale is just
stretched over noise, whereas a long tail or a detached bar means something is
genuinely wrong. The colourbar underneath is the scale the grid is using.

**The scale selector** matters more than it looks. chi-squared/dof routinely
spans orders of magnitude, so the default is **log** -- on a linear scale one
bad baseline renders every other cell black and you learn nothing beyond "there
is one bad baseline". `robust` clips to the 2nd-98th percentile, which spreads
the bulk across the colourmap and saturates the outliers; it is usually the
better view once you know where the problem is, though it degenerates when
there are few antenna pairs. `full` is plain min-to-max.

**Clicking a cell** plots that baseline’s waterfall below. You can see
whether the problem is a short burst, a band of channels or the whole scan.
Flagged data is greyed out, as are slots where the MS has no data at all.

The selected baseline stays selected. **Arrow keys** move it (up/down change
antenna1, left/right antenna2), and changing the field, scan or product
re-plots the same baseline there.

**The waterfall controls** re-plot it without changing your place in
the grid: product, column, model, gain table, flag version and quantity (`amp`,
`phase`, `real` or `imag`). They default to how `chi2` formed the chi-squared,
which is usually what you want -- you are asking "does this residual look like
noise?" -- but dropping the model tells you whether the problem is in the data
or in the model subtracted from it. Anything you change carries over as you
click from baseline to baseline. Once the settings no longer match the heatmap,
the panel says so.

### Flagging by hand

`surfvis serve` is read-only unless started with `--allow-flagging`. With it,
you can flag and unflag by hand on a baseline's waterfall
([#16](https://github.com/ratt-ru/surfvis/issues/16)):

| Do | To |
|---|---|
| drag | select a rectangle of cells |
| click, click, click... | draw a polygon; click its first vertex, double-click or press Enter to close it |
| Backspace / Esc | drop the last vertex / cancel |
| Enter, or the confirm button | flag (or unflag) the pending selection, after reading how many cells it changes |
| u, or the Flag / Unflag toggle | switch what a selection does; it never writes by itself |
| Ctrl/Cmd-Z, or the Undo button | undo the latest edit, which the button names |

A closed selection is only shaded and counted; nothing is written until you
confirm it. "All correlations" (on by default) flags every correlation of the
baseline; untick it to flag only those the plotted product is formed from.
"Baselines" widens a selection to every baseline of one of the panel's
antennas (its auto-correlation included) or to every baseline in the scan;
it resets to "this one" on every new panel, and the Flag button says how
many baselines it will touch. Whatever its scope, one selection is one edit
and one undo. A
pending selection follows you to the next baseline of the same scan, so one
patch of RFI can be flagged across baselines with the arrow keys and Enter.

**Unflag** clears FLAG on the selected cells instead, whoever set it (the
observatory, AOFlagger, `flag-chi2`), and clears FLAG_ROW on every row the
selection reaches, since FLAG_ROW would otherwise still hide them (so on
such a row, cells outside the selection whose FLAG is clear show unflagged
too). It takes
the same scopes and correlations, its selection is drawn in cyan rather than
magenta, and its button reads "Unflag N flagged cells". Undo puts back
exactly the flags it cleared. A new panel starts on Flag, unless it carries
a pending selection from the previous baseline, which keeps its action.
Flags the data implies (gaps, flagged gains) are not in FLAG and cannot be
unflagged. To see what you are unflagging, choose **none** in the flags menu
(or untick "show flags"): you can draw on any flag version, and counts and
edits always apply to FLAG (current). Before
its first write, a flagging session saves FLAG as a CASA flag version named
`surfvis_before_<UTC timestamp>`, so `flagmanager` (or the flags menu) can
restore it.

Every edit, undo and rollback is appended to an audit log,
`<ms>.flagversions/surfvis_flags.jsonl`: one JSON line saying when, who,
where, the scope, the polygon (in slots and channels, and as UTC times and
frequencies) and how many cells changed. The heatmap reads it: in a scan
with edits newer than its `chi2` run, the header says so and the cells
those edits touched get a corner mark. The combined grid lists the affected
scans. Choose one in the top scan menu to recompute its stale cells.
With `--allow-flagging` the single-scan note
offers **Recompute N stale cells**: `serve` forms those cells' χ² again from
the MS, exactly as `chi2` did (same columns, model, gains, products and
weights), and writes them into the `chi2` output in the background. The
header then says how many cells `serve` has recomputed. The per-chunk PNGs
in `--imagesout` are left as `chi2` wrote them.

A crash, `kill -9` or power cut in the middle of a write cannot leave the MS
unopenable or an edit half-applied. Every write is journalled in
`<ms>.flagversions/surfvis_journal/` first, and the next `surfvis serve
--allow-flagging` on that MS rolls the interrupted edit back, restoring any
storage-manager header the interruption broke, before it does anything else.
Started without `--allow-flagging`, it warns that a journal is waiting. Leave
the journal alone; it is deleted once it has been applied.

If another program has the MS open -- CASA, a flagger, even an idle Python
session that has read it -- casacore would make a write wait for it
indefinitely. Instead `serve` waits a few seconds, then refuses the flag or
undo, saying which process holds the MS; close the table there and try
again. Nothing is written in the meantime.

### A note on column names (MSv2 vs MSv4)

Waterfalls are read through
[xarray-ms](https://github.com/ratt-ru/xarray-ms), which presents an MSv2 table
as an **MSv4** view, which renames the columns you are used to. surfvis
translates back, so menus and titles use the MSv2 names:

| You know it as | MSv4 calls it |
|---|---|
| `DATA` | `VISIBILITY` |
| `CORRECTED_DATA` | `VISIBILITY_CORRECTED` |
| `MODEL_DATA` | `VISIBILITY_MODEL` |
| `WEIGHT_SPECTRUM` | `WEIGHT` |
| `FLAG` | `FLAG` |

Either name works on the URL. Columns that are
not part of the MSv2 standard -- `RESIDUAL`, anything your calibration
pipeline wrote -- are not renamed and appear under their own names. That is
precisely why the residual column the chi-squared came from is plottable.

Baselines are shown with the lower antenna first, as xarray-ms presents them.
A row the MS stores the other way round (`ANTENNA1 > ANTENNA2`) is converted:
conjugated, with its cross-hands swapped. Flags you draw on such a baseline
are written back in the orientation the MS stores.

### Troubleshooting

**`The web interface needs the optional extras`** -- install
`surfvis[full,web]`. Native execution needs Python 3.11 or newer; on
3.10 only the lightweight CLI is supported, and it runs every batch command in
the container.

**`No chi-squared dataset at ...`** -- `--data` wants the zarr from
`chi2 --dataout`, not the `--imagesout` directory of PNGs.

**`Column 'X' not in this Measurement Set`** -- the error lists what
*is* available in that partition. If you expected a column your pipeline wrote,
check it exists in the MS and is not empty.

**Nothing at `localhost:8000` through a tunnel** -- check the server says
`Uvicorn running on ...`, that both sides of `-L` use the same port, and that
you used `--host 0.0.0.0` if the tunnel terminates anywhere other than the
machine running the server.

**The grid is all one colour** -- switch the scale selector. On `log` with a
very tight distribution everything genuinely is the same; on `robust` with few
antennas the percentiles collapse.

## Using the cabs from a stimela recipe

The lightweight install ships generated cab definitions, so a recipe can pull
them in directly:

```yaml
_include:
  - (surfvis.cabs)chi2.yml
  - (surfvis.cabs)flag_chi2.yml
```

`stimela` matches the cab's `image:` field against the published container, so
the version you install and the version that runs are the same.

## Caveats

Plotting can be slow for large Measurement Sets. `surfvis surf` will probably
fail on MSs whose SPWs have different time/frequency shapes — use `--spw` to
select a compatible subset.

`surfvis flag-chi2` writes to the flag column of the MS you give it. There is
no dry-run.

`surfvis serve --allow-flagging` writes FLAG; see
[Flagging by hand](#flagging-by-hand) for what protects the MS.

## Development

Requires [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/ratt-ru/surfvis.git
cd surfvis
uv sync --all-extras --group dev --group test
uv run pre-commit install --hook-type pre-commit --hook-type commit-msg
```

CI runs the full test suite on Python 3.11 and 3.13. For a lightweight
environment, omit `--all-extras`. Measurement Set tests will skip.

`tests/test_roundtrip.py` checks the generated wrappers and cabs in both
directions. After changing a CLI signature, follow the
[regeneration steps](docs/wiki/cli-contract.md#round-trip-is-the-contract),
then run the checks locally.

```bash
uv run ruff format . && uv run ruff check . --fix
uv run --all-extras --group test pytest
```

The pre-commit hook regenerates cabs for you. `docs/wiki/` is the canonical
reference for how this repo is put together — start at
[docs/wiki/index.md](docs/wiki/index.md).

## Credits

Originally written by Ian Heywood (`ianh@astro.ox.ac.uk`).

## License

MIT — see [LICENSE](LICENSE).
