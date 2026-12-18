"""Batched MS reads and the waterfall plane cache."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import pytest

from tests.conftest import needs_web

np = pytest.importorskip("numpy")
pytestmark = pytest.mark.integration


@pytest.fixture
def ms_path() -> Iterator[str]:
    with TemporaryDirectory() as directory:
        yield str(Path(directory) / "test.ms")


@needs_web
def test_prefetch_outliers_and_profile(chi2_zarr: dict, profile_dir: Path) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import profiling
    from surfvis.web.app import create_app

    try:
        with TestClient(
            create_app(chi2_zarr["zarr"], profile=profile_dir, batch_baselines=2, cprofile=False)
        ) as client:
            url = "/waterfall.bin?field=0&spw=0&scan=all&band=2&c=XX"
            assert client.get(url + "&p=0&q=1").status_code == 200
            # The known outlier is (1, 5). Change order and drill down.
            assert client.get(url.replace("scan=all", "scan=2") + "&p=5&q=1").status_code == 200
            assert client.get(url + "&p=3&q=4").status_code == 200
    finally:
        profiling.enable(None)
    records = map(json.loads, (profile_dir / "spans.jsonl").read_text().splitlines())
    first, hot, other = [r for r in records if r["path"] == "/waterfall.bin"]
    assert first["counters"]["baselines_read"] == 2
    assert first["counters"]["prefetched_planes"] == 1
    assert sum(s["name"] == "read RESIDUAL" for s in first["spans"]) == 1
    assert hot["counters"]["prefetch_hits"] == hot["counters"]["plane_hits"] == 1
    assert "visibility_bytes" not in hot["counters"]
    assert hot["counters"]["flag_bytes"] == first["counters"]["flag_bytes"]
    assert other["counters"]["plane_misses"] == 1


@needs_web
def test_batched_gains_model_and_stokes(chi2_corrected: dict) -> None:
    from surfvis.web import msdata

    ms = chi2_corrected["ms"]["path"]
    pairs = [("m001", "m005"), ("m000", "m003"), ("m002", "m004")]
    cache = msdata.PlaneCache(1024**2, batch_baselines=3)
    for p, q in pairs:
        args = (ms, 0, 0, 2, q, p, "V", "DATA")
        opts = dict(model="MODEL_DATA", gtable=chi2_corrected["gtable"])
        got = msdata.cached_plane(*args, cache=cache, ranked_pairs=pairs, **opts)
        expected = msdata.waterfall(*args, **opts)
        assert (got.antenna1, got.antenna2) == (expected.antenna1, expected.antenna2)
        np.testing.assert_array_equal(got.plane, expected.plane.astype(np.complex64))
        np.testing.assert_array_equal(got.flags, expected.flags)
    assert len(cache._entries) == 3 and not cache._pending


@needs_web
def test_prefetched_reversed_crosshand_and_live_edits(ms_path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import arcae
    from casacore.tables import table

    from surfvis.web import msdata
    from surfvis.web.flagging import Flagger
    from tests.fixtures.ms import make_ms
    from tests.test_flagging import _rect

    ms = ms_path
    make_ms(ms, nant=3, nscan=1, hot=None)
    with arcae.table(ms) as source:
        a, b = source.getcol("ANTENNA1").copy(), source.getcol("ANTENNA2").copy()
    with table(ms, readonly=False, ack=False) as t:
        first, second = np.flatnonzero((a == 0) & (b == 1))[:2]
        a[first], b[first] = 1, 0
        t.putcol("ANTENNA1", a)
        t.putcol("ANTENNA2", b)
        t.removerows([int(second)])

    cache = msdata.PlaneCache(1024**2, batch_baselines=2)
    args = (ms, 0, 0, 1, "m000", "m001", "XY", "DATA")
    expected = msdata.waterfall(*args)
    pairs = [("absent", "m000"), ("m000", "m000"), ("m000", "m001")]
    msdata.cached_plane(ms, 0, 0, 1, "m000", "m002", "XY", "DATA", cache=cache, ranked_pairs=pairs)
    assert len(cache._pending) == 1
    monkeypatch.setattr(msdata, "_formed", lambda *a: pytest.fail("did not reuse batch"))
    Flagger(ms).apply(0, 0, 1, "m000", "m001", np.array(_rect(0, 0, 5, 5)), corr_idx=[1])
    got = msdata.cached_plane(*args, cache=cache)
    np.testing.assert_array_equal(got.plane, expected.plane.astype(np.complex64))
    assert got.missing_slots == (1,) and got.flags[0, 5]
    assert not msdata.cached_plane(*args, cache=cache, flagversion=msdata.NO_FLAGS).flags[0, 5]


@needs_web
def test_prefetch_budget_and_eviction(tiny_ms: dict) -> None:
    from surfvis.web import msdata

    ms = tiny_ms["path"]
    pairs = [("m000", f"m00{i}") for i in range(1, 6)]
    size = 9 * 12 * 32 + 8 * (12 + 32 + 12)

    def read(i: int) -> np.ndarray:
        return msdata.cached_plane(
            ms, 0, 0, 1, *pairs[i], "XX", "DATA", cache=cache, ranked_pairs=pairs, scan_count=2
        ).plane

    cache = msdata.PlaneCache(4 * size, batch_baselines=5)
    original = read(0)
    assert len(cache._pending) == 1  # leave capacity for scan two
    for i in (2, 4, 1):
        read(i)
        assert cache._bytes <= cache.budget
    assert read(0) is original  # speculation cannot evict an opened plane
    for cache in (msdata.PlaneCache(0, 8), msdata.PlaneCache(size, 8), msdata.PlaneCache(10 * size, 1)):
        read(0)
        assert not cache._pending and cache._bytes <= cache.budget


@needs_web
def test_overlapping_requests_share_batch(tiny_ms: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from surfvis.web import msdata

    entered, release = Event(), Event()
    real = msdata._formed
    calls = []

    def wait(*args: object) -> list[msdata.Waterfall]:
        calls.append(1)
        entered.set()
        assert release.wait(timeout=10)
        return real(*args)

    monkeypatch.setattr(msdata, "_formed", wait)
    cache = msdata.PlaneCache(1024**2, batch_baselines=2)
    pairs = [("m000", "m001"), ("m001", "m002")]

    def read(i: int) -> msdata.Waterfall:
        return msdata.cached_plane(tiny_ms["path"], 0, 0, 1, *pairs[i], "XX", "DATA", cache=cache, ranked_pairs=pairs)

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(read, 0)
        assert entered.wait(timeout=10)
        two = pool.submit(read, 1)
        release.set()
        assert one.result(timeout=10).antenna1 == "m000"
        assert two.result(timeout=10).antenna1 == "m001"
    assert len(calls) == 1


@needs_web
def test_preload_cli_and_reload(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    pytest.importorskip("httpx2")
    import uvicorn
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from surfvis.cli import app
    from surfvis.web import app as web_app
    from surfvis.web import msdata, server

    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setattr(msdata, "_baseline_flags", lambda *a: pytest.fail("preloaded FLAG"))
    checked = []

    def inspect(application: FastAPI, **kwargs: object) -> None:
        state = application.state
        state.preloader.join(timeout=20)
        assert not state.preloader.is_alive()
        cache = state.plane_cache
        assert cache.scan_concurrency == 3 and cache.batch_baselines == 2
        assert not cache._entries and len(cache._pending) == 4
        assert {recipe.scan for recipe, pair in cache._pending} == {1, 2}
        with TestClient(application) as client:
            panel = client.get("/waterfall?field=0&spw=0&scan=all&c=XX&p=0&q=1")
            assert 'data-overview-bins="12345"' in panel.text
        checked.append(True)

    monkeypatch.setattr(server, "run", inspect)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: inspect(web_app.app_from_env()))
    args = ["serve", "--data", str(chi2_zarr["zarr"]), "--overview-bins", "12345"]
    runner = CliRunner()
    for more in ([], ["--reload"]):
        result = runner.invoke(app, [*args, "--preload", "--batch-baselines", "2", "--scan-concurrency", "3", *more])
        assert result.exit_code == 0, result.exception
    assert len(checked) == 2
    for bad in (
        ["--overview-bins", "-1"],
        ["--batch-baselines", "0"],
        ["--scan-concurrency", "0"],
        ["--scan-concurrency", "7"],
    ):
        assert runner.invoke(app, args + bad).exit_code == 2


@needs_web
def test_failed_batch_retries_only_requested_pair(tiny_ms: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    import xarray as xr

    from surfvis.web import msdata

    ms = tiny_ms["path"]
    calls = []
    isel = xr.Variable.isel

    def reject_multiple(self: xr.Variable, indexers: dict | None = None, **kwargs: object) -> xr.Variable:
        if indexers and "baseline_id" in indexers and "polarization" in indexers:
            count = len(indexers["baseline_id"])
            calls.append(count)
            if count > 1:
                raise ValueError("unreadable neighbouring baseline")
        return isel(self, indexers, **kwargs)

    monkeypatch.setattr(xr.Variable, "isel", reject_multiple)
    cache = msdata.PlaneCache(1024**2, batch_baselines=2)
    args = (ms, 0, 0, 1, "m000", "m001", "XX", "DATA")
    pair = msdata.cached_plane(*args, cache=cache, ranked_pairs=[("m001", "m002")])
    assert pair.plane is msdata.cached_plane(*args, cache=cache).plane
    assert calls == [2, 1] and not cache._pending


@needs_web
def test_server_limits_parallel_misses(tiny_ms: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from surfvis.web import msdata

    cache = msdata.PlaneCache(1024**2, scan_concurrency=1)
    real = msdata._formed
    first, second, release = Event(), Event(), Event()

    def pause(*args: object) -> list[msdata.Waterfall]:
        if args[3] == 1:
            first.set()
            assert release.wait(timeout=10)
        else:
            second.set()
        return real(*args)

    monkeypatch.setattr(msdata, "_formed", pause)

    def read(scan: int) -> msdata.Waterfall:
        return msdata.cached_plane(tiny_ms["path"], 0, 0, scan, "m000", "m001", "XX", "DATA", cache=cache)

    with ThreadPoolExecutor(max_workers=2) as pool:
        one = pool.submit(read, 1)
        assert first.wait(timeout=10)
        two = pool.submit(read, 2)
        assert not second.wait(timeout=0.2)
        release.set()
        assert one.result(timeout=10).scan == 1
        assert two.result(timeout=10).scan == 2 and second.is_set()


@needs_web
def test_preload_skips_absent_top_pair(chi2_zarr: dict, ms_path: str) -> None:
    import arcae
    from casacore.tables import table

    from surfvis.web.app import create_app
    from tests.fixtures.ms import make_ms

    ms = ms_path
    make_ms(ms)
    with arcae.table(ms) as source:
        hot = (source.getcol("ANTENNA1") == 1) & (source.getcol("ANTENNA2") == 5)
        missing = np.flatnonzero(hot & (source.getcol("SCAN_NUMBER") == 2)).tolist()
    with table(ms, readonly=False, ack=False) as t:
        t.removerows(missing)
    state = create_app(chi2_zarr["zarr"], ms=ms, preload=True, batch_baselines=2).state
    state.preloader.join(timeout=20)
    assert not state.preloader.is_alive()
    per_scan = {scan: [pair for recipe, pair in state.plane_cache._pending if recipe.scan == scan] for scan in (1, 2)}
    assert ("m001", "m005") in per_scan[1]
    assert ("m001", "m005") not in per_scan[2]
    assert len(per_scan[1]) == len(per_scan[2]) == 2


@needs_web
@pytest.mark.parametrize("role", ["column", "model"])
def test_flag_cannot_enter_a_plane_batch(chi2_zarr: dict, role: str) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web.app import create_app

    app = create_app(chi2_zarr["zarr"], warm=False)
    with TestClient(app) as client:
        response = client.get(f"/waterfall.bin?field=0&spw=0&scan=1&c=XX&p=0&q=1&{role}=FLAG")
    assert response.status_code == 404 and "FLAG" in response.json()["detail"]
    assert app.state.plane_cache._bytes == 0


@pytest.fixture
def column_reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    import xarray as xr

    calls = []
    isel = xr.Variable.isel

    def track(self: xr.Variable, indexers: dict | None = None, **kwargs: object) -> xr.Variable:
        if indexers and "baseline_id" in indexers and "polarization" in indexers:
            calls.append(len(indexers["baseline_id"]))
        return isel(self, indexers, **kwargs)

    monkeypatch.setattr(xr.Variable, "isel", track)

    return calls


@needs_web
def test_only_prefetch_what_can_be_retained(tiny_ms: dict, column_reads: list[int]) -> None:

    from surfvis.web import msdata

    pairs = [("m000", f"m00{i}") for i in range(1, 7)]
    size = 9 * 12 * 32 + 8 * (12 + 32 + 12)
    cache = msdata.PlaneCache(3 * size, batch_baselines=3, scan_concurrency=1)

    def read(i: int, ranked: list[tuple[str, str]] | None = None) -> None:
        msdata.cached_plane(tiny_ms["path"], 0, 0, 1, *pairs[i], "XX", "DATA", cache=cache, ranked_pairs=ranked)

    read(0)
    read(1, pairs[2:])
    read(2)
    read(5, pairs[3:5])
    assert column_reads == [1, 2, 1]


@needs_web
def test_oversize_preload_skips_column_reads(chi2_zarr: dict, column_reads: list[int]) -> None:

    from surfvis.web.app import create_app

    state = create_app(chi2_zarr["zarr"], preload=True, cache_bytes=1).state
    state.preloader.join(timeout=20)
    assert not state.preloader.is_alive() and not column_reads


@needs_web
def test_disconnected_request_skips_queued_scan(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("httpx2")
    from fastapi import Request
    from fastapi.testclient import TestClient

    from surfvis.web import msdata
    from surfvis.web.app import create_app

    app = create_app(chi2_zarr["zarr"], warm=False, scan_concurrency=1)
    cache = app.state.plane_cache
    queued, disconnected = Event(), Event()
    acquire = cache._readers.acquire

    def wait(blocking: bool = True) -> bool:
        if blocking:
            queued.set()
        return acquire(blocking=blocking)

    async def closed(self: Request) -> bool:
        return disconnected.is_set()

    calls = []
    real = msdata._formed
    monkeypatch.setattr(msdata, "_formed", lambda *a: calls.append(1) or real(*a))
    monkeypatch.setattr(Request, "is_disconnected", closed)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        with cache._readers:
            monkeypatch.setattr(cache._readers, "acquire", wait)
            future = pool.submit(client.get, "/waterfall.bin?field=0&spw=0&scan=1&c=XX&p=0&q=1")
            assert queued.wait(timeout=10)
            disconnected.set()
        assert future.result(timeout=10).status_code == 499
    assert not calls


@needs_web
def test_live_readers_share_access_but_exclude_writes(tiny_ms: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from surfvis.web import msdata

    ms = tiny_ms["path"]
    cache = msdata.PlaneCache(1024**2)
    real = msdata._baseline_flags
    first, second, release, writer = Event(), Event(), Event(), Event()

    def slow(path: str, wf: msdata.Waterfall, *args: object) -> np.ndarray:
        (first if wf.scan == 1 else second).set()
        assert release.wait(timeout=10)
        return real(path, wf, *args)

    def read(scan: int) -> msdata.Waterfall:
        return msdata.cached_plane(ms, 0, 0, scan, "m000", "m001", "XX", "DATA", cache=cache)

    def write() -> None:
        with msdata.writing(ms):
            writer.set()

    read(1)
    read(2)
    monkeypatch.setattr(msdata, "_baseline_flags", slow)
    with ThreadPoolExecutor(max_workers=3) as pool:
        try:
            one = pool.submit(read, 1)
            assert first.wait(5)
            two = pool.submit(read, 2)
            assert second.wait(2)
            edit = pool.submit(write)
            assert not writer.wait(0.15)
        finally:
            release.set()
        one.result(timeout=5)
        two.result(timeout=5)
        edit.result(timeout=5)
        assert writer.is_set()


@needs_web
@pytest.mark.parametrize("stage", ["before_admission", "during_read"])
def test_preload_yields_to_live_flag_read(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch, stage: str) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import msdata
    from surfvis.web.app import create_app

    started, reading, release, background = Event(), Event(), Event(), Event()
    form, flags = msdata._formed, msdata._baseline_flags

    original = msdata.cached_plane

    def intercept(*args: object, **kwargs: object) -> msdata.Waterfall:
        if stage == "before_admission" and kwargs.get("preload") and args[3] == 1:
            started.set()
            assert reading.wait(timeout=10)
        return original(*args, **kwargs)

    def observe(*args: object) -> list[msdata.Waterfall]:
        if args[3] == 1 and stage == "during_read":
            started.set()
            assert reading.wait(timeout=10)
        elif started.is_set() and reading.is_set():
            background.set()
        return form(*args)

    def hold(*args: object) -> np.ndarray:
        reading.set()
        assert release.wait(timeout=10)
        return flags(*args)

    monkeypatch.setattr(msdata, "cached_plane", intercept)
    monkeypatch.setattr(msdata, "_formed", observe)
    monkeypatch.setattr(msdata, "_baseline_flags", hold)
    app = create_app(chi2_zarr["zarr"], preload=True, warm=False, scan_concurrency=2, batch_baselines=1)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        try:
            assert started.wait(10)
            request = pool.submit(client.get, "/waterfall.bin?field=0&spw=0&scan=2&c=XX&p=0&q=1")
            assert reading.wait(10)
            assert not background.wait(0.5)
        finally:
            release.set()
        assert request.result(timeout=5).status_code == 200
        app.state.preloader.join(timeout=10)
        assert background.is_set() and not app.state.preloader.is_alive()


@needs_web
def test_compressed_waterfall_and_projected_flags(chi2_zarr: dict, profile_dir: Path) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import profiling
    from surfvis.web.app import create_app

    try:
        with TestClient(create_app(chi2_zarr["zarr"], warm=False, profile=profile_dir, cprofile=False)) as client:
            url = "/waterfall.bin?field=0&spw=0&scan=1&c=XX&p=0&q=1"
            raw = client.get(url, headers={"Accept-Encoding": "gzip;q=0"})
            packed = client.get(url, headers={"Accept-Encoding": "gzip"})
            assert raw.status_code == packed.status_code == 200
            assert "content-encoding" not in raw.headers and packed.headers["content-encoding"] == "gzip"
            assert raw.content == packed.content and int(packed.headers["content-length"]) < len(raw.content)
    finally:
        profiling.enable(None)
    record = json.loads((profile_dir / "spans.jsonl").read_text().splitlines()[-1])
    assert record["counters"]["flag_bytes"] == 12 * (32 + 1)
    assert record["counters"]["response_bytes"] < record["counters"]["block_bytes"]


@needs_web
def test_zoom_cancelled_while_waiting_for_flag_writer(tiny_ms: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager

    from surfvis.web import msdata

    ms = tiny_ms["path"]
    cache = msdata.PlaneCache(1024**2)
    bare = msdata.cached_plane(ms, 0, 0, 1, "m000", "m001", "XX", "DATA", cache=cache, flagversion=msdata.NO_FLAGS)
    waiting, cancelled = Event(), Event()
    reading = msdata._FLAG_READERS.reading

    @contextmanager
    def observe() -> Iterator[None]:
        waiting.set()
        with reading():
            yield

    def check() -> None:
        if cancelled.is_set():
            raise InterruptedError

    monkeypatch.setattr(msdata._FLAG_READERS, "reading", observe)
    monkeypatch.setattr(msdata, "_baseline_flags", lambda *a: pytest.fail("abandoned FLAG read"))
    with ThreadPoolExecutor(max_workers=1) as pool:
        with msdata.writing(ms):
            request = pool.submit(cache.overlay, ms, bare, "", check)
            assert waiting.wait(5)
            cancelled.set()
        with pytest.raises(InterruptedError):
            request.result(timeout=5)
    with msdata.writing(ms):
        assert cache._flag_slots.acquire(blocking=False)
        cache._flag_slots.release()


@needs_web
def test_png_uses_server_flag_slots(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web.app import create_app

    app = create_app(chi2_zarr["zarr"], warm=False, scan_concurrency=1)
    slots = app.state.plane_cache._flag_slots
    acquire = slots.acquire
    queued = Event()

    def track() -> bool:
        queued.set()
        return acquire()

    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as pool:
        with slots:
            monkeypatch.setattr(slots, "acquire", track)
            result = pool.submit(client.get, "/waterfall.png?field=0&spw=0&scan=1&c=XX&p=0&q=1")
            assert queued.wait(3)
            assert not result.done()
        assert result.result(timeout=10).status_code == 200


@needs_web
def test_first_colour_scale_wins(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import msdata, planes
    from surfvis.web.app import create_app

    msdata.invalidate(chi2_zarr["ms"]["path"])
    computing, release = Event(), Event()

    def limits(*args: object) -> tuple[float, float]:
        if not computing.is_set():
            computing.set()
            assert release.wait(10)
            return (0.0, 3.0)
        return (0.0, 2.0)

    url = "/waterfall.bin?field=0&spw=0&scan=1&c=XX&p=0&q=1"
    monkeypatch.setattr(planes, "colour_limits", limits)
    with TestClient(create_app(chi2_zarr["zarr"], warm=False)) as client, ThreadPoolExecutor(max_workers=1) as pool:
        try:
            slower = pool.submit(client.get, url)
            assert computing.wait(5)
            assert planes.decode(client.get(url).content)[0]["vmax"] == 2.0
        finally:
            release.set()
        assert planes.decode(slower.result(timeout=5).content)[0]["vmax"] == 2.0
    msdata.invalidate(chi2_zarr["ms"]["path"])


@needs_web
def test_live_scale_read_errors_are_404(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import msdata
    from surfvis.web.app import create_app

    msdata.invalidate(chi2_zarr["ms"]["path"])

    def missing(*args: object) -> None:
        raise FileNotFoundError("missing flags")

    monkeypatch.setattr(msdata, "_baseline_flags", missing)
    with TestClient(create_app(chi2_zarr["zarr"], warm=False)) as client:
        for suffix in ("", "&flagversion=%3Cnone%3E"):
            result = client.get("/waterfall.bin?field=0&spw=0&scan=1&c=XX&p=0&q=1" + suffix)
            assert result.status_code == 404 and "missing flags" in result.json()["detail"]
