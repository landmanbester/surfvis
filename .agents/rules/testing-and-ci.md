# Testing & CI/CD Guidelines

Read this when editing `tests/**` or `.github/workflows/**` files.

## 1. Round-Trip Tests

The round-trip tests in `tests/test_roundtrip.py` are **not optional** — they
are how this project guarantees that the committed `cli/*.py` and the committed
`cabs/*.yml` agree. They check both directions, against the committed files:

```
cli/<cmd>.py  ──(generate-cabs)──►      == cabs/<cmd>.yml   (as a parsed document)
cabs/<cmd>.yml ──(generate-function)──► == cli/<cmd>.py     (byte for byte)
```

- A **forward** failure means the committed cab is stale: regenerate it (the
  pre-commit hook does this on commit).
- A **reverse** failure means the wrapper differs from hip-cargo's output.
  Follow the regeneration loop in `docs/wiki/cli-contract.md`. Keep any draft
  YAML outside `src/surfvis/cabs/` and regenerate the committed cabs from the
  wrappers. Report incorrect generator output to hip-cargo.

Commands are discovered, not listed: a new module under `cli/` is covered with
no change to the test file, and a `@stimela_cab` command without a committed cab
fails `test_every_decorated_command_has_a_committed_cab`. Modules whose name
starts with `_` are skipped. It reads `CONTAINER_IMAGE` from
`_container_image.py` with `ast` rather than importing the package, so it needs
no `[full]` install.

The same file checks two contracts the round trip cannot see:

- `test_the_core_function_accepts_what_the_wrapper_passes`: the wrapper calls
  `<cmd>_core(**params)`, so every CLI parameter name must be a parameter of the
  core function, and every core parameter without a default must come from the
  CLI. It parses `core/` with `ast`, so heavy imports are not needed. A
  generated import whose module or function no longer exists fails the test;
  it skips only a hand-written wrapper, a core function from another package,
  or one that `core/<cmd>.py` re-exports, aliases or defines conditionally
  (e.g. in a `try`/`except ImportError`) rather than with a single `def`.
- `test_every_cab_command_is_registered_on_the_cli` checks that each public
  command name resolves to its wrapper in Typer's command table. This catches
  missing registrations, name collisions and callbacks wired to the wrong
  command. The lightweight install provides the CLI app.

`test_roundtrip.py` and `test_precommit.py` set `pytestmark = pytest.mark.unit`, so `pytest -m
unit` keeps them. Mark new test files too: `--strict-markers` rejects unknown
markers, but an unmarked file is silently deselected by `-m`.

After upgrading hip-cargo, a reverse failure across every command usually means
the emitter changed in that release: regenerate `cli/*.py` from the cabs.

## 2. Test Infrastructure

- Use `tempfile.TemporaryDirectory()` for isolated temp files. No test artifacts
  should ever be written to the repo directory; tests must clean up after
  themselves.
- For remote-URI behaviour, prefer fsspec's built-in `memory://` protocol — it
  needs no credentials and is fast.
- Any test hitting a real S3/GCS/Azure endpoint must be opt-in (gated on an env
  var) and excluded from required CI checks.

## 3. Mandatory Dev Workflow

After every code change run:

```bash
uv run ruff format . && uv run ruff check . --fix
```

This is non-negotiable — the pre-commit hook and CI both enforce it, and
generated code is formatted with the same configuration, so divergence breaks
the round-trip.

**Keep Ruff in sync.** When Ruff changes in `uv.lock`, update the
`astral-sh/ruff-pre-commit` revision in `.pre-commit-config.yaml` to
`v<locked version>`. `tests/test_precommit.py` checks that the hooks, CI
and `generate-function` use the same formatter.

**Keep the image's uv current.** Dependabot tracks the named
`FROM ghcr.io/astral-sh/uv:<version> AS uv` stage monthly. Verify that
`uv export --locked --no-dev --extra full --extra web` succeeds with that
version after a lockfile update. Keep the `uv_build` cap in sync with uv.

## 4. CI

- Pull requests into `master` and `dev-*` run CI. To test another branch
  manually, run `gh workflow run ci.yml --ref <branch>`. A merge does not
  trigger a second run. Coordinate any check name changes with the maintainer.
- `Code Quality` checks formatting and lint. `Tests (3.11)` and `Tests (3.13)`
  run the suite with all extras on x86. Set `UV_PYTHON` alongside
  `setup-python` so `.python-version` cannot override the matrix.
- `Lightweight install (3.10)` checks the `requires-python` floor by installing
  without extras and running `surfvis --help`, which imports every CLI module.
- The tbump release commit bypasses pull requests. `publish.yml` gates upload
  on quality and full tests on the newest matrix Python (3.13). Keep both
  `UV_PYTHON` and `setup-python` aligned with that version.
- `publish-container.yml` computes metadata once, builds the amd64 image,
  pushes by digest and publishes the tagged manifest. See
  `architecture.md` for the triggers and image tag policy.

## 5. Commits

- Use [Conventional Commits](https://www.conventionalcommits.org/):
  `<type>: <description>` (`feat`, `fix`, `refactor`, `perf`, `docs`, `test`,
  `ci`, `deps`, `chore`). Imperative mood, first line under 72 chars.
- The `update-cabs` bot tags its commit `[skip checks]` so its own push does
  not re-trigger it; **do not** add that tag to human commits.
