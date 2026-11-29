# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**surfvis** produces per-baseline diagnostics from a Measurement Set. One Typer
app, several commands:

| Command | Core module | What it does |
|---|---|---|
| `surfvis summary` | `core/summary.py` | Print the FIELD / SPECTRAL_WINDOW / ANTENNA tables. |
| `surfvis surf` | `core/surf.py` | One time/frequency PNG per baseline. |
| `surfvis chi2` | `core/chi2.py` | Per-(time, freq, product) chi-squared images, a per-scan combination, and the zarr the browser reads. Optionally forms the residual on the fly (`--mcol`, `--gtable`) and Stokes products (`--stokes`). |
| `surfvis flag-chi2` | `core/flag_chi2.py` | Flag visibilities whose chi-squared exceeds a threshold, in place. |
| `surfvis serve` | `web/` | FastAPI + htmx browser over `chi2 --dataout`. Not a cab, deliberately. |

This is a [hip-cargo](https://github.com/landmanbester/hip-cargo) package: CLI
commands are decorated so Stimela cab definitions are generated from the CLI
source, and the same commands run from a recipe or the shell interchangeably.

## Commands

```bash
uv sync --group dev --group test          # dev environment (lightweight: no MS deps)
uv run pre-commit install --hook-type pre-commit --hook-type commit-msg

uv run ruff format . && uv run ruff check . --fix   # mandatory after any code change

uv run pytest                              # round-trip + install tests; MS tests skip
uv run pytest tests/test_roundtrip.py::test_roundtrip_chi2 -v   # one test

uv run hip-cargo generate-cabs --module 'src/surfvis/cli/*.py' --output-dir src/surfvis/cabs
```

The heavy stack (arcae, python-casacore, dask-ms, numba, xarray-ms) is **not** in the dev
environment, so anything touching a Measurement Set skips locally. That is only
true of a clean venv — the extras drift in easily, and then the MS tests start
running locally and the suite stops resembling CI. `uv sync --group dev --group
test --exact` prunes it back.

Run the MS tests in the container:

```bash
docker build -t surfvis:local .
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -v "$PWD":/src -w /src \
  surfvis:local bash -c \
  "pip install --quiet --target /tmp/t pytest httpx2; \
   PYTHONPATH=/tmp/t:/src/src:/src /tmp/t/bin/pytest tests/ -q -W ignore"
```

That is the only way to run the full suite (159 tests; the node one skips in the container). **CI does not run them** —
`.github/workflows/ci.yml` installs the lightweight package only, deliberately,
since python-casacore and numba make CI slow and brittle. Verify locally.

`tests/fixtures/ms.py::make_ms` writes a real Measurement Set in under a second,
with a deliberately bad baseline for the flagging tests to find.

**On the `landmanbester` fork, everything runs natively.** Install
`[full,web]` and pass `--backend native`, so a missing dependency raises
instead of falling back to a container. `Publish Container` and `Update Cab
Definitions` are disabled in the fork's Actions settings (`gh workflow
disable`), not in the files: no images are pushed, the cabs' image tag is not
reset on merge, and `_container_image.py` may name a stale image. Re-enabling
is not needed when this merges back into `ratt-ru/surfvis`, whose workflows
were never touched.

## Architecture

Three layers, and the boundary between them is load-bearing:

- **`cli/`** imports only `typer` and `hip_cargo`. It lazy-imports `core/`
  inside `try/except ImportError`; on failure `run_in_container()` re-runs the
  command inside `ghcr.io/ratt-ru/surfvis`. Adding a heavy import here silently
  breaks the lightweight install and the container fallback.
- **`core/`** holds implementations and imports freely (numpy, dask, daskms,
  matplotlib, pyrap, numba).
- **`cabs/`** is generated. Never edit by hand.
- **`utils/`** is heavy too (`chisq.py` numba kernels, `plotting.py` matplotlib)
  and is imported only from `core/`.
- **`web/`** is the browser: `store.py` (zarr), `msdata.py` (MS via xarray-ms
  and arcae), `render.py` (colours + PNGs), `planes.py` (waterfall reduction), `profiling.py` (`serve --profile`), `recompute.py` (stale cells by chi2's recipe), `server.py` (uvicorn and shutdown), `app.py` (FastAPI), `templates/`
  (htmx partials) and `static/app.js` (selection, hover readout, arrow keys,
  carried settings via `static/carry.mjs`, stale markers via `static/stale.mjs`, loading states, Save as PNG; a module), and `static/wf/` (the canvas waterfall as ES modules, node-tested via `tests/test_js.py`; node is not in the container). `htmx.min.js` and
  `html-to-image.js` are vendored, not loaded from a CDN: compute nodes are
  often offline. Dask-free. `flagging.py` is the one write path (below).
- **`utils/products.py` and `utils/gains.py`** are the exception to "utils is
  heavy": numpy/xarray only, shared by `chi2` and `web/` so the heatmap and the
  waterfall form corrected residuals and Stokes products with the same code.

`pip install surfvis` gets the CLI and cabs only; `[full]` adds the science
stack, `[web]` the browser. The Dockerfile installs `[full,web]`.

Data flow for the browser: `chi2 --dataout` writes χ² and counts per
`(product, antenna, antenna)`, summed over the scan, one zarr group per
`(field, spw, scan)`. `--ntimes`/`--nfreqs` only chunk the work (and the
per-chunk PNGs); the browser shows one scan at a time. `serve` reads that for the heatmap and only opens the MS
when a waterfall is requested. The waterfall's model / gain table / flag
version / product controls recompute the waterfall only; they default to how
`chi2` formed the heatmap, and the panel says when they no longer match.

## Sharp edges

Things that have already cost time. Most are documented in depth in
`docs/wiki/`.

**The committed `cli/*.py` are generated artifacts.** `tests/test_roundtrip.py`
asserts `cli → cab → cli` is byte-identical. After changing a CLI signature:
regenerate cabs, run `generate-function` back over the cab, adopt its output
verbatim, regenerate cabs again, then test. Editing by hand and stopping there
will fail the round-trip. See `docs/wiki/cli-contract.md` for the exact loop.

**The dialect is closed, and writing the cab is the easier direction.** A cab
and a CLI module are two renderings of one definition; hip-cargo generates
either from the other, and the round-trip test enforces the bijection. So a
typer construct with no cab representation is not part of the language:
`typer.Argument` and `typer.Option("-x", "--ex", ...)` both raise at parse time
with a message naming the rule. Required params are therefore options (`--ms`,
not a bare argument) and there are no short flags — properties of the format,
not compromises. If editing generated Python feels like fighting the tool,
write the YAML cab and run `generate-function` instead. Upstream:
hip-cargo's `docs/wiki/cli-dialect.md`.

**Prefer `| None = None` to a sentinel default.** surfvis uses it for `--i`,
`--j`, `--scale`, `--ntimes`: it makes the cab nullable rather than
sentinel-valued, and the core functions still honour an explicit `-1` so old
command lines keep working. (A negative default also used to serialise as the
*string* `'-1'` — hip-cargo #109, fixed in 0.4.0. The idiom is worth keeping on
its own merits.)

**Two help strings still emit silently-wrong cab YAML.** Verified against
hip-cargo 0.4.0:

| `help=` | Result |
|---|---|
| ends in a colon, as the only sentence | `info` becomes a **dict** |
| contains non-ASCII (`°`, `λ`, `μ`) | escape survives as literal `\xB0` |

Multi-sentence help containing `": "`, `" #"` or a leading `"- "` raises at
generation instead, which is fine. Non-ASCII is the one to watch — radio
astronomy help text reaches for those characters.

**`core/chi2.py` must use a spawn context** for its `ProcessPoolExecutor`.
`dask.config.set(pool=ThreadPool(...))` has started threads by then, and forking
with live threads deadlocks the children — the parent hangs in `as_completed`
forever, with no output. The failure is load-dependent, so it presents as an
intermittent hang.

**MSv4 renames columns; resolve, do not hardcode.** `DATA` is exposed as
`VISIBILITY`, `CORRECTED_DATA` as `VISIBILITY_CORRECTED`, `MODEL_DATA` as
`VISIBILITY_MODEL` and `WEIGHT_SPECTRUM` as `WEIGHT`, through
`msdata.data_group().resolve()`. The standard data groups are constants, so
**never open the datatree to learn them**: that opens every partition, over
ten minutes on a real MS before the first waterfall. Columns outside the MSv2
standard (`RESIDUAL`) are not renamed. Mapping `CORRECTED_DATA` to
`VISIBILITY` (as `DataGroup.resolve` once did) silently plots `DATA`. The
other direction, `msdata.msv2_name`, is what menus and titles show: the UI
speaks MSv2.

**Partitions include auto-correlations, padded when absent.**
`_open_partition` passes `auto_corrs=True` so the heatmap's diagonal can plot
them; on an MS without any, xarray-ms adds one all-NaN, all-flagged baseline
per antenna. Look baselines up by name (`baseline_index`), never by position
or count. `chi2` still skips them and records `autocorrelations` per scan.

**Baselines are presented upper-triangular.** xarray-ms converts a row stored
as `ANTENNA1 > ANTENNA2` on read (conjugated, cross-hands swapped), so gains,
labels and titles follow `baseline_antenna1/2_name` (`msdata.view_order`).
Code that touches MS rows directly -- flag versions, `Flagger` -- gets a
`reversed` mask from `msdata.baseline_rows` and swaps cross-hands on those
rows (`msdata.reversed_correlations`). xarray-ms drops non-standard columns
from partitions with reversed rows unless their orientation is declared, so
`_open_partition` declares every non-standard 2-D column `hermitian`.

**xarray-ms decodes TIME to unix seconds.** Gain tables and flag versions are
keyed on the raw MJD-second `TIME`, so `msdata.ms_times()` adds the offset back
before matching anything against them.

**xarray-ms's default partition schema is wrong for us.** It omits `FIELD_ID`
and `SCAN_NUMBER`. Use `("FIELD_ID", "DATA_DESC_ID", "SCAN_NUMBER")` — it
matches both pfb-imaging and surfchi2's grouping, so one partition is one
(field, spw, scan). xarray-ms also fills gaps in its regular (time, baseline)
grid with NaN; treat those as flagged.

**The zarr's `product` axis holds labels** (`XX`, `YY`, `I`, `V`), resolved
from `POLARIZATION::CORR_TYPE`, not offsets into `--use-corrs`. Each product's
slice is computed from that product alone; surfchi2 used to give every
correlation's task all of `--use-corrs`, so the per-correlation images were
identical.

**Diagonal gains do not change chi-squared.** With weights propagated exactly,
`|inv(g_p) r inv(g_q)*|^2 w |g_p|^2 |g_q|^2 = |r|^2 w`. `--gtable` matters for
the waterfall (what you *see*), for Stokes products, and for forming the
residual from `DATA` and `MODEL_DATA`; a test pins the identity. radiomesh's
`WEIGHT_*` expressions are imaging weights (`w00 + w11` for Stokes I), not
inverse variances, which is why `utils/products.py` does not use them.

**Gains apply on-grid only.** Each gain axis must match the data's times and
channels or have length one. Off-grid solutions raise rather than being
interpolated.

**Colour scales default to log.** χ²/dof spans orders of magnitude; on a linear
scale one bad baseline renders every other cell black. The histogram bins follow
the same scale for the same reason.

**A synthetic MS needs more than the main table.** xarray-ms refuses to build
the MSv4 view unless `FEED` (validated against ANTENNA1/2), `STATE`, and the
`FIELD` direction columns are populated. `tests/fixtures/ms.py` does this.

**`--dataout` and `--imagesout` are deleted and recreated** on every `chi2` run.

**The canvas waterfall's plane cache is memory-heavy.** `msdata.cached_plane`
keeps four planes at ~9 bytes per cell (complex64 + flags), so 450 x 32768 is
~130 MB each; keep it complex64 and never cache `values`.

**Nothing cached may hold FLAG.** `msdata._baseline_flags` reads FLAG (or a
flag version) by row with arcae on every request; cached planes hold only the
values and the flags the data implies (gaps, gains), and `_with_flags` ORs FLAG
in, which is exact because `products.form` flags a product wherever any
correlation it reads is flagged. That is what lets a `Flagger` write, wrapped
in `msdata.writing(ms)`, cost one FLAG read to show instead of a partition
rebuild (25 s per scan on a MeerKAT MS). `invalidate()` is for data-column
rewrites only; never call it after a flag write.

**A killed flag write could brick the MS; the journal is what prevents it.**
casacore flushes a TiledShapeStMan by truncating its header file and writing
it again, with no fsync, so a kill in between leaves an MS that does not open.
`Flagger._write` journals the edit and those headers (fsynced) before writing,
fsyncs the storage managers' files after, and `flagging.recover()` (run by
`serve --allow-flagging` at startup) restores and rolls back. Any new write
path must go through `_write`. Never try to open a possibly broken MS inside
the server: a failed arcae open leaves a lock in casacore's in-process
registry and the next write hangs, so `_opens()` probes in a child process.

**`serve` opens only the gain tables it offers.** It has no authentication,
so `gtable` in a query string must not name arbitrary paths: the term `chi2`
used, `serve --gtable` ones, and `*.qc` terms next to the MS. Keep any new
path-valued query parameter on an allow-list the same way.

**`serve` must stop within seconds on SIGHUP, SIGINT or SIGTERM** (a dropped
ssh connection is a SIGHUP). `web/server.py` runs uvicorn, lets writes in
progress finish through `app.state.shutdown`, then `os._exit`s past threads
still reading: anyio's request workers are not daemons, and the interpreter
would otherwise wait out a minutes-long MS read. Any new background writer
must stop or finish inside that shutdown; any new child process must die with
the server (`flagging._PROBE` sets `PR_SET_PDEATHSIG` itself; never use a
`preexec_fn` in this threaded process). Under `nohup` a hangup stays ignored. `tests/test_shutdown.py` sends each
signal to the real command.

**`serve` carries no `@stimela_cab`** and must not. A long-running GUI is not a
batch task. `generate-cabs` skips undecorated functions, which is what keeps
`serve.yml` from existing.

**Python 3.10 is CLI-plus-container only.** Every `[full]`/`[web]` dependency
carries a `python_version >= '3.11'` marker, so on 3.10 the core imports fail
and the CLI falls back to the container (`python:3.11-slim`). Native execution
and `serve` need 3.11+.

**The xarray-ms/arcae pins point down, deliberately.** Write support (needed to
move `flag-chi2` onto `to_msv2`) is on the `0.4.0a*` line, which is cut from
later commits than `0.5.x`; `0.5.x` has none. Hence `arcae>=0.4.0a16,<0.5.0`
and `prerelease = "allow"`, as in pfb-imaging. Never raise the ceilings.
xarray-ms is **pinned to a commit of its `write-support` branch**
(`0.4.0-alpha.16`, not yet on PyPI) for the linear-time row-shape check
(xarray-ms #183: 25 s per scan open on a MeerKAT MS), reversed-baseline
conversion (#201) and the corrected/model data groups (#203); the Dockerfile
installs git to fetch it. Switch back to `xarray-ms>=0.4.0a16,<0.5.0` once that
alpha is released: PyPI rejects a package with a direct reference. Allowing prereleases also resolves dask-ms to `0.3.0a1`
and zarr to 3; the suite passes on both.

**New table reads go through arcae, not python-casacore.** surfvis is moving
to arcae + xarray-ms (issue #11). Two arcae quirks: boolean columns come back
as `uint8`, and `getcol(index=...)` rejects read-only row arrays -- copy
indices that came out of another `getcol`.

**A green test run proves less than it looks.** The heavy modules skip at
*import*, so pytest reports one skip per module: a lightweight run reports a
handful of passes and skips while most of the suite did not run.
`tests/test_suite_integrity.py` pins the per-module test counts statically so a
deletion fails loudly; update those counts deliberately when adding or removing
a test.

**Expect a regeneration when hip-cargo #114 lands.** `generate-function` emits
`MS = NewType("MS", Path)` while hip-cargo documents those types as UPath-backed
— false for a remote URI, since `S3Path` is not a `pathlib.Path` subclass. The
fix changes generated CLI source, so every `cli/*.py` here will need
regenerating with it.

**Browser JS hooks `htmx:afterSettle`, not `afterSwap`,** to act on new
content. At `afterSwap` htmx has not yet wired the new cells' `hx-get`, so a
programmatic `click()` does nothing. Static URLs carry `?v=<digest>` because
`StaticFiles` sends no `Cache-Control`: without it a browser paired new HTML
with an old stylesheet after an upgrade. The heatmap ships its per-cell data as
one JSON blob (`#grid-data`), not as attributes on 4000 cells.

## Direction of travel

The project is **moving away from Dask and distributed**. `core/chi2.py` and
`core/flag_chi2.py` still use dask-ms + dask arrays; the web layer already does
not. Before writing new parallel
or kernel code, consult `rarg-ray-patterns` (Ray actor autoscaling,
`wrap_future` bridging `ObjectRef` to asyncio) and `rarg-numba-patterns` (atomic
spinlocks, typed pointer intrinsics). The spawn workaround above is a band-aid
over the fork+threads architecture that this migration removes: numba atomics
would let the chi-squared kernel accumulate into one shared matrix, deleting the
process pool, the pickling and the parent reduction together.

**Manual flagging** from the waterfall (issue #16) is implemented; see
`docs/wiki/web-app.md` "Manual flagging". The write path is
`web/flagging.py`: selections are polygons in (time slot, channel), rasterised
on the server by cell centre and even-odd; writes need `serve
--allow-flagging`, save FLAG as a CASA flag version before the first write, and
keep an undo stack. An edit has an action, flag or unflag (`Edit.on(undo)`
says which way `_put_cells` goes); an unflag clears FLAG_ROW on every row it
reaches, since the waterfall ORs FLAG_ROW in, and recovery restores an edit's
cells to before it whatever its action. Edits apply to FLAG whatever flag
version the panel shows. The canvas draws selections (`static/wf/selection.mjs`
for the gestures, `select.mjs` for the cell rule, `flagtool.mjs` for the
wiring); `select.mjs` must agree with `flagging.rasterise` cell for cell,
which `tests/js/rasterise_cases.json` pins. No single key press or gesture
may both close a selection and write it. A selection's scope is the panel's
baseline, an antenna's baselines or the whole scan, and is one edit however
wide: an edit holds the cells it changed as compressed bit masks over the
selection's channel range, written in row chunks, never as cell indices.
Every edit, undo and rollback goes into the audit log
(`<ms>.flagversions/surfvis_flags.jsonl`), written before the journal is
retired, and the heatmap derives its stale markers from it
(`flagging.stale_cells`, `static/stale.mjs`). Staleness is per cell (the
zarr's `computed` times, else its `created` attr). `web/recompute.py`
recomputes stale cells by chi2's recipe -- FLAG only, rows as stored -- and
`Chi2Store.write_cells` is the one write path to the zarr; a test pins
agreement with `chi2` to 1e-9, so change both together. Any new write to
the MS goes through `Flagger`, and so checks `flagging.wait_unlocked` first:
casacore would otherwise wait without limit on any other process's table lock,
even an idle reader's, and the request would hang. Probe byte 0 of
`table.lock` only: every process with the table open holds byte 1, which
blocks nothing.

**The waterfall's colour scale ignores the flags menu.** It is set once per
plane from FLAG when first drawn and kept in `msdata._LIMITS`, outside the
plane LRU, so switching flag versions (or "none", `msdata.NO_FLAGS`), editing
flags or evicting the plane never rescales it.

## Agent skills

### Issue tracker

GitHub Issues on the fork `landmanbester/surfvis` (`origin`), via `gh`; `ratt-ru/surfvis` is `upstream`. See `docs/agents/issue-tracker.md`.

### Triage labels

The five defaults: needs-triage, needs-info, ready-for-agent, ready-for-human, wontfix. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: `GLOSSARY.md` and `docs/adr/` at the repo root (created lazily), alongside the canonical `docs/wiki/`. See `docs/agents/domain.md`.

## LLM wiki

`docs/wiki/` is the canonical reference for what is implemented; start at
`docs/wiki/index.md`. Each page's frontmatter carries a `last_verified_commit`.

**Update-as-you-touch:** if a change invalidates or extends a page, update it,
refresh its `last_verified_commit` (`git rev-parse --short HEAD`) and
`timestamp` in the same session, and add a line to `docs/wiki/log.md`.

| Rule file | Read it when editing |
|---|---|
| `.claude/rules/architecture.md` | `src/surfvis/**` — package layout, install modes, container fallback, cab generation. |
| `.claude/rules/python-standards.md` | any `**/*.py` — type hints, lazy imports, Typer syntax, hip-cargo types. |
| `.claude/rules/testing-and-ci.md` | `tests/**` or `.github/workflows/**` — round-trip tests, dev workflow, commits. |

Commits follow Conventional Commits; the changelog is generated from them by
git-cliff, and a `commit-msg` hook enforces the prefixes.
