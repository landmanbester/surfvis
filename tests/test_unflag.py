"""Unflagging from the waterfall: an edit whose action clears FLAG instead of setting it.

Works on a copy of the fixture MS, flagged by hand first: the fixture's FLAG
starts all clear, which would make every unflag a no-op.
"""

import pytest

from tests.conftest import needs_web
from tests.test_flagging import _baseline_rows, _flags, _ready, _rect, _wait_for_backup

np = pytest.importorskip("numpy")


@pytest.fixture
def writable_ms(chi2_zarr, tmp_path):
    """A private copy of the fixture MS, free to be flagged."""
    import shutil

    path = str(tmp_path / "flagme.ms")
    shutil.copytree(chi2_zarr["ms"]["path"], path)
    return path


def _set(ms: str, flag=None, flag_row=None) -> None:
    from casacore.tables import table

    with table(ms, readonly=False, ack=False) as t:
        if flag is not None:
            t.putcol("FLAG", flag)
        if flag_row is not None:
            t.putcol("FLAG_ROW", flag_row)


def _flagged_ms(ms: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Flag channels 0-19 of every row (as a band edge would be) and FLAG_ROW one row of baseline 0-2."""
    flag, flag_row = _flags(ms)
    flag[:, :20, :] = True
    rows = _baseline_rows(ms, 0, 2, scan=1)
    flag[rows[4]] = True
    flag_row[rows[4]] = True
    _set(ms, flag, flag_row)
    return flag, flag_row, rows


@needs_web
def test_unflag_clears_exactly_the_selected_cells_and_undo_restores_them(chi2_zarr, writable_ms):
    """Cells, FLAG_ROW, the count, the description and the audit log; undo puts back FLAG and FLAG_ROW exactly."""
    from surfvis.web import flagging, msdata
    from surfvis.web.flagging import Flagger

    names = chi2_zarr["ms"]["antenna_names"]
    before, before_row, rows = _flagged_ms(writable_ms)
    flagger = _ready(Flagger(writable_ms))

    dry = flagger.apply(
        0, 0, 1, names[0], names[2], np.array(_rect(3, 5, 15, 24)), corr_idx=[0, 3], dry_run=True, action="unflag"
    )
    # Channels 15-19 are flagged in every row; slot 4's row is flagged throughout.
    assert dry["cells"] == 3 * 10 * 2 and dry["changes"] == 2 * 5 * 2 + 10 * 2
    np.testing.assert_array_equal(_flags(writable_ms)[0], before)

    out = flagger.apply(0, 0, 1, names[0], names[2], np.array(_rect(3, 5, 15, 24)), corr_idx=[0, 3], action="unflag")
    assert out["action"] == "unflag" and out["changes"] == dry["changes"]
    assert out["description"].startswith("unflag ")
    after, after_row = _flags(writable_ms)
    expected = before.copy()
    expected[np.ix_(rows[3:6], np.arange(15, 25), [0, 3])] = False
    np.testing.assert_array_equal(after, expected)
    # FLAG_ROW would hide the cleared cells: it goes, on that row only.
    expected_row = before_row.copy()
    expected_row[rows[4]] = False
    np.testing.assert_array_equal(after_row, expected_row)

    wf = msdata.waterfall(writable_ms, 0, 0, 1, names[0], names[2], "XX", "RESIDUAL")
    assert not wf.flags[3:6, 15:25].any() and wf.flags[3:6, :15].all()

    entry = flagging.read_log(writable_ms)[-1]
    assert entry["event"] == "apply" and entry["action"] == "unflag" and entry["changes"] == out["changes"]

    undone = flagger.undo(out["id"])
    assert undone.action == "unflag"
    after, after_row = _flags(writable_ms)
    np.testing.assert_array_equal(after, before)
    np.testing.assert_array_equal(after_row, before_row)


@needs_web
def test_nothing_to_unflag_is_refused(chi2_zarr, writable_ms):
    from surfvis.web.flagging import Flagger

    names = chi2_zarr["ms"]["antenna_names"]
    flagger = _ready(Flagger(writable_ms))
    before = _flags(writable_ms)
    rect = np.array(_rect(1, 2, 30, 40))
    assert flagger.apply(0, 0, 1, names[0], names[2], rect, [0], dry_run=True, action="unflag")["changes"] == 0
    with pytest.raises(ValueError, match="Nothing to unflag"):
        flagger.apply(0, 0, 1, names[0], names[2], rect, [0], action="unflag")
    with pytest.raises(ValueError, match="Unknown action"):
        flagger.apply(0, 0, 1, names[0], names[2], rect, [0], action="erase")
    assert flagger.edits == []
    for a, b in zip(_flags(writable_ms), before, strict=True):
        np.testing.assert_array_equal(a, b)


@needs_web
def test_flag_and_unflag_interleave_on_one_undo_stack(chi2_zarr, writable_ms):
    """Flag a patch, unflag across it and across a band edge, undo both: FLAG is as it started."""
    from surfvis.web.flagging import Flagger

    names = chi2_zarr["ms"]["antenna_names"]
    before, before_row, rows = _flagged_ms(writable_ms)
    flagger = _ready(Flagger(writable_ms))
    flagger.apply(0, 0, 1, names[0], names[2], np.array(_rect(0, 3, 25, 30)), [0, 1, 2, 3])
    flagged, flagged_row = _flags(writable_ms)
    flagger.apply(0, 0, 1, names[0], names[2], np.array(_rect(2, 6, 10, 27)), [0, 1, 2, 3], action="unflag")
    mid, _ = _flags(writable_ms)
    assert not mid[np.ix_(rows[2:7], np.arange(10, 28))].any()
    assert mid[np.ix_(rows[:2], np.arange(25, 31))].all() and mid[np.ix_(rows[2:4], np.arange(28, 31))].all()

    flagger.undo()
    after, after_row = _flags(writable_ms)
    np.testing.assert_array_equal(after, flagged)
    np.testing.assert_array_equal(after_row, flagged_row)
    flagger.undo()
    after, after_row = _flags(writable_ms)
    np.testing.assert_array_equal(after, before)
    np.testing.assert_array_equal(after_row, before_row)


@needs_web
def test_undoing_an_unflag_keeps_changes_made_since(chi2_zarr, writable_ms):
    """Undo sets only the cells the unflag cleared: other cells cleared or set since stay as they are."""
    from surfvis.web.flagging import Flagger

    names = chi2_zarr["ms"]["antenna_names"]
    before, _, rows = _flagged_ms(writable_ms)
    flagger = _ready(Flagger(writable_ms))
    flagger.apply(0, 0, 1, names[0], names[2], np.array(_rect(0, 2, 0, 9)), [0], action="unflag")

    flag, _ = _flags(writable_ms)
    flag[rows[1], 0:10, 1] = False  # someone else unflags a neighbouring correlation
    flag[rows[1], 40:45, :] = True  # and flags elsewhere in the same row
    _set(writable_ms, flag)

    flagger.undo()
    expected = before.copy()
    expected[rows[1], 0:10, 1] = False
    expected[rows[1], 40:45, :] = True
    np.testing.assert_array_equal(_flags(writable_ms)[0], expected)


@needs_web
@pytest.mark.parametrize("op", ["apply", "undo"])
def test_an_interrupted_unflag_is_recovered_to_before_it(chi2_zarr, writable_ms, op):
    """Recovery puts an unflag edit's cells back on: an apply rolled back, an undo completed. Old journals clear."""
    from surfvis.web import flagging
    from surfvis.web.flagging import Edit, _pack, _write_journal

    rows = _baseline_rows(writable_ms, 0, 2, scan=1)[:2]
    changed = np.zeros((2, 3, 4), bool)  # channels 4-6
    changed[:, 1, 0] = True  # channel 5, the first correlation
    flag_row = _flags(writable_ms)[1]
    flag_row[rows[0]] = True  # FLAG_ROW the unflag cleared on its first row
    edit = Edit(
        id=7,
        rows=rows.astype(np.int64),
        chan=(4, 7),
        ncorr=4,
        changed=[(0, 2, _pack(changed))],
        row_set=np.array([0], np.int64),
        cells=2,
        changes=2,
        description="unflag by hand",
        action="unflag",
    )
    for _ in range(2):  # idempotent
        _write_journal(writable_ms, edit, [], op)
        assert "unflag by hand" in flagging.recover(writable_ms)
        after, after_row = _flags(writable_ms)
        assert after[rows, 5, 0].all() and not after[rows, 6, 0].any()
        np.testing.assert_array_equal(after_row, flag_row)
    assert flagging.read_log(writable_ms)[-1]["event"] == ("undo" if op == "undo" else "rollback")

    # A journal from before unflagging existed has no action: a flag edit, cleared.
    _write_journal(writable_ms, edit, [], op)
    path = flagging.journal_path(writable_ms)
    import json
    import os

    meta_path = os.path.join(path, "journal.json")
    with open(meta_path) as f:
        meta = json.load(f)
    del meta["action"]
    with open(meta_path, "w") as f:
        json.dump(meta, f)
    flagging.recover(writable_ms)
    assert not _flags(writable_ms)[0][rows, 5, 0].any()


@needs_web
def test_a_failed_unflag_is_put_back(chi2_zarr, writable_ms, monkeypatch):
    """A failed unflag write leaves the cells flagged and FLAG_ROW as found."""
    import arcae

    from surfvis.web import flagging
    from surfvis.web.flagging import Flagger

    names = chi2_zarr["ms"]["antenna_names"]
    before, before_row, _ = _flagged_ms(writable_ms)
    real = arcae.table

    class Failing:
        failed = False

        def __init__(self, t):
            self._t = t

        def __getattr__(self, name):
            return getattr(self._t, name)

        def putcol(self, column, *args, **kwargs):
            out = self._t.putcol(column, *args, **kwargs)
            if column == "FLAG_ROW" and not Failing.failed:  # after FLAG and FLAG_ROW are written
                Failing.failed = True
                raise OSError("disk full")
            return out

    flagger = _ready(Flagger(writable_ms))
    monkeypatch.setattr(
        arcae, "table", lambda *a, **k: Failing(real(*a, **k)) if k.get("readonly") is False else real(*a, **k)
    )
    with pytest.raises(OSError, match="disk full"):
        flagger.apply(0, 0, 1, names[0], names[2], np.array(_rect(3, 5, 0, 9)), [0, 1, 2, 3], action="unflag")
    monkeypatch.setattr(arcae, "table", real)
    after, after_row = _flags(writable_ms)
    np.testing.assert_array_equal(after, before)
    np.testing.assert_array_equal(after_row, before_row)
    assert flagger.edits == [] and flagger.broken is None and flagging.journal_path(writable_ms) is None


@needs_web
def test_unflag_route_and_any_flags_shown(chi2_zarr, writable_ms):
    """/flag takes an action; a selection drawn over "none" or a flag version applies to, and counts against, FLAG."""
    pytest.importorskip("httpx2")
    from fastapi.testclient import TestClient

    from surfvis.web import flagging
    from surfvis.web.app import create_app

    before, before_row, rows = _flagged_ms(writable_ms)
    client = TestClient(create_app(chi2_zarr["zarr"], ms=writable_ms, allow_flagging=True))
    _wait_for_backup(client)
    body = {"field": 0, "spw": 0, "scan": 1, "p": 0, "q": 2, "product": "XX", "vertices": _rect(1, 2, 16, 23)}

    assert client.post("/flag", json={**body, "action": "erase"}).status_code == 422
    for shown in ("", "<none>", "older"):
        dry = client.post("/flag", json={**body, "action": "unflag", "flagversion": shown, "dry_run": True})
        assert dry.status_code == 200 and dry.json()["changes"] == 2 * 4 * 4 and dry.json()["action"] == "unflag"
    out = client.post("/flag", json={**body, "action": "unflag", "flagversion": "<none>"}).json()
    assert out["action"] == "unflag" and out["changes"] == 2 * 4 * 4
    assert not _flags(writable_ms)[0][np.ix_(rows[1:3], np.arange(16, 20))].any()
    state = client.get("/flag/state").json()
    assert state["edits"][-1]["action"] == "unflag"

    # A flag drawn over a flag version applies to FLAG too.
    flagged = client.post("/flag", json={**body, "flagversion": "older", "vertices": _rect(1, 2, 30, 31)}).json()
    assert flagged["action"] == "flag" and _flags(writable_ms)[0][np.ix_(rows[1:3], [30, 31])].all()

    # Unflagging makes the heatmap's cell stale, as flagging does.
    computed = np.zeros((len(chi2_zarr["ms"]["antenna_names"]),) * 2)
    edits, stale = flagging.stale_cells(writable_ms, 0, 0, 1, computed, list(chi2_zarr["ms"]["antenna_names"]))
    assert edits == 2 and stale[0, 2] and stale[2, 0] and stale.sum() == 2

    for edit in (flagged, out):
        assert client.post("/flag/undo", json={"id": edit["id"]}).status_code == 200
    after, after_row = _flags(writable_ms)
    np.testing.assert_array_equal(after, before)
    np.testing.assert_array_equal(after_row, before_row)


@needs_web
def test_an_unflag_of_flag_row_alone_leaves_chi2_fresh(chi2_zarr, writable_ms):
    """chi2 counts FLAG, not FLAG_ROW: clearing only FLAG_ROW is an edit, but no heatmap cell goes stale."""
    from surfvis.web import flagging
    from surfvis.web.flagging import Flagger

    names = list(chi2_zarr["ms"]["antenna_names"])
    rows = _baseline_rows(writable_ms, 0, 2, scan=1)
    flag, flag_row = _flags(writable_ms)
    flag_row[rows[3]] = True  # FLAG_ROW set, FLAG clear, as some flaggers leave a row
    _set(writable_ms, flag_row=flag_row)
    flagger = _ready(Flagger(writable_ms))
    out = flagger.apply(0, 0, 1, names[0], names[2], np.array(_rect(3, 3, 0, 4)), [0, 1, 2, 3], action="unflag")
    assert out["changes"] == 5 * 4 and not _flags(writable_ms)[1][rows[3]]
    np.testing.assert_array_equal(_flags(writable_ms)[0], flag)
    computed = np.zeros((len(names),) * 2)
    assert flagging.stale_cells(writable_ms, 0, 0, 1, computed, names)[0] == 0
    # One that clears FLAG too does make the cell stale.
    flagger.apply(0, 0, 1, names[0], names[2], np.array(_rect(0, 0, 0, 0)), [0], action="flag")
    flagger.apply(0, 0, 1, names[0], names[2], np.array(_rect(0, 0, 0, 0)), [0], action="unflag")
    assert flagging.stale_cells(writable_ms, 0, 0, 1, computed, names)[0] == 2
