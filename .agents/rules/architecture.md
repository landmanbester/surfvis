# Architectural Rules & Domain Logic

Read this when editing `src/surfvis/**` files.

## 1. Package Layout

```
surfvis/
├── src/surfvis/
│   ├── __init__.py
│   ├── _container_image.py    # CONTAINER_IMAGE — single source of truth for the image tag
│   ├── cli/                   # Lightweight Typer wrappers. THIS is what generate-cabs parses.
│   │   ├── __init__.py        # Builds the Typer `app` and registers subcommands
│   │   └── chi2.py            # One file per subcommand
│   ├── core/                  # Real implementations. Heavy deps live here.
│   │   ├── __init__.py
│   │   └── chi2.py            # Mirrors cli/chi2.py — same function name, no decorators
│   ├── utils/                 # Heavy helpers for core/; products.py and gains.py are shared with web/
│   ├── web/                   # `surfvis serve`: FastAPI + htmx. No cab, by design.
│   │   ├── app.py, server.py  # FastAPI routes; uvicorn and clean shutdown
│   │   ├── store.py, msdata.py, render.py, planes.py
│   │   ├── flagging.py, recompute.py   # the FLAG write path; stale chi2 cells
│   │   ├── profiling.py
│   │   ├── templates/         # htmx partials
│   │   └── static/            # style.css, app.js, htmx.min.js (served with ?v=<digest>)
│   └── cabs/                  # AUTO-GENERATED Stimela YAMLs. Do NOT hand-edit.
│       ├── __init__.py
│       └── chi2.yml
├── tests/
│   ├── test_install.py
│   └── test_roundtrip.py      # Guards the CLI → cab → CLI round-trip
├── Dockerfile                 # Builds the image referenced by _container_image.py
├── pyproject.toml
├── tbump.toml                 # Release tooling — updates _container_image.py + cabs
├── .pre-commit-config.yaml    # Runs generate-cabs on every commit
└── .github/workflows/
    ├── ci.yml
    ├── publish.yml             # PyPI on tag push
    ├── publish-container.yml   # ghcr.io on release, master push or manual dispatch
    └── update-cabs.yml         # Regenerates cabs on merge to master
```

### Role of each directory

| Directory | What lives there | What does NOT live there |
|---|---|---|
| `cli/` | Thin Typer wrappers with `@stimela_cab` (and optional `@stimela_output`). One file per command. **Imports from `core/` must be lazy** (inside the function body). | Heavy imports at module top. Business logic. NumPy / pandas / domain libs. |
| `core/` | The actual implementation. Type-hinted function with the same name as the CLI wrapper, but **no Typer / hip-cargo decorators**. Free to import anything. | Typer. `@stimela_cab`. UI concerns. `typer.Exit(...)`. |
| `web/` | The browser behind `surfvis serve`, imported only by `cli/serve.py` (lazily). Reads the `chi2` zarr and the MS. Writes FLAG only through `flagging.Flagger`, and the zarr only through `Chi2Store.write_cells`, both only under `--allow-flagging`. | Dask. `@stimela_cab`. Any other write path to the MS. |
| `cabs/` | Generated `<command>.yml` files. Committed to source control. Loaded by Stimela. | Anything you wrote by hand. Drift from `cli/*.py`. |

### Adding a new command

1. Create `src/surfvis/cli/<name>.py` with a `@stimela_cab`-decorated
   Typer function. Lazily import the core implementation inside the function.
2. Create `src/surfvis/core/<name>.py` with the real implementation —
   same function name, no decorators, free to import heavy deps.
3. Register the new command in `src/surfvis/cli/__init__.py` (next to
   the existing registrations; mirror their pattern).
4. Commit. The pre-commit hook regenerates `src/surfvis/cabs/<name>.yml`
   automatically.

**Never** create files under `cabs/` by hand. They are derived artefacts.

## 2. Lightweight vs Full Installation

This package supports two install modes. The split is what makes the
container-fallback pattern below work.

| Mode | Command | What it pulls | When to use |
|---|---|---|---|
| **Lightweight** | `pip install surfvis` | `hip-cargo` + `typer` only | Cab consumers (Stimela), CI machines that only need to dispatch commands into containers, anyone who already has the project's container image available. |
| **Full** | `pip install surfvis[full]` | Lightweight + everything listed under `[project.optional-dependencies].full` in `pyproject.toml` | Local development; native (non-container) execution. |

The lightweight install supports the four batch commands because
the generated CLI wrappers fall back to running the same command inside the
project's container if required dependencies are missing (see §3). The
hand-written `serve` command requires `[full,web]` and runs natively.

### When you add a heavy dep

- Add it to `[project.optional-dependencies].full` in `pyproject.toml`, **not**
  to the top-level `dependencies`. The top-level list must stay tiny so the
  lightweight install remains lightweight.
- Import it **only from inside `core/`**. Never import it from `cli/` at module
  scope.

## 3. Container Fallback & Backends

