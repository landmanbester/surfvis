---
type: reference
title: CLI, cab and core contract
description: How src/surfvis/cli, src/surfvis/cabs and src/surfvis/core stay in agreement, and the hip-cargo quirks this repo routes around.
tags: [cli, cabs, typer, stimela, round-trip]
timestamp: 2026-12-15
last_verified_commit: 5bf9f57
---

# CLI, cab and core contract

Source: `src/surfvis/cli/*.py` (wrappers), `src/surfvis/cabs/*.yml`
(generated), `src/surfvis/core/*.py` (implementations),
`tests/test_roundtrip.py` (the enforcement).

## The three layers

| Layer | Imports | Written by |
|---|---|---|
| `cli/<cmd>.py` | `typer`, `hip_cargo` only | Hand-edited, then **regenerated to canonical form** (see below) |
| `cabs/<cmd>.yml` | — | `hip-cargo generate-cabs`, never by hand |
| `core/<cmd>.py` | numpy, dask, daskms, matplotlib, pyrap, numba | Hand-written |

The lightweight install must be able to import `cli/`. The four batch
wrappers use `hip-cargo~=0.5.0` and import the UPath-backed `MS` and
`Directory` types from `hip_cargo`. Parsing a URI does not give casacore
remote access to a Measurement Set.

Each wrapper builds one `params` dict. With `--backend auto`, hip-cargo checks
the required extras and remote paths, then the wrapper imports the core
module. A dependency `ImportError` in those steps prints a diagnostic to stderr
and triggers container fallback. Native mode and errors importing surfvis
itself always re-raise. The call to `<cmd>_core(**params)` runs outside the
handler so an error during execution cannot cause a second run.
`serve.py` is hand-written and has no cab or fallback.

`utils/chisq.py` and `utils/plotting.py` are heavy too. They are imported from
`core/` only.

## Round-trip is the contract

`tests/test_roundtrip.py` discovers commands and checks the committed files
in both directions. It compares parsed cab YAML and checks regenerated Python
byte for byte. Missing or orphaned cabs, incorrect CLI names or callbacks and incompatible
core parameter names also fail the suite. `tests/test_precommit.py` keeps the
Ruff hook revision aligned with the version in `uv.lock`.

To change a signature, set `cmd` to the module name and follow this loop.

```bash
cmd=chi2
# 1. edit src/surfvis/cli/$cmd.py by hand
uv run --no-sync hip-cargo generate-cabs --module 'src/surfvis/cli/*.py' --output-dir src/surfvis/cabs
# 2. regenerate the wrapper from the cab and adopt it verbatim
uv run --no-sync hip-cargo generate-function --cab-file src/surfvis/cabs/$cmd.yml \
    --output-file src/surfvis/cli/$cmd.py --config-file pyproject.toml
# 3. regenerate cabs again (the adopted file may reflow help strings)
uv run --no-sync hip-cargo generate-cabs --module 'src/surfvis/cli/*.py' --output-dir src/surfvis/cabs
uv run pytest tests/test_roundtrip.py
```

Register new commands in `cli/__init__.py`. Discovery is automatic.

### CLI dialect

A cab and a CLI module are two renderings of one definition. Hip-cargo
generates either from the other.

That bijection is why the writable language is closed: a typer construct with no
cab representation cannot survive the round trip. `typer.Argument` and
`typer.Option("-x", "--ex", ...)` are both rejected at parse time, with a message
naming the rule. So **required parameters are options, not positional CLI
arguments** — `--ms`, not a bare `MS` — and flag names derive from the parameter
name, so surfvis has no short flags. Those are properties of the format, not
compromises this project made.

The cab still records `policies: {positional: true}` for required inputs, which
is correct and unrelated: `flavour: python` means Stimela calls the *core*
function, where `ms` genuinely is the first positional argument.

Upstream reference: hip-cargo's
[`docs/wiki/cli-dialect.md`](https://github.com/landmanbester/hip-cargo/blob/main/docs/wiki/cli-dialect.md).

## Help strings

Hip-cargo 0.5.0 preserves Unicode such as `°`, `λ` and `μ` in cab help.
The former failure cases for a trailing colon, a channel number preceded
by a hash and a leading dash also load back as the original strings.

## A fixed quirk worth keeping the shape of

`= -1` in a CLI signature used to emit `default: '-1'` — a string under
`dtype: int`. That was landmanbester/hip-cargo#109 and is fixed in 0.4.0. surfvis
keeps `| None = None` for every "unset" sentinel (`--i`, `--j`, `--scale`,
`--ntimes`) regardless, because it is the honest expression of "not set" and it
makes the cab nullable rather than sentinel-valued. The core functions still
honour an explicit `-1`, e.g. `ant1 = -1 if i is None else i`, so old command
lines keep working.

## Per-command specifics

- **`flag-chi2` rewrites the MS in place.** Its `ms` input carries
  `StimelaMeta(writable=True)`, which becomes `writable: true` in the cab and
  makes the container-fallback runner bind-mount the MS read-write. Drop it and
  flagging silently fails inside a container.
- **`surf` and `chi2` declare `@stimela_output` decorators** for `opdir`, and
  `dataout`/`imagesout` respectively. An output name must be the kebab-case form
  of the matching parameter name, otherwise the parameter is emitted as *both*
  an input and an output.
- **List-valued options use `ListInt` + `parse_list_int`**, not `list[int]`:
  `--spw 0,1,2`, `--use-corrs 0,3`, `--respect-ants 12,41`. See hip-cargo's
  README §Quirks for why Click cannot type these as `list[int]`.
- **`--plot` is a `Literal`**, which becomes `choices:` in the cab. `core/surf.py`
  re-validates against `VALID_PLOTS` because Stimela calls the core function
  directly and does not go through Typer.

## Image tag lifecycle

`src/surfvis/_container_image.py` supplies the image tag for every cab.
Agents leave it unchanged. The maintainer can set a branch tag and dispatch
`gh workflow run publish-container.yml --ref <branch>` to build it on demand.
Slashes become dashes, so `feat/x` publishes as `:feat-x`.

Where the workflows are enabled, pushes to `master` publish `:latest` and
`update-cabs` resets the tag to `latest`. The fork disables both workflows.
For releases, `tbump` sets the version and regenerates cabs before committing.
The amd64 image installs the locked `full` and `web` extras. It needs Git
while `xarray-ms` is pinned to a commit.
