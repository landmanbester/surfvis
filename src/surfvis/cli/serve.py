"""Serve the chi-squared browser.

Deliberately NOT decorated with ``@stimela_cab``: a long-running GUI is not a
batch task and will never be part of a Stimela recipe. ``generate-cabs`` skips
undecorated commands, so no cab is produced for this module.
"""

from pathlib import Path
from typing import Annotated

import typer


def serve(
    data: Annotated[
        Path,
        typer.Option(
            ...,
            help="Chi-squared zarr written by 'surfvis chi2 --dataout'.",
            rich_help_panel="Inputs",
        ),
    ],
    ms: Annotated[
        Path | None,
        typer.Option(
            help="Measurement Set to read waterfalls from. Defaults to the path recorded in the dataset.",
            rich_help_panel="Inputs",
        ),
    ] = None,
    gtable: Annotated[
        list[str] | None,
        typer.Option(
            help="A gain term the waterfall may apply, e.g. gains.qc/NET. Repeatable. The term chi2 used, "
            "and terms in *.qc directories next to the MS, are offered without it; no other path is opened.",
            rich_help_panel="Inputs",
        ),
    ] = None,
    host: Annotated[
        str,
        typer.Option(
            help="Interface to bind to. The server has no authentication: 0.0.0.0 lets anyone who can reach "
            "this host browse the Measurement Set.",
            rich_help_panel="Server",
        ),
    ] = "127.0.0.1",
    port: Annotated[
        int,
        typer.Option(help="Port to listen on.", rich_help_panel="Server"),
    ] = 8000,
    allow_flagging: Annotated[
        bool,
        typer.Option(
            help="Let the browser write FLAG. FLAG is first saved as a CASA flag version, in the background "
            "from startup; on a large MS this takes minutes, and writes wait for it.",
            rich_help_panel="Flagging",
        ),
    ] = False,
    reload: Annotated[
        bool,
        typer.Option(help="Reload on source changes (development only).", rich_help_panel="Server"),
    ] = False,
    profile: Annotated[
        Path | None,
        typer.Option(
            help="Directory to write per-request timings (spans.jsonl, also printed) and cProfile dumps of "
            "requests slower than a second to. Summarise with 'python -m surfvis.web.profiling DIR'.",
            rich_help_panel="Server",
        ),
    ] = None,
    cache_gib: Annotated[
        float,
        typer.Option(
            min=0.0,
            help="Waterfall plane cache limit in GiB, shared across browser sessions. "
            "Grows on demand. Set to 0 to disable caching.",
            rich_help_panel="Server",
        ),
    ] = 0.5,
    batch_baselines: Annotated[
        int,
        typer.Option(
            min=1,
            help="Read up to this many baselines per scan together, prioritising high chi-squared pairs. "
            "Use 1 to read just the requested pair.",
            rich_help_panel="Server",
        ),
    ] = 32,
    scan_concurrency: Annotated[
        int,
        typer.Option(
            min=1,
            max=6,
            help="Maximum simultaneous waterfall scan reads. Use 1 for serial reads.",
            rich_help_panel="Server",
        ),
    ] = 2,
    overview_bins: Annotated[
        int,
        typer.Option(
            min=0,
            help="Target total bins for multi-scan waterfalls on slow links. Use 0 for screen resolution. "
            "Single-scan views always use screen resolution.",
            rich_help_panel="Server",
        ),
    ] = 0,
    preload: Annotated[
        bool,
        typer.Option(
            help="Warm the highest chi-squared baselines across scans for the first field, "
            "spectral window and product at startup. Uses the waterfall cache.",
            rich_help_panel="Server",
        ),
    ] = False,
    cprofile: Annotated[
        bool,
        typer.Option(
            "--cprofile/--no-cprofile",
            help="With --profile, collect Python call profiles. Use --no-cprofile for lower-overhead timings.",
            rich_help_panel="Server",
        ),
    ] = True,
):
    """
    Browse surfchi2 output and plot baseline waterfalls on demand.
    """
    try:
        cache_bytes = int(cache_gib * 1024**3)
    except (ValueError, OverflowError) as exc:
        raise typer.BadParameter("Expected a finite size in GiB.", param_hint="--cache-gib") from exc

    try:
        import msv4_utils  # noqa: F401
        import uvicorn
        import xarray_ms  # noqa: F401

        from surfvis.web.app import create_app
    except ImportError as exc:  # pragma: no cover - depends on install mode
        import sys

        hint = "pip install 'surfvis[web]'"
        if sys.version_info < (3, 11):
            hint += " -- note xarray-ms needs Python 3.11 or newer"
        raise typer.BadParameter(f"The web interface needs the optional extras: {hint} ({exc})") from exc

    mode = "flagging ENABLED -- FLAG may be modified" if allow_flagging else "read-only"
    typer.echo(f"surfvis serving {data} on http://{host}:{port} ({mode}, waterfall cache {cache_gib:g} GiB)")
    if host not in ("127.0.0.1", "localhost", "::1"):
        typer.echo(
            f"warning: listening on {host} without authentication; anyone who can reach it can use it"
            + (", and write flags." if allow_flagging else "."),
            err=True,
        )
    if not reload:
        from surfvis.web import server

        app = create_app(
            data,
            ms,
            gtables=gtable,
            allow_flagging=allow_flagging,
            profile=profile,
            cache_bytes=cache_bytes,
            batch_baselines=batch_baselines,
            scan_concurrency=scan_concurrency,
            preload=preload,
            overview_bins=overview_bins,
            cprofile=cprofile,
        )
        server.run(app, host=host, port=port)  # exits the process
        return

    # Reload re-imports the app in a worker process, so uvicorn needs an
    # import string; the options travel through the environment.
    import os

    from surfvis.web import app as web_app

    os.environ[web_app.ENV_DATA] = str(data)
    os.environ[web_app.ENV_MS] = str(ms) if ms is not None else ""
    os.environ[web_app.ENV_GTABLES] = os.pathsep.join(gtable or [])
    os.environ[web_app.ENV_FLAGGING] = "1" if allow_flagging else ""
    os.environ[web_app.ENV_PROFILE] = str(profile) if profile is not None else ""
    os.environ[web_app.ENV_CPROFILE] = "1" if cprofile else "0"
    os.environ[web_app.ENV_CACHE_BYTES] = str(cache_bytes)
    os.environ[web_app.ENV_BATCH] = str(batch_baselines)
    os.environ[web_app.ENV_CONCURRENCY] = str(scan_concurrency)
    os.environ[web_app.ENV_OVERVIEW_BINS] = str(overview_bins)
    os.environ[web_app.ENV_PRELOAD] = "1" if preload else ""
    uvicorn.run(
        "surfvis.web.app:app_from_env",
        factory=True,
        host=host,
        port=port,
        reload=True,
        reload_dirs=[str(Path(web_app.__file__).parent)],
    )