Every generated CLI wrapper in `cli/*.py` follows the same shape (this is
emitted by `hip-cargo generate-function`, but the pattern matters when you
write a new command by hand too):

```python
def my_command(...):
    params = dict(...)  # every parameter, built once
    if backend == "native" or backend == "auto":
        try:
            from hip_cargo.utils.runner import preflight
            preflight(my_command, params)  # extras this run needs, remote URIs
            from surfvis.core.my_command import my_command as my_command_core
        except ImportError as exc:
            # A failed import from this package is a bug, not a missing install.
            if backend == "native" or (exc.name or "").split(".")[0] == "surfvis":
                raise
            typer.echo(f"Cannot run natively ({exc!r}); falling back to a container.", err=True)
        else:
            my_command_core(**params)
            return
    # Heavy deps missing OR backend explicitly chose a container → run in container.
    from hip_cargo.utils.config import get_container_image
    from hip_cargo.utils.runner import run_in_container
    image = get_container_image("surfvis")
    run_in_container(my_command, params, image=image, backend=backend, ...)
```

Only the pre-flight and the imports sit inside the `try`. The pre-flight reads
package metadata, imports nothing heavy, and raises `ImportError` when a
requirement of the `full` extra is missing, or when none of its requirements
applies here (Python 3.10, where every line is marked 3.11+). An installed
version that `pyproject.toml` excludes only warns. It does the same for the
extra of any parameter this run sets away from its default that declares one
(below), then checks remote URIs. The core call runs in
`else:`, so an `ImportError` raised *during* a run propagates with its real
traceback instead of re-running the command in a container. A failed import
whose module lies in `surfvis` itself (a renamed symbol, a deleted module)
is re-raised too: it is a bug, not a missing install. Any other caught
`ImportError` is printed to stderr before the fallback, so an unexpected
container run (a dependency that is installed but unusable) can be diagnosed.
Consequences:

- **Keep heavy imports at module scope in `core/` where possible.**
  Every dependency `core/` imports, eagerly or lazily, belongs in `full`
  (or in an extra a parameter declares). The pre-flight decides from that
  list, so a deferred import of a `full` dependency is safe; a dependency
  missing from the list is only caught if `core/` imports it at module scope.
- **Declare an extra that only some options need** on those parameters, e.g.
  `StimelaMeta(metadata={"requires_extra": "casacore"})` on `phase_dir`. The
  pre-flight checks that extra only when the parameter differs from its
  default, so runs without the option stay native. The key rides in the cab's
  `metadata` and round-trips; naming an extra `pyproject.toml` does not define
  raises `ValueError`.
- **Raise an environment check at import time.** An `ImportError` (or a
  subclass) that should send the command to the container, for example a
  check that two installed libraries are compatible, must be raised while
  `core/<name>.py` is imported: put the call at module scope, next to the
  heavy imports. Raised from inside the core function, it fails the run like
  any other error. Leave its `name` unset; a `name` inside `surfvis`
  marks it as a bug and re-raises it.
- **Core parameter names must match the CLI's.** The core function is called
  with `**params`, keyed by the CLI parameter names; `tests/test_roundtrip.py`
  fails when they disagree.

### How `--backend` flows

Every cab command auto-grows two parameters via `hip-cargo generate-function`:

| Flag | Values | Effect |
|---|---|---|
| `--backend` | `auto` (default), `native`, `apptainer`, `singularity`, `docker`, `podman` | `auto` tries native then falls back to a detected container runtime. `native` forces in-process execution and surfaces the `ImportError` if `[full]` is not installed. The explicit backends skip the native attempt entirely and dispatch into the matching runtime. |
| `--always-pull-images` | bool | Forces a fresh `pull` before each container run. |

Both flags are decorated with `StimelaMeta(skip=True)` so they appear in the
Python CLI but **not** in the generated cab YAML — Stimela manages container
execution on its own side and doesn't need them.

### Image resolution

**Agents never change the image tag.** Do not edit `CONTAINER_IMAGE`
in `src/surfvis/_container_image.py` or the
`image:` line in `cabs/*.yml`; whatever value is on the branch is the
maintainer's choice. The tag is set by:

1. **Merge to `master`:** The `update-cabs.yml` workflow resets the
   tag to `latest` and regenerates cabs in a `[skip checks]` commit;
   `publish-container.yml` builds `:latest`.
2. **Releases:** `tbump <version>` rewrites the tag to the semantic version and
   regenerates cabs as a `before_commit` hook; the `v*` tag builds that image.
3. **Feature branches (maintainer only, optional):** PR pushes build nothing.
   To test a branch image, the maintainer sets the tag by hand to the branch
   name with `/` → `-` (`feat/x` → `:feat-x`) and runs
   `gh workflow run publish-container.yml --ref <branch>`. A branch tag merged
   into `master` would conflict with the `update-cabs` reset.

The fork disables both image publishing and the cab reset in Actions settings.

