"""All-scan waterfall reads, independent of the heatmap and write path."""

import json
import re
from pathlib import Path

import pytest

from tests.conftest import needs_web

np = pytest.importorskip("numpy")


@needs_web
def test_layout_uses_the_existing_structure_and_real_times(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from casacore.tables import table

    from surfvis.web import msdata
    from tests.fixtures.ms import make_ms

    ms = str(tmp_path / "nonsequential.ms")
    make_ms(ms, nscan=3)
    with table(ms, readonly=False, ack=False) as t:
        ids = t.getcol("SCAN_NUMBER")
        t.putcol("SCAN_NUMBER", np.choose(ids - 1, [19, 3, 11]))
        t.putcol("TIME", t.getcol("TIME") + 600 * (ids - 1))

    msdata.invalidate(ms)
    ds = msdata._open(ms, 0, 0, 3)
    structure = msdata._structure(ds)
    assert msdata._structure(ds) is structure
    monkeypatch.setattr(msdata, "_open_partition", lambda *a: ds if a[3] == 3 else pytest.fail("opened another scan"))
    monkeypatch.setattr(msdata, "_formed", lambda *a: pytest.fail("read visibilities for metadata"))
    layout = msdata.waterfall_layout(ms, 0, 0, 3, [3, 19, 20])
    assert [b["scan"] for b in layout["bands"]] == [19, 3]
    assert layout["missing"] == [20]
    first, second = layout["bands"]
    assert second["times"][0] - first["times"][-1] == 608
    np.testing.assert_array_equal(second["times"], ds.time.values)
    np.testing.assert_array_equal(layout["freqs"], ds.frequency.values)


@needs_web
def test_overview_uses_scan_local_gains_and_reduction(chi2_corrected: dict) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import planes
    from surfvis.web.app import create_app

    client = TestClient(create_app(chi2_corrected["zarr"], warm=False))
    query = "?field=0&spw=0&scan=1&c=I&p=5&q=1&product=V&quantity=imag"
    panel = client.get("/waterfall" + query + "&overview=true").text
    layout = json.loads(re.search(r'class="wf-layout">(.*?)</script>', panel).group(1))
    assert [len(b["times"]) for b in layout["bands"]] == [12, 12]
    assert 'name="wf_scan" class="keep"' in panel
    # The grid and the form cancel each other's superseded requests, even
    # when /scans has replaced the selector form in between.
    assert 'hx-sync="#waterfall:replace"' in panel
    assert 'hx-sync="#selectors:replace"' in client.get("/").text
    url = "/waterfall.bin" + query + "&t0=3&t1=11&max_t=3&max_c=9"
    head, values, flags = planes.decode(client.get(url + "&band=2").content)
    assert head["scan"] == 2 and head["t0"] == 3 and head["t1"] == 11
    expected, v, f = planes.decode(client.get(url.replace("scan=1", "scan=2")).content)
    assert head == expected
    np.testing.assert_array_equal(values, v)
    np.testing.assert_array_equal(flags, f)
    assert client.get(url + "&band=999").status_code == 404
    assert client.get(url + "&band=2&gtable=/unknown").status_code == 403


@needs_web
def test_missing_heatmap_scan_keeps_other_bands_and_menus(tmp_path: Path, chi2_zarr: dict) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import planes
    from surfvis.web.app import create_app
    from tests.fixtures.ms import make_ms

    ms = str(tmp_path / "subset.ms")
    make_ms(ms, nscan=1)
    client = TestClient(create_app(chi2_zarr["zarr"], ms=ms, warm=False))
    query = "?field=0&spw=0&scan=2&c=XX&p=0&q=1"
    panel = client.get("/waterfall" + query + "&overview=true").text
    layout = json.loads(re.search(r'class="wf-layout">(.*?)</script>', panel).group(1))
    assert [b["scan"] for b in layout["bands"]] == [1]
    assert layout["missing"] == [2]
    assert 'name="scan" value="2"' in panel
    assert 'option value="YY"' in panel and 'option value="DATA"' in panel
    head, _, _ = planes.decode(client.get("/waterfall.bin" + query + "&band=1").content)
    assert head["scan"] == 1


@needs_web
def test_overview_reuses_planes_without_taql(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from surfvis.web import msdata
    from tests.fixtures.ms import make_ms

    ms = str(tmp_path / "many.ms")
    make_ms(ms, nant=3, nscan=40, ntime=3, hot=None)
    monkeypatch.setattr(msdata, "scan_rows", lambda *a: pytest.fail("TaQL query for a waterfall"))
    assert msdata.warm(ms, 0, 0, 1).result(timeout=30)
    planes = []
    for scan in range(1, 41):
        planes.append(msdata.cached_plane(ms, 0, 0, scan, "m000", "m001", "XX", "DATA").plane)
    monkeypatch.setattr(msdata, "_formed", lambda *a: pytest.fail("re-read a cached scan"))
    monkeypatch.setattr(msdata, "_open", lambda *a: pytest.fail("reopened a partition for a cached plane"))
    for scan, plane in enumerate(planes, 1):
        assert msdata.cached_plane(ms, 0, 0, scan, "m001", "m000", "XX", "DATA").plane is plane


@needs_web
def test_byte_budget_evicts_the_least_recent_plane(tiny_ms: dict) -> None:
    from surfvis.web import msdata

    def read(q: int) -> np.ndarray:
        return msdata.cached_plane(tiny_ms["path"], 0, 0, 1, "m000", f"m00{q}", "XX", "DATA", cache=cache).plane

    size = 9 * 12 * 32 + 8 * (12 + 32 + 12)  # complex plane, flags, time, frequency, row map
    cache = msdata.PlaneCache(2 * size)
    first, second = read(1), read(2)
    assert read(1) is first
    read(3)
    assert read(1) is first
    assert read(2) is not second
    cache = msdata.PlaneCache(size - 1)
    assert read(1) is not read(1)


@needs_web
def test_row_map_handles_gaps_reversals_and_flag_row(tmp_path: Path) -> None:
    from casacore.tables import table

    from surfvis.web import msdata
    from tests.fixtures.ms import make_ms

    ms = str(tmp_path / "mixed.ms")
    make_ms(ms, ntime=5, nscan=1, nant=3, hot=None)
    with table(ms, readonly=False, ack=False) as t:
        a, b = t.getcol("ANTENNA1"), t.getcol("ANTENNA2")
        first, reverse, gap, whole, last = np.flatnonzero((a == 0) & (b == 1))
        a[reverse], b[reverse] = 1, 0
        t.putcol("ANTENNA1", a)
        t.putcol("ANTENNA2", b)
        flags = t.getcol("FLAG")
        flags[first, 0, 1] = flags[reverse, 1, 2] = flags[last, 2, 2] = True
        t.putcol("FLAG", flags)
        t.putcell("FLAG_ROW", int(whole), True)
        t.removerows([int(gap)])

    wf = msdata.cached_plane(ms, 0, 0, 1, "m001", "m000", "XY", "DATA")
    expected = np.zeros((5, 32), bool)
    expected[0, 0] = expected[1, 1] = expected[2:4, :] = True
    np.testing.assert_array_equal(wf.flags, expected)
    bare = msdata.cached_plane(ms, 0, 0, 1, "m000", "m001", "XY", "DATA", flagversion=msdata.NO_FLAGS)
    assert bare.missing_slots == wf.missing_slots == (2,)
    assert bare.plane is wf.plane
    assert bare.flags[2].all() and bare.flags.sum() == 32
    cache = msdata.PlaneCache(0)
    for window in [(slice(1, 5), slice(1, 4)), (slice(2, 3), slice(5, 9)), (slice(4, 5), slice(2, 3))]:
        zoom = cache.overlay(ms, bare, "", None, window)
        np.testing.assert_array_equal(zoom.flags[window], expected[window])
    assert bare.flags.sum() == 32


@needs_web
def test_pooled_matrix_aligns_antennas_and_products(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    import xarray as xr

    from surfvis.web.store import Chi2Store, Selection

    def group(names: list[str], labels: list[str], total: float, count: float) -> xr.Dataset:
        dims = ("product", "antenna1", "antenna2")
        values = np.zeros((len(labels), len(names), len(names)))
        weights = np.zeros_like(values)
        k = labels.index("XX")
        p, q = names.index("a"), names.index("b")
        values[k, p, q] = values[k, q, p] = total
        weights[k, p, q] = weights[k, q, p] = count
        # Only one scan has c. A different baseline has no valid samples anywhere.
        if "c" in names:
            values[k, 0, 2] = values[k, 2, 0] = 20
            weights[k, 0, 2] = weights[k, 2, 0] = 2
        return xr.Dataset(
            {"chi2": (dims, values), "counts": (dims, weights)},
            coords={"product": labels},
            attrs={"antenna_names": names, "ms": "test.ms", "rcol": "DATA"},
        )

    groups = {
        1: group(["a", "b", "c"], ["XX", "YY"], 10, 1),
        2: group(["b", "d", "a"], ["XY", "XX"], 18, 9),
    }
    store = Chi2Store(chi2_zarr["zarr"])
    monkeypatch.setattr(store, "group", lambda f, s, n: groups[n])
    assert store.products(0, 0, "all") == ["XX"]
    m = store.matrix(Selection(0, 0, "all", "XX"))
    assert m.antenna_names == ["a", "b", "c", "d"]
    assert m.chi2_dof[0, 1] == m.chi2_dof[1, 0] == 2.8
    assert m.chi2_dof[0, 2] == 10 and np.isnan(m.chi2_dof[1, 3])
    assert m.nbaselines == 2
    with pytest.raises(KeyError):
        store.matrix(Selection(0, 0, "all", "YY"))


@needs_web
def test_summary_and_histogram_follow_upper_selector(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import planes, render
    from surfvis.web.app import create_app
    from surfvis.web.store import Chi2Store

    store = Chi2Store(chi2_zarr["zarr"])
    groups = [store.group(0, 0, n).sel(product="YY") for n in (1, 2)]
    total = sum(ds.chi2.values for ds in groups)
    count = sum(ds.counts.values for ds in groups)
    expected = np.divide(total, count, out=np.full_like(total, np.nan), where=count > 0)
    client = TestClient(create_app(chi2_zarr["zarr"], warm=False))
    query = "?field=0&spw=0&scan=all&c=YY"
    controls = client.get("/scans" + query).text
    assert '<option value="all" selected>All 2 scans' in controls
    assert '<option value="YY" selected>' in controls
    page = client.get("/heatmap" + query).text
    assert "/histogram.png?field=0&amp;spw=0&amp;scan=all&amp;c=YY" in page
    grid = json.loads(re.search(r'id="grid-data">(.*?)</script>', page).group(1))
    assert grid["where"]["scan"] == "all"
    np.testing.assert_allclose(np.asarray(grid["values"], float), expected, atol=0.00005)
    seen = []
    monkeypatch.setattr(render, "histogram_png", lambda values, norm: seen.append(values) or b"png")
    assert client.get("/histogram.png" + query).status_code == 200
    np.testing.assert_allclose(seen[0], expected)

    query += "&p=1&q=5"
    panel = client.get("/waterfall" + query).text
    assert 'value="all" selected>All 2 scans' in panel and "wf-overview" in panel
    single = client.get("/waterfall" + query + "&wf_scan=2").text
    assert 'name="scan" value="all"' in single and 'value="2" selected>Scan 2' in single
    assert "wf-overview" not in single
    url = "/waterfall.bin" + query
    assert client.get(url).status_code == 400
    head, values, flags = planes.decode(client.get(url + "&band=2").content)
    assert head["scan"] == 2
    _, v, f = planes.decode(client.get(url.replace("scan=all", "scan=2")).content)
    np.testing.assert_array_equal(values, v)
    np.testing.assert_array_equal(flags, f)
    assert client.get("/waterfall" + query + "&wf_scan=999").status_code == 404


@needs_web
def test_log_histogram_includes_extremes(monkeypatch: pytest.MonkeyPatch) -> None:
    from matplotlib.axes import Axes

    from surfvis.web import render

    values = np.array([12.5, 18.75, 1250.0])
    norm, _, _ = render.make_norm(values)
    original = Axes.hist

    def check_histogram(self: Axes, *args, **kwargs) -> tuple:
        counts, edges, patches = original(self, *args, **kwargs)
        assert counts.sum() == 3 and counts[0] == counts[-1] == 1
        return counts, edges, patches

    monkeypatch.setattr(Axes, "hist", check_histogram)
    assert render.histogram_png(values, norm).startswith(b"\x89PNG")


@needs_web
def test_server_cache_budget_controls_drill_down(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """An overview and a zoom share data within one server, while FLAG stays live."""
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import msdata
    from surfvis.web.app import create_app

    msdata.invalidate(chi2_zarr["ms"]["path"])
    reads, flags = [], []
    form, read_flags = msdata._formed, msdata._baseline_flags
    monkeypatch.setattr(msdata, "_formed", lambda *a: reads.append(1) or form(*a))
    monkeypatch.setattr(msdata, "_baseline_flags", lambda *a: flags.append(1) or read_flags(*a))
    cached = TestClient(create_app(chi2_zarr["zarr"], warm=False, cache_bytes=64 * 1024**3))
    uncached = TestClient(create_app(chi2_zarr["zarr"], warm=False, cache_bytes=0))
    url = "/waterfall.bin?field=0&spw=0&scan=all&c=XX&p=1&q=5&band=2"
    assert cached.get(url + "&max_t=2").status_code == 200
    assert cached.get(url + "&t0=2&t1=5").status_code == 200
    assert len(reads) == 1 and len(flags) == 2
    assert uncached.get(url).status_code == 200
    assert uncached.get(url).status_code == 200
    assert cached.get(url).status_code == 200
    assert len(reads) == 3 and len(flags) == 5
    msdata.invalidate(chi2_zarr["ms"]["path"])
    assert cached.get(url).status_code == 200
    assert len(reads) == 4


@needs_web
def test_serve_cache_gib(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    """Check both CLI launch paths without listening on a socket or reserving memory."""
    import os

    import uvicorn
    from typer.testing import CliRunner

    from surfvis.cli import app
    from surfvis.web import app as web_app
    from surfvis.web import server

    budgets = []
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setattr(server, "run", lambda app, **kw: budgets.append(app.state.plane_cache.budget))
    monkeypatch.setattr(
        uvicorn, "run", lambda *a, **kw: budgets.append(web_app.app_from_env().state.plane_cache.budget)
    )
    runner = CliRunner()
    args = ["serve", "--data", str(chi2_zarr["zarr"])]
    for options in ([], ["--cache-gib", "64"], ["--cache-gib", "1.25", "--reload"], ["--cache-gib", "0"]):
        result = runner.invoke(app, args + options)
        assert result.exit_code == 0, result.output
    assert budgets == [512 * 1024**2, 64 * 1024**3, 1280 * 1024**2, 0]
    for bad in ("-1", "nan", "inf"):
        assert runner.invoke(app, args + ["--cache-gib", bad]).exit_code == 2


@needs_web
def test_repeated_passes_keep_lazy_scan_metadata(chi2_zarr: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    import xarray as xr

    from surfvis.web import store

    # Reuse a real group's schema to model a store larger than the old LRU.
    keys = [(0, 0, n) for n in range(40)]
    monkeypatch.setattr(store, "_discover_scans", lambda path: keys)
    opens = []
    real = store._open_group

    def read(path: str, field: int, spw: int, scan: int) -> xr.Dataset:
        opens.append(scan)
        return real(path, field, spw, 1)

    monkeypatch.setattr(store, "_open_group", read)
    data = store.Chi2Store(chi2_zarr["zarr"])
    for _ in range(2):
        assert data.products(0, 0, "all") == ["XX", "YY"]
        data.matrix(store.Selection(0, 0, "all", "XX"))
        data.names(0, 0, "all")
    assert opens == list(range(40))
    single = store.Selection(0, 0, 1, "XX")
    matrix = data.matrix(single)
    assert data.matrix(single) is matrix
    data.invalidate()
    assert data.matrix(single) is not matrix
    assert len(opens) == 41 and opens[-1] == 1


@needs_web
def test_profile_cached_drilldown(chi2_zarr: dict, profile_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import msdata, profiling
    from surfvis.web.app import create_app

    monkeypatch.setattr(profiling, "SLOW", 0)
    out = profile_dir / "timings"
    ms = chi2_zarr["ms"]["path"]
    msdata.invalidate(ms)
    try:
        with TestClient(create_app(chi2_zarr["zarr"], profile=out, cprofile=False)) as client:
            assert msdata.warm(ms, 0, 0, 1).result(timeout=30)
            url = "/waterfall.bin?field=0&spw=0&scan=all&c=XX&p=1&q=5&band=1"
            for window in ("&max_t=2", "&t0=2&t1=5&c0=3&c1=9"):
                assert client.get(url + window).status_code == 200
    finally:
        profiling.enable(None)
    assert not list(out.glob("*.prof"))
    startup, warm, first, zoom = [json.loads(line) for line in (out / "spans.jsonl").read_text().splitlines()]
    assert startup["path"] == "startup" and warm["path"] == "warm"
    assert "open_partition" in [s["name"] for s in warm["spans"]]
    assert not first["cprofile"] and first["counters"]["plane_misses"] == 1
    assert first["counters"]["visibility_bytes"] > 0
    assert "visibility_bytes" not in zoom["counters"]
    assert zoom["counters"]["plane_hits"] == 1 and zoom["counters"]["flag_bytes"] == 3 * (6 + 1)
    assert zoom["counters"]["output_bins"] == 3 * 6
    assert {"arcae: FLAG", "arcae: FLAG_ROW"} <= {s["name"] for s in zoom["spans"]}
    summary = profiling.summarise(out)
    assert "GET /waterfall.bin (hit)" in summary and "GET /waterfall.bin (miss)" in summary
    assert "self s" in summary and "plane_hits=1" in summary


@needs_web
def test_serve_timings_without_cprofile(chi2_zarr: dict, profile_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    import uvicorn

    pytest.importorskip("httpx2")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from typer.testing import CliRunner

    from surfvis.cli import app
    from surfvis.web import app as web_app
    from surfvis.web import profiling, server

    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setattr(profiling, "SLOW", 0)

    def run(application: FastAPI, **kwargs: object) -> None:
        with TestClient(application) as client:
            assert client.get("/").status_code == 200

    monkeypatch.setattr(server, "run", run)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **kw: run(web_app.app_from_env()))
    try:
        for launch in ([], ["--reload"]):
            out = profile_dir / ("reload" if launch else "direct")
            args = ["serve", "--data", str(chi2_zarr["zarr"]), "--profile", str(out), "--no-cprofile", *launch]
            result = CliRunner().invoke(app, args)
            assert result.exit_code == 0, result.output
            assert "cProfile calls=0 errors=0" in profiling.summarise(out)
            assert not list(out.glob("*.prof"))
    finally:
        profiling.enable(None)


@needs_web
def test_live_flag_read_waits_for_an_edit_during_formation(tiny_ms: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from surfvis.web import msdata

    ms = tiny_ms["path"]
    formed, editing, reading = Event(), Event(), Event()
    form, read = msdata._formed, msdata._baseline_flags

    def pause(*args: object) -> msdata.Waterfall:
        plane = form(*args)
        formed.set()
        assert editing.wait(timeout=10)
        return plane

    def observe(*args: object) -> np.ndarray:
        reading.set()
        return read(*args)

    monkeypatch.setattr(msdata, "_formed", pause)
    monkeypatch.setattr(msdata, "_baseline_flags", observe)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(msdata.cached_plane, ms, 0, 0, 1, "m000", "m001", "XX", "DATA", cache=msdata.PlaneCache(0))
        assert formed.wait(timeout=30)
        with msdata.writing(ms):
            editing.set()
            assert not reading.wait(timeout=0.2)
        future.result(timeout=10)
        assert reading.is_set()
