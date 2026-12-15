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
    assert 'name="overview" class="keep"' in panel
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
    make_ms(ms, nant=3, nscan=24, ntime=3, hot=None)
    monkeypatch.setattr(msdata, "scan_rows", lambda *a: pytest.fail("TaQL query for a waterfall"))
    assert msdata.warm(ms, 0, 0, 1).result(timeout=30)
    planes = []
    for scan in range(1, 25):
        planes.append(msdata.cached_plane(ms, 0, 0, scan, "m000", "m001", "XX", "DATA").plane)
    monkeypatch.setattr(msdata, "_formed", lambda *a: pytest.fail("re-read a cached scan"))
    for scan, plane in enumerate(planes, 1):
        assert msdata.cached_plane(ms, 0, 0, scan, "m001", "m000", "XX", "DATA").plane is plane


@needs_web
def test_byte_budget_evicts_the_least_recent_plane(tiny_ms: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    from surfvis.web import msdata

    def read(q: int) -> np.ndarray:
        return msdata.cached_plane(tiny_ms["path"], 0, 0, 1, "m000", f"m00{q}", "XX", "DATA").plane

    size = 9 * 12 * 32 + 8 * (12 + 32)
    monkeypatch.setattr(msdata, "_cached_plane", msdata._PlaneCache(2 * size))
    first, second = read(1), read(2)
    assert read(1) is first
    read(3)
    assert read(1) is first
    assert read(2) is not second
    monkeypatch.setattr(msdata, "_cached_plane", msdata._PlaneCache(size - 1))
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