### GPU passthrough & extra run-args

For a GPU image, declare it in `src/surfvis/_container_image.py` alongside
`CONTAINER_IMAGE`:

```python
GPU = True                  # True | False | "auto" | a device spec ("device=0,1")
RUN_ARGS_APPTAINER = []     # per-backend extras: _DOCKER / _PODMAN / _APPTAINER / _SINGULARITY
```

On the container-fallback path the runner translates `GPU` per runtime (`--gpus`
for docker, CDI `--device nvidia.com/gpu=...` for podman, `--nv` for
apptainer/singularity) and appends the matching `RUN_ARGS_*` verbatim. `"auto"`
only requests a GPU when one is detected (and, for docker/podman, the NVIDIA
Container Toolkit is present). Override per-invocation with `HIP_CARGO_GPUS`
(e.g. `HIP_CARGO_GPUS=none`) and `HIP_CARGO_RUN_ARGS`. These constants live only
in `_container_image.py` — they are deliberately kept out of the cab YAML, since
Stimela manages its own container execution. Explicit device specs (e.g. `device=0,1`) target docker and apptainer/singularity; on podman prefer `True`/`"auto"`/`"all"` since CDI uses a different device grammar.

### Remote URIs (S3 / GCS / Azure)

Path-typed parameters (`File`, `Directory`, `MS`, `URI`) accept both local
paths and remote URIs (`s3://...`, `gs://...`, `az://...`). When the path is
remote:

- `_resolve_mounts` skips it (nothing to bind-mount).
- The pre-flight imports the fsspec backend for every remote
  protocol in use, then checks existence for `must_exist` params.
- `run_in_container` forwards the matching credentials (`AWS_*`, `~/.aws`,
  `GOOGLE_APPLICATION_CREDENTIALS`, `~/.config/gcloud`, `AZURE_*`, `~/.azure`).

Users who want native remote access install the right extra: `pip install
hip-cargo[s3]`, `[gcs]`, or `[azure]`. Without it, the pre-flight raises
`ImportError` before any work starts, and the wrapper's `except ImportError`
can fall back to a container. The image also needs the matching backend.

**These mechanics stop at the wrapper.** `parse_upath` hands `core/` a `UPath`;
whether a command actually works on a remote URI depends on what `core/` does
with it. Implementations built on `os.*`, `open()`, `shutil` or C libraries
(casacore, CFITSIO, HDF5) are local-only: they fail on a remote path even though
the CLI accepted it, and the container fallback runs the same `core/` code, so
it fails there too.

**Before claiming remote-URI support for a command** (in a README, a docstring,
or `help=`), read its `core/` implementation. If it is local-only, say so, or
make `core/` go through the `UPath` it receives (`.open()`, `.read_bytes()`,
`.exists()`, `fsspec`) instead of `os.path`.

## 4. Cab Generation is Automatic

**The `src/surfvis/cabs/*.yml` files are generated artefacts. Never edit
them by hand.** Regenerate them with `hip-cargo generate-cabs` instead:
running it by hand is part of the CLI regeneration loop
(`docs/wiki/cli-contract.md`) and is harmless, since it is deterministic.

Three automated paths keep them in sync with `cli/*.py`:

1. **Pre-commit hook** (`.pre-commit-config.yaml`): on every commit, runs
   `uv run --no-sync hip-cargo generate-cabs --module src/surfvis/cli/*.py --output-dir
   src/surfvis/cabs`. If it modifies files, pre-commit will "fail" the
   commit — re-run `git add -u && git commit` to include the updates.
2. **`update-cabs.yml` workflow**: on merge to `master`, resets the
   container tag to `latest` and regenerates cabs in a `[skip checks]` commit.
3. **`tbump`**: on release, rewrites the container tag to the version and
   regenerates cabs.

If you ever see a cab YAML in a diff that wasn't generated by one of these
three paths, that's a bug — revert it and edit the corresponding `cli/*.py`
instead.

> **Heads-up:** `generate-cabs` resolves the `image:` field from the *installed*
> package metadata. Activate the project venv (so `surfvis` is importable)
> before committing — otherwise the regenerated cab is written without an
> `image:` field.

### How CLI source maps to cab YAML

- `@stimela_cab(name=..., info=...)` → the cab's name and top-level info.
- `@stimela_output(...)` → entries under `outputs:` in the cab.
- Each Typer parameter → an entry under `inputs:` (dtype inferred from the type
  hint, `info` from `help=`, defaults from `= ...`).
- `Annotated[..., StimelaMeta(skip=True)]` → omitted from the cab (used for
  `--backend`, `--always-pull-images`, etc.).
- `Annotated[..., StimelaMeta(metadata={"rich_help_panel": "Inputs", "tunable":
  True})]` → flows into the cab's `metadata:` dict.
- Inline comments after `Annotated[...]` rows are preserved through the round
  trip — they show up as `# noqa: ...` or similar on the matching cab field.
