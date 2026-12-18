"""Read baseline waterfalls out of a Measurement Set via xarray-ms.

xarray-ms presents an MSv2 table as an MSv4 view: variables are shaped
``(time, baseline_id, frequency, polarization)``, which is already the
waterfall shape, so no row-to-grid pivot is needed.

MSv4 renames the columns you are used to -- ``DATA`` is exposed as
``VISIBILITY``, ``CORRECTED_DATA`` as ``VISIBILITY_CORRECTED``, ``MODEL_DATA``
as ``VISIBILITY_MODEL`` and ``WEIGHT_SPECTRUM`` as ``WEIGHT``; see
:class:`DataGroup`. This module's public functions speak MSv2 names (menus,
titles) and translate at the xarray boundary. Columns that are *not* part of the MSv2 standard --
``RESIDUAL``, say -- are surfaced verbatim as secondary variables, which is
what makes the residual column surfchi2 works on plottable.

Baselines are presented upper-triangular: a row stored as ``ANTENNA1 >
ANTENNA2`` is converted on read to the baseline ``(ANTENNA2, ANTENNA1)``,
conjugated with its cross-hands swapped. Everything here therefore follows
xarray-ms's ``baseline_antenna1/2_name``, and only code that touches MS rows
directly (flag versions, flag writes) needs to know a row was reversed.

FLAG is never read through xarray-ms: it is read by row with arcae on every
request, and cached planes hold only the values and what the data itself
flags (gaps, gains). So a flag write made by this process (:func:`writing`)
costs one FLAG read to show, not a re-read of the data columns or a rebuild
of the partition.
"""

import os
import sys
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING, NamedTuple

import numpy as np
import xarray

from surfvis.utils import gains as gains_mod
from surfvis.utils import products
from surfvis.utils.msv4 import ignore_xarray_ms_warnings
from surfvis.web import profiling
from surfvis.web.profiling import span, timed

if TYPE_CHECKING:
    from xarray_ms.backend.msv2.structure import MSv2Structure, PartitionData

ignore_xarray_ms_warnings()

QUANTITIES = ("amp", "phase", "real", "imag")
# The flags menu's "none": show the data with no MS flags at all. Angle
# brackets keep it apart from any CASA flag version name.
NO_FLAGS = "<none>"

# Matches pfb-imaging's default. SCAN_NUMBER in the schema means one partition
# per (field, spw, scan) -- exactly how surfchi2 groups, so a partition's time
# axis is the scan and no filtering is needed.
PARTITION_SCHEMA = ("FIELD_ID", "DATA_DESC_ID", "SCAN_NUMBER")

# xarray-ms decodes TIME (MJD seconds) to unix seconds; gain tables and flag
# versions are keyed on the raw MJD values.
MJD_UNIX_OFFSET = 3506716800.0

# Last-seen on-disk signature per MS, so a rewrite invalidates the caches,
# and a counter bumped each time it does, which keys the partition and plane
# caches. A FLAG write made through :func:`writing` updates the signature
# without bumping the counter.
_FINGERPRINTS: dict[str, tuple] = {}
_GENERATIONS: dict[str, int] = {}
# Held across a write by this process and across the signature check in
# ``_open``, so a request never mistakes a half-done write of ours for
# someone else's.
_WRITE_LOCK = threading.Lock()


class _FlagReaders:
    """Admit concurrent overlays while keeping FLAG and FLAG_ROW atomic with writes.

    A writer holds _WRITE_LOCK while draining existing readers, so no new
    reader can jump the queue. Leaving a read never needs that lock.
    """

    def __init__(self) -> None:
        self._done = threading.Condition()
        self._active = 0

    @contextmanager
    def reading(self) -> Iterator[None]:
        with span("flag writer wait"), _WRITE_LOCK, self._done:
            self._active += 1
        try:
            yield
        finally:
            with self._done:
                self._active -= 1
                if not self._active:
                    self._done.notify_all()

    def drain(self) -> None:
        with self._done:
            self._done.wait_for(lambda: not self._active)


_FLAG_READERS = _FlagReaders()


class _Coalescer:
    """One lock per cache key, so concurrent misses wait for the first read instead of repeating it.

    ``lru_cache`` does not coalesce: two threads missing on one key both do the
    work. Here that is a request and the background warm-up both opening a
    scan, which on a large MS is half a minute each.
    """

    def __init__(self) -> None:
        self._locks: dict[tuple, threading.Lock] = {}
        self._guard = threading.Lock()

    @contextmanager
    def hold(self, key: tuple, what: str):
        """Hold ``key``'s lock; a wait for it shows up in the profile as ``what: wait``."""
        with self._guard:
            if len(self._locks) > 1024:  # one per key ever asked for; drop the idle ones
                for stale in [k for k, v in self._locks.items() if not v.locked()]:
                    del self._locks[stale]
            lock = self._locks.setdefault(key, threading.Lock())
        if not lock.acquire(blocking=False):
            with span(f"{what}: wait"):
                lock.acquire()
        try:
            yield
        finally:
            lock.release()


_OPENING = _Coalescer()
_SCANNING = _Coalescer()


# The MSv2 columns xarray-ms presents under another name: the correlated data
# of its standard ``base``, ``corrected`` and ``model`` data groups, and the
# weight and flag they share.
_MSV4_NAMES = {
    "DATA": "VISIBILITY",
    "CORRECTED_DATA": "VISIBILITY_CORRECTED",
    "MODEL_DATA": "VISIBILITY_MODEL",
    "WEIGHT_SPECTRUM": "WEIGHT",
    "FLAG": "FLAG",
}
_MSV2_NAMES = {v: k for k, v in _MSV4_NAMES.items()}


def msv2_name(name: str) -> str:
    """The MSv2 column behind an MSv4 variable name; other names pass through."""
    return _MSV2_NAMES.get(name, name)


@dataclass(frozen=True)
class DataGroup:
    """The MSv4 variable names behind the MSv2 columns people ask for."""

    correlated_data: str
    weight: str
    flag: str

    def resolve(self, column: str) -> str:
        """Translate an MSv2 column name to the MSv4 variable that holds it.

        ``CORRECTED_DATA`` is ``VISIBILITY_CORRECTED``, not the group's
        ``VISIBILITY``: mapping it there would silently plot ``DATA``.
        Non-standard columns (``RESIDUAL``) and MSv4 names pass through.
        """
        if column == "DATA":
            return self.correlated_data
        if column == "WEIGHT_SPECTRUM":
            return self.weight
        if column == "FLAG":
            return self.flag
        return _MSV4_NAMES.get(column, column)


@dataclass(frozen=True)
class Waterfall:
    """A baseline's time/frequency plane, plus where the clicked chunk sits."""

    values: np.ndarray
    flags: np.ndarray
    antenna1: str
    antenna2: str
    scan: int
    column: str
    quantity: str
    product: str
    # Chunk rectangle in (time slot, channel) coordinates; None if not given.
    rect: tuple[int, int, int, int] | None
    # One MS row per slot in this baseline, or -1 for a gap.
    rows: np.ndarray
    # Metres, from ANTENNA::POSITION; None if it could not be read.
    length: float | None = None
    # Unix seconds of each time slot; None if not known.
    times: np.ndarray | None = None
    # The complex plane the values were taken from, and the channel
    # frequencies in Hz; None where not known.
    plane: np.ndarray | None = None
    freqs: np.ndarray | None = None
    # Colour limits per quantity, filled in by the canvas route on a cached plane.
    limits: dict = field(default_factory=dict, compare=False, repr=False)
    # MS correlations (indices into POLARIZATION) whose FLAG flags this product.
    flag_corrs: tuple[int, ...] = field(default=(), compare=False, repr=False)
    flipped: np.ndarray | None = None
    labels: tuple[str, ...] = ()
    # Missing MS rows are distinct from fully flagged rows, even with no overlay.
    missing_slots: tuple[int, ...] = ()
    # Distinguish new data or gains from a flag-only change in the browser.
    data_stamp: str = ""


# xarray-ms's standard data groups. They are constants (``corrected`` and
# ``model`` exist when their MSv2 column does), so nothing is opened to learn
# them.
_MSV2_GROUPS = {
    "base": DataGroup(correlated_data="VISIBILITY", weight="WEIGHT", flag="FLAG"),
    "corrected": DataGroup(correlated_data="VISIBILITY_CORRECTED", weight="WEIGHT", flag="FLAG"),
    "model": DataGroup(correlated_data="VISIBILITY_MODEL", weight="WEIGHT", flag="FLAG"),
}


def data_group(ms: str, group: str = "base") -> DataGroup:
    """Resolve the MSv4 data group for an MS.

    Not read from ``open_datatree``'s ``data_groups``: that opens every
    partition, which on a large MS took over ten minutes, for values the
    backend hard-codes. ``ms`` is kept so callers need not change if that
    stops being true.

    Raises:
        KeyError: for a group that is not one of xarray-ms's standard ones.
    """
    if group not in _MSV2_GROUPS:
        raise KeyError(f"No data group {group!r} in {ms}. Have: {sorted(_MSV2_GROUPS)}")
    return _MSV2_GROUPS[group]


# Lazy metadata only. Keep a typical observation's scans open across
# passes instead of evicting the next one needed on every request.
@lru_cache(maxsize=32)
@timed("open_partition")
def _open_partition(ms: str, field: int, spw: int, scan: int, generation: int) -> xarray.Dataset:
    """Open one (field, spw, scan) partition. Cached -- opening is not free.

    ``generation`` takes no part in the work; it is in the signature so that a
    Measurement Set rewritten on disk gets a different cache key.
    """
    return xarray.open_dataset(
        ms,
        engine="xarray-ms:msv2",
        partition_schema=list(PARTITION_SCHEMA),
        partition_key=(("FIELD_ID", field), ("DATA_DESC_ID", spw), ("SCAN_NUMBER", scan)),
        baseline_orientation=dict(_orientations(ms, _layout_stamp(ms))),
        # The heatmap's diagonal plots them; on an MS without any, xarray-ms
        # pads them as missing (NaN, flagged), which costs one baseline per antenna.
        auto_corrs=True,
    )


@lru_cache(maxsize=8)
def _orientations(ms: str, stamp: tuple) -> tuple[tuple[str, str], ...]:
    """Declare every non-standard ``(channel, correlation)`` column Hermitian.

    xarray-ms cannot tell how a column it does not know transforms when its
    baseline is reversed, so without this it drops ``RESIDUAL`` and the like
    from any partition holding a row stored as ``ANTENNA1 > ANTENNA2``. A
    two-dimensional column here is a visibility, weight or flag per channel
    and correlation, all of which are Hermitian (complex values conjugated,
    cross-hands swapped). ``stamp`` only keys the cache.
    """
    import arcae
    from arcae.lib.arrow_tables import ms_descriptor

    standard = set(ms_descriptor("MAIN", complete=True))
    table = arcae.table(ms)
    try:
        desc = table.tabledesc()
    finally:
        table.close()
    return tuple(
        sorted(
            (name, "hermitian")
            for name, col in desc.items()
            if name not in standard and isinstance(col, dict) and col.get("ndim") == 2
        )
    )


@timed("fingerprint")
def _fingerprint(ms: str) -> tuple:
    """A cheap signature of the MS's column storage on disk.

    The ``table.f*`` files are the storage managers' data; writing FLAG bumps
    the mtime and possibly the size of the ones holding it. ``table.lock`` is
    deliberately not included -- it is touched by reads as well, so it would
    invalidate the caches on every request.
    """
    entries = []
    try:
        with os.scandir(ms) as listing:
            for entry in listing:
                if entry.name.startswith("table.f") and entry.is_file():
                    stat = entry.stat()
                    entries.append((entry.name, stat.st_mtime_ns, stat.st_size))
    except OSError:
        # Unreadable or gone; let the open itself produce the real error.
        return ()
    return tuple(sorted(entries))


@timed("release_cached_tables")
def _release_cached_tables() -> None:
    """Drop the tables xarray-ms holds open, so the next read goes to disk.

    xarray-ms keeps its tables in a process-global multiton cache whose entries
    expire only after a period of *inactivity*, and a real MS stores FLAG in a
    TiledShapeStMan whose tile cache belongs to the open table object. Clearing
    our own caches is therefore not enough: reopening the dataset hands back
    the same underlying table, still serving the flags it read first.

    There is no public API for this, so the private cache is cleared under the
    lock the multiton itself uses. If the internals move, freshness is lost but
    nothing breaks, which is why this is defensive rather than strict.
    """
    try:
        from rarg_python_patterns.multiton import Multiton
    except ImportError:  # pragma: no cover - xarray-ms always brings it
        return
    cache = getattr(Multiton, "_INSTANCE_CACHE", None)
    lock = getattr(Multiton, "_INSTANCE_LOCK", None)
    if cache is None or lock is None:  # pragma: no cover - upstream moved
        return
    with lock:
        cache.clear()
        heap = getattr(Multiton, "_EXPIRY_HEAP", None)
        if heap is not None:
            heap.clear()


def _open(ms: str, field: int, spw: int, scan: int) -> xarray.Dataset:
    """Open one partition, re-reading it if the MS changed on disk.

    A browser is long-running and the Measurement Set under it is not static --
    a flagging run rewrites FLAG while the page is open. Without this check the
    waterfalls keep showing the flags the process read first, which looks like
    a plotting bug and is impossible to tell apart from one.
    """
    generation = _generation(ms)
    with _OPENING.hold((ms, field, spw, scan), "open_partition"):
        return _open_partition(ms, field, spw, scan, generation)


def _generation(ms: str) -> int:
    """Check for external rewrites even on a plane cache hit."""
    with span("MS generation"), _WRITE_LOCK:
        fingerprint = _fingerprint(ms)
        if _FINGERPRINTS.get(ms) != fingerprint:
            # Also taken on the first request for an MS, when nothing is cached yet.
            _open_partition.cache_clear()
            _release_cached_tables()
            _FINGERPRINTS[ms] = fingerprint
            _GENERATIONS[ms] = _GENERATIONS.get(ms, 0) + 1
        return _GENERATIONS[ms]


@contextmanager
def writing(ms: str):
    """Hold around a write to FLAG made by this process, so it does not cost a re-open.

    Nothing cached holds FLAG, so the partitions and planes stay valid across
    the write; on exit the MS's new on-disk signature is recorded as seen,
    which keeps ``_open`` from taking the write for a rewrite by another
    program (25 s per scan to rebuild on a MeerKAT MS). If the MS had already
    changed underneath before the write began, that change is left for
    ``_open`` to notice.
    """
    with _WRITE_LOCK:
        _FLAG_READERS.drain()
        current = _FINGERPRINTS.get(ms) == _fingerprint(ms)
        try:
            yield
        finally:
            if current:
                _FINGERPRINTS[ms] = _fingerprint(ms)


@timed("available_columns")
def available_columns(ms: str, field: int, spw: int, scan: int, complex_only: bool = False) -> list[str]:
    """Data variables with a (time, baseline, freq, pol) shape, i.e. plottable, by their MSv2 names.

    ``complex_only`` restricts to visibility-like columns -- what makes sense
    as a model to subtract, which ``WEIGHT`` does not.
    """
    ds = _open(ms, field, spw, scan)
    flag = data_group(ms).flag
    wanted = ("time", "baseline_id", "frequency", "polarization")
    # The flag variable has the right shape but is the overlay, not a quantity.
    return sorted(
        msv2_name(name)
        for name, var in ds.data_vars.items()
        if var.dims == wanted and name != flag and (not complex_only or np.iscomplexobj(var))
    )


def baseline_index(ds: xarray.Dataset, name1: str, name2: str) -> int:
    """Map an antenna-name pair to a baseline_id, in either order."""
    a1 = ds.baseline_antenna1_name.values
    a2 = ds.baseline_antenna2_name.values
    hit = np.where((a1 == name1) & (a2 == name2))[0]
    if hit.size == 0:
        hit = np.where((a1 == name2) & (a2 == name1))[0]
    if hit.size == 0:
        raise KeyError(f"No baseline {name1}-{name2} in this partition")
    return int(hit[0])


@lru_cache(maxsize=8)
def field_names(ms: str) -> dict[int, str]:
    """``FIELD_ID`` to ``FIELD::NAME``, or an empty dict if the MS cannot be read."""
    try:
        import arcae

        fields = arcae.table(f"{ms}::FIELD")
        try:
            return {k: str(n) for k, n in enumerate(fields.getcol("NAME"))}
        finally:
            fields.close()
    except Exception:
        return {}


@lru_cache(maxsize=8)
@timed("antenna_positions")
def _antenna_positions(ms: str) -> dict[str, np.ndarray]:
    import arcae

    ant = arcae.table(f"{ms}::ANTENNA")
    try:
        names, positions = ant.getcol("NAME"), np.asarray(ant.getcol("POSITION"), dtype=float)
    finally:
        ant.close()
    return {str(n): positions[k] for k, n in enumerate(names)}


def antenna_positions(ms: str, names: list[str]) -> list[list[float]] | None:
    """ITRF positions for ``names`` in order, or None if the ANTENNA table cannot be read."""
    try:
        positions = _antenna_positions(ms)
        return [positions[n].tolist() for n in names]
    except Exception:
        return None


def baseline_length(ms: str, name1: str, name2: str) -> float:
    """Distance between two antennas in metres, from ``ANTENNA::POSITION`` (ITRF)."""
    positions = _antenna_positions(ms)
    return float(np.linalg.norm(positions[name1] - positions[name2]))


def labels(ms: str, field: int, spw: int, scan: int) -> list[str]:
    """Correlation labels of a partition, such as ``["XX", "XY", "YX", "YY"]``."""
    return [str(p) for p in _open(ms, field, spw, scan).polarization.values]


def available_products(ms: str, field: int, spw: int, scan: int) -> list[str]:
    """Correlations plus whichever Stokes parameters they can form."""
    return products.available(labels(ms, field, spw, scan))


def flag_versions(ms: str) -> list[str]:
    """Names of the CASA flag versions saved next to ``ms``, oldest first.

    CASA keeps them in ``<ms>.flagversions/``: a ``FLAG_VERSION_LIST`` of
    ``name : comment`` lines and one ``flags.<name>`` table per version,
    row-aligned with the main table.
    """
    root = f"{ms.rstrip('/')}.flagversions"
    try:
        with open(os.path.join(root, "FLAG_VERSION_LIST")) as listing:
            names = [line.split(" : ", 1)[0].strip() for line in listing if line.strip()]
    except OSError:
        return []
    return [n for n in names if os.path.isdir(os.path.join(root, f"flags.{n}"))]


def ms_times(ds: xarray.Dataset) -> np.ndarray:
    """The partition's time grid as raw MS TIME values (MJD seconds)."""
    times = np.asarray(ds.time.values, dtype=float)
    if ds.time.attrs.get("format") == "unix":
        times = times + MJD_UNIX_OFFSET
    return times


@timed("partition index")
def _structure(ds: xarray.Dataset) -> "MSv2Structure":
    """Reuse the pinned xarray-ms backend's index, with the exact arguments it opened with."""
    from xarray_ms.backend.msv2.entrypoint_utils import CommonStoreArgs

    return CommonStoreArgs(**ds.encoding["common_store_args"]).structure_factory.instance


def _partition(ds: xarray.Dataset) -> "PartitionData":
    return _structure(ds)[ds.encoding["partition_key"]]


@timed("waterfall layout")
def waterfall_layout(ms: str, field: int, spw: int, scan: int, scans: list[int]) -> dict:
    """Chronological scan bands for the selected DATA_DESC_ID, without opening every dataset."""
    # An MS override can lack the heatmap scan. Keep that matrix for
    # antenna names and defaults, and bootstrap the menus from a present scan.
    for candidate in dict.fromkeys([scan, *scans]):
        try:
            ds = _open(ms, field, spw, candidate)
            break
        except (KeyError, ValueError) as exc:
            if candidate == scan:
                original_error = exc
    else:
        raise original_error
    structure = _structure(ds)
    wanted = set(scans)
    bands = {}
    for key, part in structure.items():
        cols = dict(key)
        number = int(cols["SCAN_NUMBER"])
        if cols["FIELD_ID"] != field or cols["DATA_DESC_ID"] != spw or number not in wanted:
            continue
        if number in bands:
            raise ValueError(f"Multiple MS partitions match scan {number}")
        if part.time.size:
            bands[number] = {"scan": number, "times": (part.time - MJD_UNIX_OFFSET).tolist()}
    if not bands:
        raise ValueError("No scans in this field and spectral window")
    return {
        "menu_scan": candidate,
        "bands": sorted(bands.values(), key=lambda b: b["times"][0]),
        "missing": sorted(wanted - bands.keys()),
        "freqs": ds.frequency.values.tolist(),
    }


def _recorded_baselines(ds: xarray.Dataset, part: "PartitionData") -> dict[tuple[str, str], int]:
    """Map unordered antenna names to baseline IDs, omitting padded baselines."""
    present = np.flatnonzero(part.row_map.max(axis=0, initial=-1) >= 0)
    a, b = ds.baseline_antenna1_name.values, ds.baseline_antenna2_name.values
    return {tuple(sorted((str(a[i]), str(b[i])))): int(i) for i in present}


def first_present_pair(
    ms: str, field: int, spw: int, scan: int, ranked: list[tuple[str, str]]
) -> tuple[str, str] | None:
    """Highest pooled outlier present in this scan, using just the row map."""
    ds = _open(ms, field, spw, scan)
    recorded = _recorded_baselines(ds, _partition(ds))
    return next((pair for pair in ranked if pair in recorded), None)


def has_baseline(ms: str, field: int, spw: int, scan: int, name1: str, name2: str) -> bool:
    """An MS without autos still has padded auto slots in the xarray grid."""
    ds = _open(ms, field, spw, scan)
    return bool((_partition(ds).row_map[:, baseline_index(ds, name1, name2)] >= 0).any())


@dataclass(frozen=True)
class ScanRows:
    """Every main-table row of one (field, spw, scan): its antennas, row number and TIME."""

    antenna1: np.ndarray
    antenna2: np.ndarray
    rows: np.ndarray
    times: np.ndarray


def antenna_ids(ms: str) -> dict[str, int]:
    """Antenna name to row ID, in the MS ANTENNA table's order."""
    return _antenna_ids(ms, _layout_stamp(ms))


@lru_cache(maxsize=8)
def _antenna_ids(ms: str, stamp: tuple) -> dict[str, int]:
    import arcae

    ant = arcae.table(f"{ms}::ANTENNA")
    try:
        names = ant.getcol("NAME")
        ids = {str(n): k for k, n in enumerate(names)}
        if len(ids) != len(names):
            raise ValueError("Ambiguous antenna names in the MS ANTENNA table")
        return ids
    finally:
        ant.close()


@lru_cache(maxsize=8)
@timed("scan_rows: query")
def _query_scan_rows(ms: str, field: int, spw: int, scan: int, stamp: tuple) -> ScanRows:
    """One TaQL pass over the main table for a whole scan. ``stamp`` only keys the cache."""
    from arcae.lib.arrow_tables import Table

    sel = Table.from_taql(
        f"SELECT ROWID() AS ROW, TIME, ANTENNA1, ANTENNA2 FROM '{ms}' "
        f"WHERE FIELD_ID=={field} && DATA_DESC_ID=={spw} && SCAN_NUMBER=={scan}"
    )
    try:
        if not sel.nrow():
            empty = np.zeros(0, np.int32)
            return ScanRows(empty, empty, np.zeros(0, np.int64), np.zeros(0))
        return ScanRows(
            antenna1=np.asarray(sel.getcol("ANTENNA1"), dtype=np.int32),
            antenna2=np.asarray(sel.getcol("ANTENNA2"), dtype=np.int32),
            rows=np.array(sel.getcol("ROW"), dtype=np.int64),
            times=np.asarray(sel.getcol("TIME"), dtype=float),
        )
    finally:
        sel.close()


def _layout_stamp(ms: str) -> tuple:
    """Changes when rows are added or removed (``table.dat``), not when FLAG is written.

    Flag edits rewrite the ``table.f*`` storage files that :func:`_fingerprint`
    watches; they leave the row layout alone, so the scan's rows stay cached
    across them.
    """
    try:
        stat = os.stat(os.path.join(ms, "table.dat"))
    except OSError:
        return ()
    return (stat.st_mtime_ns, stat.st_size)


def scan_rows(ms: str, field: int, spw: int, scan: int) -> ScanRows:
    """Every row of a scan, read once and cached; see :class:`ScanRows`."""
    stamp = _layout_stamp(ms)
    with _SCANNING.hold((ms, field, spw, scan), "scan_rows"):
        return _query_scan_rows(ms, field, spw, scan, stamp)


@timed("baseline_rows")
def baseline_rows(
    ms: str, field: int, spw: int, scan: int, name1: str, name2: str
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Main-table rows of one baseline in one partition, stored either way round.

    Pass the baseline as xarray-ms presents it (:func:`view_order`). Rows
    stored as ``(name2, name1)`` are what xarray-ms converts on read, and are
    marked ``reversed``: their cross-hand correlations are swapped relative
    to the waterfall (:func:`reversed_correlations`).

    Selected from :func:`scan_rows`, so a query over the main table runs once
    per scan rather than per baseline (on a 10 M-row MS each query took 7 s).

    Returns:
        Row numbers (a writable copy: arcae rejects read-only buffers as row
        indices), their TIME values in MJD seconds, and whether each row is
        stored reversed.
    """
    ids = antenna_ids(ms)
    a, b = ids[name1], ids[name2]
    scan_ = scan_rows(ms, field, spw, scan)
    forward = (scan_.antenna1 == a) & (scan_.antenna2 == b)
    backward = (scan_.antenna1 == b) & (scan_.antenna2 == a) & (a != b)
    hit = forward | backward
    return scan_.rows[hit].copy(), scan_.times[hit], backward[hit]


@timed("scope_rows")
def scope_rows(
    ms: str, field: int, spw: int, scan: int, ds: xarray.Dataset, antennas: tuple[str, ...] | None
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Main-table rows of a scan's baselines that involve any of ``antennas`` (every row for None).

    An antenna's rows include its auto-correlation. Like :func:`baseline_rows`,
    each row is marked ``reversed`` when it is stored the other way round
    from how xarray-ms presents its baseline in ``ds``.

    Returns:
        Row numbers (writable), their TIME values in MJD seconds, whether
        each is stored reversed, and a code naming each row's baseline
        (equal codes, same baseline, whichever way round it is stored).

    Raises:
        KeyError: if an antenna is not in the MS.
    """
    ids = antenna_ids(ms)
    scan_ = scan_rows(ms, field, spw, scan)
    a1, a2 = scan_.antenna1, scan_.antenna2
    if antennas is None:
        hit = np.ones(a1.shape, bool)
    else:
        want = np.array([ids[name] for name in antennas])
        hit = np.isin(a1, want) | np.isin(a2, want)
    a1, a2 = a1[hit], a2[hit]
    n = max(ids.values(), default=0) + 1
    presented = np.array(
        [
            ids[str(x)] * n + ids[str(y)]
            for x, y in zip(ds.baseline_antenna1_name.values, ds.baseline_antenna2_name.values)
        ]
    )
    reversed_ = (a1 != a2) & ~np.isin(a1 * n + a2, presented)
    pair = np.minimum(a1, a2) * n + np.maximum(a1, a2)
    return scan_.rows[hit].copy(), scan_.times[hit], reversed_, pair


def view_order(ds: xarray.Dataset, name1: str, name2: str) -> tuple[str, str]:
    """A baseline's antennas in the order xarray-ms presents it, which is the order its data is in.

    The heatmap is symmetric, so a click can ask for ``(q, p)``. xarray-ms
    presents every baseline upper-triangular, converting rows stored the
    other way round, so gains, cross-hand labels and the title follow its
    labels rather than the order asked for or the order the MS stores.
    """
    k = baseline_index(ds, name1, name2)
    return str(ds.baseline_antenna1_name.values[k]), str(ds.baseline_antenna2_name.values[k])


# Each cross-hand's partner on the reversed baseline: V_qp = V_pq^H.
_PARTNER = {"XY": "YX", "YX": "XY", "RL": "LR", "LR": "RL"}


def reversed_correlations(labels: list[str]) -> np.ndarray:
    """Correlation permutation between a reversed row and the baseline as presented.

    Its own inverse, so it maps either way.

    Raises:
        ValueError: if a cross-hand is present without its partner.
    """
    try:
        return np.array([labels.index(_PARTNER.get(c, c)) for c in labels])
    except ValueError:
        raise ValueError(f"Correlations {labels} have a cross-hand without its partner") from None


def slot_index(grid: np.ndarray, times: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Each TIME's slot on the partition's time grid, and whether it landed on one."""
    if grid.size == 0:
        return np.zeros(times.shape, int), np.zeros(times.shape, bool)
    idx = np.clip(np.searchsorted(grid, times), 0, grid.size - 1)
    # searchsorted gives the insertion point; the nearer neighbour may be below.
    below = np.clip(idx - 1, 0, grid.size - 1)
    idx = np.where(np.abs(grid[below] - times) < np.abs(grid[idx] - times), below, idx)
    return idx, np.abs(grid[idx] - times) < gains_mod.TIME_TOLERANCE


def invalidate(ms: str) -> None:
    """Forget everything cached about ``ms``, so the next read goes to disk.

    Not needed after a FLAG write (see :func:`writing`); this is for a
    rewrite of the data columns that ``_open``'s on-disk signature could miss
    (a write and a read inside one mtime tick). The next open rebuilds the
    partition, which on a large MS is half a minute.
    """
    with _WRITE_LOCK:
        _FINGERPRINTS.pop(ms, None)
    _open_partition.cache_clear()
    _cached_plane.cache_clear()
    _LIMITS.clear()
    _release_cached_tables()
    # Not _query_scan_rows: a FLAG write leaves the row layout alone, and
    # _layout_stamp catches anything that does not.


# Warming a scan in the background while its heatmap is on screen. One worker:
# flicking through scans must not start a read per scan, so a queued warm-up
# that is no longer the latest request is skipped.
_WARMER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="surfvis-warm")
_WARM_GUARD = threading.Lock()
_WARM_WANTED: tuple | None = None


def warm(ms: str, field: int, spw: int, scan: int):
    """Open a scan and its xarray-ms index in the background, ready for its first waterfall.

    Returns:
        The :class:`concurrent.futures.Future` of the warm-up (tests wait on it).
    """
    global _WARM_WANTED
    key = (ms, field, spw, scan)
    with _WARM_GUARD:
        _WARM_WANTED = key
    return _WARMER.submit(_warm, key)


def _warm(key: tuple) -> bool:
    """Run one warm-up, unless a newer one has been asked for. Never raises: nobody is waiting."""
    with _WARM_GUARD:
        if key != _WARM_WANTED:
            return False
    ms, field, spw, scan = key
    try:
        with profiling.activity("warm", field=field, spw=spw, scan=scan):
            _open(*key)
        return True
    except Exception as exc:  # noqa: BLE001 - the request that needs it will raise properly
        print(f"surfvis: warming scan {scan} failed: {exc}", file=sys.stderr, flush=True)
        return False


@timed("read flags")
def _baseline_flags(
    ms: str,
    wf: Waterfall,
    version: str = "",
    window: tuple[slice, slice] = (slice(None), slice(None)),
) -> np.ndarray:
    """One baseline's flags, live or from a saved flag version, on the partition's time grid.

    Read by row with arcae on every call rather than through xarray-ms, so a
    cached partition never serves flags from before a write. The version
    tables are row-aligned with the main table, so the same row numbers serve
    both. FLAG_ROW flags the whole row. Rows stored reversed have their
    cross-hands swapped, as xarray-ms does for the data. Slots the grid has
    but the MS does not are flagged.

    Raises:
        KeyError: for an unknown flag version.
    """
    import arcae

    if version and version not in flag_versions(ms):
        raise KeyError(f"No flag version {version!r} for {ms}. Have: {flag_versions(ms)}")

    times, channels = window
    column = wf.rows[times]
    present = column >= 0
    rows = column[present]  # writable copy, as arcae requires
    flipped = None if wf.flipped is None else wf.flipped[times][present]
    corr_idx = list(wf.flag_corrs)
    if not rows.size:
        return np.ones((*wf.flags[window].shape, len(corr_idx)), dtype=bool)
    # A reversed row can require a partner outside the selected cross-hands.
    # In that case read all hands and permute before selecting as usual.
    reverse = flipped is not None and flipped.any()
    project = not reverse and len(corr_idx) < len(wf.labels)
    index = (rows, channels, corr_idx) if project else (rows, channels)

    path = f"{ms.rstrip('/')}.flagversions/flags.{version}" if version else ms
    with span("arcae: open flags"):
        table = arcae.table(path)
    try:
        # arcae returns boolean columns as uint8.
        with span("arcae: FLAG"):
            flags = np.asarray(table.getcol("FLAG", index=index), dtype=bool)
        with span("arcae: FLAG_ROW"):
            flag_row = np.asarray(table.getcol("FLAG_ROW", index=(rows,)), dtype=bool)
        profiling.count("flag_bytes", flags.nbytes + flag_row.nbytes)
    finally:
        with span("arcae: close flags"):
            table.close()
    if reverse:
        flags = flags.copy()
        flags[flipped] = flags[flipped][..., reversed_correlations(list(wf.labels))]
    if not project:
        flags = flags[..., corr_idx]
    flags = flags | flag_row[:, None, None]

    out = np.ones((column.size, flags.shape[1], len(corr_idx)), dtype=bool)
    out[present] = flags
    return out


@timed("check")
def check(
    ms: str,
    field: int,
    spw: int,
    scan: int,
    product: str,
    column: str,
    model: str = "",
    gtable: str = "",
    flagversion: str = "",
) -> list[str]:
    """Everything that can be wrong with a waterfall request, short of reading it.

    Returns:
        Human-readable problems; empty when the waterfall can be drawn.
    """
    problems = []
    try:
        ds = _open(ms, field, spw, scan)
        group = data_group(ms)
    except Exception as exc:  # noqa: BLE001 - surfaced to the user verbatim
        return [f"Cannot open {ms}: {exc}"]

    for role, name in (("column", column), ("model", model)):
        if name and group.resolve(name) in (group.flag, "FLAG_ROW"):
            problems.append(f"{role} {name!r} can only be used as a flag overlay")
        elif name and group.resolve(name) not in ds.data_vars:
            problems.append(f"{role} {name!r} is not in this Measurement Set")

    labels_ = [str(p) for p in ds.polarization.values]
    full = False
    if gtable:
        try:
            full = _gains(ms, gtable, field, spw, scan, ds)[0].full
        except Exception as exc:  # noqa: BLE001
            problems.append(f"gain table: {exc}")
    try:
        products.needed([product], labels_, full_jones=full)
    except ValueError as exc:
        problems.append(str(exc))
    if flagversion and flagversion != NO_FLAGS and flagversion not in flag_versions(ms):
        problems.append(f"no flag version {flagversion!r}")
    return problems


@timed("gains")
def _gains(
    ms: str, gtable: str, field: int, spw: int, scan: int, ds: xarray.Dataset
) -> tuple[products.Gains, list[str]]:
    """Gains for every antenna in the partition, on its time and channel grid, and those antennas' names."""
    names = sorted(set(map(str, ds.baseline_antenna1_name.values)) | set(map(str, ds.baseline_antenna2_name.values)))
    gains = gains_mod.load(gtable, field, spw, scan, ms_times(ds), ds.frequency.values, names)
    return gains, names


@timed("waterfall")
def waterfall(
    ms: str,
    field: int,
    spw: int,
    scan: int,
    name1: str,
    name2: str,
    product: str,
    column: str,
    quantity: str = "amp",
    rect: tuple[int, int, int, int] | None = None,
    model: str = "",
    gtable: str = "",
    flagversion: str = "",
    *,
    cache: "PlaneCache | None" = None,
) -> Waterfall:
    """Read one baseline's waterfall for a whole scan.

    The plotted quantity is ``inv(G_p) column inv(G_q)^H - model``, formed into
    ``product`` -- the same thing ``surfvis chi2 --mcol --gtable --stokes``
    computes, via the same code.

    Args:
        ms: Path to the Measurement Set.
        field: FIELD_ID.
        spw: DATA_DESC_ID.
        scan: SCAN_NUMBER.
        name1: Name of the first antenna.
        name2: Name of the second antenna.
        product: A correlation (``XX``) or Stokes parameter (``V``).
        column: Column to plot, by its MSv2 name (``DATA``); MSv4 names
            (``VISIBILITY``) are accepted too, and non-standard names such as
            ``RESIDUAL`` are used as given.
        quantity: One of ``amp``, ``phase``, ``real``, ``imag``.
        rect: Chunk bounds ``(t0, tf, chan0, chanf)`` to outline, in slots
            relative to the start of the scan.
        model: Optional model column, subtracted after correction.
        gtable: Optional QuartiCal gain term to correct by.
        flagversion: Optional CASA flag version to overlay instead of FLAG, or
            :data:`NO_FLAGS` for none.
        cache: Share this server’s flag read limit with the canvas.

    Returns:
        A :class:`Waterfall`.

    Raises:
        KeyError: if a column, baseline or flag version is not present.
        ValueError: if the quantity, product or gains are not usable.
    """
    if quantity not in QUANTITIES:
        raise ValueError(f"quantity must be one of {QUANTITIES}, got {quantity!r}")
    if cache is None:
        cache = _cached_plane
    bare = _formed(ms, field, spw, scan, name1, name2, product, column, model, gtable)[0]
    wf = cache.overlay(ms, bare, flagversion, None)
    return replace(wf, values=_quantity(wf.plane, quantity), quantity=quantity, rect=rect)


def _quantity(plane: np.ndarray, quantity: str) -> np.ndarray:
    if quantity == "phase":
        values = np.angle(plane)
    elif quantity == "real":
        values = np.real(plane)
    elif quantity == "imag":
        values = np.imag(plane)
    else:
        values = np.abs(plane)
    return np.asarray(values, dtype=float)


class _Recipe(NamedTuple):
    ms: str
    field: int
    spw: int
    scan: int
    product: str
    column: str
    model: str
    gtable: str
    stamp: tuple[int, int | None]


class PreloadSkippedError(Exception):
    """No room to retain even the first plane of a background batch."""


@dataclass(frozen=True)
class _Batch:
    """Independent allowances for retained planes and temporary column buffers."""

    candidates: tuple[tuple[str, str], ...]
    limit: int
    plane_budget: int
    input_budget: int
    preload: bool


def _formed(
    ms: str,
    field: int,
    spw: int,
    scan: int,
    name1: str,
    name2: str,
    product: str,
    column: str,
    model: str = "",
    gtable: str = "",
    batch: _Batch | None = None,
) -> list[Waterfall]:
    """The requested plane first, then any speculative planes, with only the flags the data itself implies.

    ``flags`` holds the grid's gaps and what the gains flag, not FLAG, so the
    result stays valid across flag writes. :func:`_with_flags` adds FLAG: a
    product is flagged wherever :func:`products.form` would flag it, which is
    where any correlation it reads is flagged, so OR-ing those in afterwards
    is exact. ``values`` is None.
    """
    group = data_group(ms)
    resolved = group.resolve(column)
    inputs = (resolved, group.resolve(model) if model else None)
    for name in inputs:
        if name in (group.flag, "FLAG_ROW"):
            raise ValueError(f"{name} can only be used as a flag overlay")
    ds = _open(ms, field, spw, scan)
    for name in inputs:
        if name is not None and name not in ds.data_vars:
            raise KeyError(
                f"Column {msv2_name(name)!r} not in this Measurement Set. Have: {sorted(map(msv2_name, ds.data_vars))}"
            )

    part = _partition(ds)
    k = baseline_index(ds, name1, name2)
    if (part.row_map[:, k] < 0).all():
        raise KeyError(f"No rows for {name1}-{name2} in scan {scan}")
    labels_ = [str(p) for p in ds.polarization.values]
    gains = tidx = None
    ntime, nchan = ds.sizes["time"], ds.sizes["frequency"]
    grid = ms_times(ds)
    times = grid - MJD_UNIX_OFFSET
    freqs = np.asarray(ds.frequency.values, dtype=float)
    # Keep the requested baseline even if it alone exceeds the budget.
    # Limit speculative work by both retained bytes and input array sizes.
    ids = [k]
    ant_a, ant_b = ds.baseline_antenna1_name.values, ds.baseline_antenna2_name.values
    if batch:
        size = (
            9 * ntime * nchan
            + times.nbytes
            + freqs.nbytes
            + ntime * (part.row_map.itemsize + int(part.flipped is not None))
        )
        if batch.preload and size > batch.plane_budget:
            profiling.count("prefetch_skipped")
            raise PreloadSkippedError

    if gtable:
        gains, names = _gains(ms, gtable, field, spw, scan, ds)
        tidx = gains.time_index(grid, grid)
    read = products.needed([product], labels_, full_jones=gains is not None and gains.full)
    corr_idx = [labels_.index(c) for c in read]

    if batch and batch.candidates:
        itemsize = ds.variables[resolved].dtype.itemsize
        if model:
            itemsize += ds.variables[group.resolve(model)].dtype.itemsize
        limit = min(
            batch.limit, batch.plane_budget // size, batch.input_budget // (ntime * nchan * len(read) * itemsize)
        )
        if limit > 1:
            by_name = _recorded_baselines(ds, part)
            for pair in batch.candidates:
                i = by_name.get(pair)
                if i is not None and i != k:
                    ids.append(i)
                    if len(ids) >= limit:
                        break

    # One outer selection per column lets arcae share tiles across baselines.
    # Leave orientation, including flipped cross-hands, to xarray-ms.
    def read_columns(indices: list[int]) -> tuple[np.ndarray, np.ndarray | None]:
        sel = {"baseline_id": indices, "polarization": corr_idx}
        with span(f"read {resolved}"):
            data = ds.variables[resolved].isel(sel).values
            profiling.count("visibility_bytes", data.nbytes)
            profiling.count("baselines_read", len(indices))
        models = None
        if model:
            with span(f"read {group.resolve(model)}"):
                models = ds.variables[group.resolve(model)].isel(sel).values
                profiling.count("model_bytes", models.nbytes)
        return data, models

    try:
        data, models = read_columns(ids)
    except (KeyError, IndexError, ValueError, RuntimeError, OSError):
        if len(ids) == 1:
            raise
        # A bad neighbour must never hide a valid baseline.
        profiling.count("batch_fallbacks")
        ids = [k]
        data, models = read_columns(ids)

    def form_one(j: int, k: int) -> Waterfall:
        # Keep temporary product/gain arrays to one baseline. No cached
        # plane can retain a slice into either of the batch buffers.
        name1, name2 = str(ant_a[k]), str(ant_b[k])
        rows = part.row_map[:, k].copy()
        missing = rows < 0
        vis = data[:, j]
        mvis = None if models is None else models[:, j]
        # xarray-ms lays a regular (time, baseline) grid over the MS and fills gaps
        # with NaN. Those slots hold no data, so treat them as flagged rather than
        # letting them punch holes in the colour scale.
        with span("mask gaps"):
            gaps = ~np.isfinite(vis)
            vis = np.where(gaps, 0, vis)
            if mvis is not None:
                mvis = np.where(np.isfinite(mvis), mvis, 0)

        ant1 = ant2 = None
        if gains is not None:
            ant1 = np.full(ntime, names.index(name1))
            ant2 = np.full(ntime, names.index(name2))
        with span("form product"):
            plane, _, pflags = products.form(
                [product],
                read,
                vis,
                None,  # unit weights; the waterfall plots values only
                gaps,
                ant1,
                ant2,
                tidx=tidx,
                gains=gains,
                model=mvis,
            )

        return Waterfall(
            values=None,
            flags=pflags[..., 0],
            antenna1=name1,
            antenna2=name2,
            scan=scan,
            column=_describe(msv2_name(resolved), msv2_name(group.resolve(model)) if model else "", gtable),
            quantity="amp",
            product=product,
            rect=None,
            length=baseline_length(ms, name1, name2),
            times=times,
            plane=plane[..., 0].astype(np.complex64, copy=False) if batch else plane[..., 0],
            freqs=freqs,
            flag_corrs=tuple(corr_idx),
            rows=rows,
            flipped=None if part.flipped is None else part.flipped[:, k].copy(),
            labels=tuple(labels_),
            missing_slots=tuple(np.flatnonzero(missing).tolist()),
        )

    return [form_one(j, i) for j, i in enumerate(ids)]


def product_correlations(ms: str, field: int, spw: int, scan: int, product: str, gtable: str = "") -> list[int]:
    """Positions in the partition's polarization axis of the correlations ``product`` is formed from.

    The same rule :func:`waterfall` uses, so a selection flags what the
    waterfall plotted: full-Jones gains mix all four correlations into each.

    Raises:
        ValueError: if the product cannot be formed, or the gains are not usable.
    """
    ds = _open(ms, field, spw, scan)
    labels_ = [str(p) for p in ds.polarization.values]
    full = bool(gtable) and _gains(ms, gtable, field, spw, scan, ds)[0].full
    return [labels_.index(c) for c in products.needed([product], labels_, full_jones=full)]


def _with_flags(
    ms: str,
    wf: Waterfall,
    flagversion: str,
    window: tuple[slice, slice] | None,
    check_active: Callable[[], None] | None,
) -> Waterfall:
    """``wf`` with FLAG (or a flag version) as it is on disk now added to its flags.

    The caller skips this step entirely for :data:`NO_FLAGS`.
    """
    # Live FLAG and FLAG_ROW must come from the same side of any edit.
    # Recheck cancellation after both the slot and the writer wait.
    with nullcontext() if flagversion else _FLAG_READERS.reading():
        if check_active:
            check_active()
        with nullcontext() if flagversion else span("live flags"):
            flags = _baseline_flags(ms, wf, flagversion, window or (slice(None), slice(None)))
    if window is None:
        return replace(wf, flags=wf.flags | flags.any(axis=-1))
    # Keep absolute indices for reduce_block and mask everything we did not read.
    mask = np.ones_like(wf.flags)
    mask[window] = wf.flags[window] | flags.any(axis=-1)
    return replace(wf, flags=mask)


def cached_plane(
    ms: str,
    field: int,
    spw: int,
    scan: int,
    name1: str,
    name2: str,
    product: str,
    column: str,
    model: str = "",
    gtable: str = "",
    flagversion: str = "",
    *,
    cache: "PlaneCache | None" = None,
    ranked_pairs: list[tuple[str, str]] | None = None,
    scan_count: int = 1,
    preload: bool = False,
    check_active: Callable[[], None] | None = None,
) -> Waterfall:
    """One baseline's formed complex plane, cached so zooming does not re-read the MS.

    The cache holds the plane without FLAG, keyed on the MS's generation (see
    ``_open``) and the gain term's mtime, so a rewritten MS or a re-solved gain
    table is read afresh. The flags (live or ``flagversion``) are read on
    every call, which costs one FLAG read: a flag edit or a switch of flag
    version does not re-read the data columns. ``quantity`` and the chunk
    rectangle are not part of the key. ``plane`` is complex64 and ``values``
    is None, so use ``plane``; ``rect`` is None. ``limits`` is shared by every
    call on the plane, whatever its flag version, and outlives the plane's
    cache entry (``_LIMITS``), so colours hold still across zooms, flag
    edits, switches of flag version and eviction (the canvas route sets them
    from FLAG).

    Keyed by the unordered antenna pair, so the two cells of the
    symmetric heatmap share one entry instead of each reading the MS.
    """
    if cache is None:
        cache = _cached_plane
    # Canonicalise only the lookup. _formed follows the MS orientation.
    name1, name2 = sorted((name1, name2))
    stamp = (_generation(ms), _gtable_stamp(gtable))
    recipe = _Recipe(ms, field, spw, scan, product, column, model, gtable, stamp)
    pair = (name1, name2)
    entry = cache.get(recipe, pair, ranked_pairs, scan_count, preload, check_active)
    limits = _LIMITS.setdefault((recipe, pair), {})
    entry = cache.overlay(ms, entry, flagversion, check_active)
    return replace(entry, limits=limits, data_stamp=f"{stamp[0]}/{stamp[1]}")


# Colour limits per plane (cached_plane's key plus the data's stamp), kept
# outside the plane LRU: an evicted plane read again must keep the scale it
# was first drawn with, not take one from FLAG as edited since. A few floats
# per plane ever drawn; cleared by invalidate(), whose data rewrite is a new
# picture anyway.
_LIMITS: dict[tuple, dict] = {}


class PlaneCache:
    """Byte-bounded planes. Speculation may never evict a viewed plane."""

    def __init__(self, budget: int, batch_baselines: int = 1, scan_concurrency: int = 2) -> None:
        if budget < 0:
            raise ValueError("Waterfall cache budget must be non-negative")
        if batch_baselines < 1 or scan_concurrency < 1:
            raise ValueError("Batch size and scan concurrency must be positive")
        self.budget = budget
        self.batch_baselines = batch_baselines
        self.scan_concurrency = scan_concurrency
        self._entries: OrderedDict[tuple, tuple[Waterfall, int]] = OrderedDict()
        self._pending: OrderedDict[tuple, tuple[Waterfall, int]] = OrderedDict()
        self._bytes = 0
        self._viewed_bytes = 0
        self._lock = threading.Lock()
        self._loading = _Coalescer()
        self._readers = threading.BoundedSemaphore(scan_concurrency)
        self._flag_slots = threading.BoundedSemaphore(scan_concurrency)

    def overlay(
        self,
        ms: str,
        entry: Waterfall,
        version: str,
        check_active: Callable[[], None] | None,
        window: tuple[slice, slice] | None = None,
    ) -> Waterfall:
        """Read fresh flags with an independent concurrency limit, outside the plane cache."""
        if version == NO_FLAGS:
            return entry
        with span("flag read slot"):
            self._flag_slots.acquire()
        try:
            return _with_flags(ms, entry, version, window, check_active)
        finally:
            self._flag_slots.release()

    def cache_clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._pending.clear()
            self._bytes = 0
            self._viewed_bytes = 0

    def _lookup(self, key: tuple, preload: bool) -> Waterfall | None:
        with self._lock:
            if key in self._pending and not preload:
                self._entries[key] = self._pending.pop(key)
                self._viewed_bytes += self._entries[key][1]
                profiling.count("prefetch_hits")
            if key in self._entries:
                if not preload:
                    self._entries.move_to_end(key)
                return self._entries[key][0]
            if key in self._pending:
                return self._pending[key][0]
            return None

    def _store(self, recipe: _Recipe, planes: list[Waterfall], preload: bool) -> None:
        # Another concurrent batch might have filled the cache while this
        # one was reading. Admit in rank order without evicting earlier
        # members of this batch, even if only a subset now fits.
        with self._lock:
            admitted = 0
            for i, wf in enumerate(planes):
                key = (recipe, tuple(sorted((wf.antenna1, wf.antenna2))))
                if key in self._entries or key in self._pending:
                    continue
                size = sum(
                    a.nbytes for a in (wf.plane, wf.flags, wf.times, wf.freqs, wf.rows, wf.flipped) if a is not None
                )
                speculative = preload or i > 0
                if speculative and self._viewed_bytes + admitted + size > self.budget:
                    profiling.count("prefetch_skipped", len(planes) - i)
                    break
                if size > self.budget:
                    profiling.count("plane_bypasses")
                    break
                while self._bytes + size > self.budget:
                    if self._pending:
                        _, (_, old_size) = self._pending.popitem(last=False)
                    else:
                        _, (_, old_size) = self._entries.popitem(last=False)
                        self._viewed_bytes -= old_size
                    self._bytes -= old_size
                    profiling.count("plane_evictions")
                if speculative:
                    self._pending[key] = wf, size
                    admitted += size
                    profiling.count("prefetched_planes")
                else:
                    self._entries[key] = wf, size
                    self._viewed_bytes += size
                self._bytes += size
                profiling.count("plane_insert_bytes", size)

    def _batch(
        self,
        recipe: _Recipe,
        pair: tuple[str, str],
        ranked_pairs: list[tuple[str, str]] | None,
        scan_count: int,
        preload: bool,
    ) -> _Batch:
        with self._lock:
            capacity = min(self.budget - self._viewed_bytes, self.budget // max(scan_count, 1))
            # Filter unavailable neighbours before applying the batch limit
            # in _formed, where the partition's row map is available.
            candidates = ()
            if capacity and ranked_pairs and self.batch_baselines > 1:
                candidates = tuple(
                    other
                    for other in ranked_pairs
                    if other != pair and (recipe, other) not in self._entries and (recipe, other) not in self._pending
                )
        return _Batch(candidates, self.batch_baselines, capacity, self.budget // self.scan_concurrency, preload)

    def get(
        self,
        recipe: _Recipe,
        pair: tuple[str, str],
        ranked_pairs: list[tuple[str, str]] | None,
        scan_count: int,
        preload: bool,
        check_active: Callable[[], None] | None,
    ) -> Waterfall:
        full_key = (recipe, pair)
        # Coalesce all misses sharing this scan and waterfall recipe. A
        # second request may be one of the first batch's other baselines.
        hit = self._lookup(full_key, preload)
        if hit is not None:
            profiling.count("plane_hits")
            return hit
        with self._loading.hold(recipe, "cached_plane"):
            if check_active:
                check_active()
            hit = self._lookup(full_key, preload)
            if hit is not None:
                profiling.count("plane_hits")
                return hit
            with span("scan read slot"):
                waited = not self._readers.acquire(blocking=False)
                if waited:
                    self._readers.acquire()
            try:
                batch = self._batch(recipe, pair, ranked_pairs, scan_count, preload)
                if check_active and (waited or preload):
                    check_active()
                profiling.count("plane_misses")
                with span("cached_plane: miss"):
                    planes = _formed(
                        recipe.ms,
                        recipe.field,
                        recipe.spw,
                        recipe.scan,
                        *pair,
                        recipe.product,
                        recipe.column,
                        recipe.model,
                        recipe.gtable,
                        batch,
                    )
                self._store(recipe, planes, preload)
                return planes[0]
            finally:
                self._readers.release()


DEFAULT_CACHE_BYTES = 512 * 1024**2
# Direct callers outside serve share a default cache. Each server owns its
# own budget. The MS generation in the key invalidates entries in all caches.
_cached_plane = PlaneCache(DEFAULT_CACHE_BYTES)


def _gtable_stamp(gtable: str) -> int | None:
    """mtime of a gain term's directory, or None."""
    if not gtable:
        return None
    try:
        return os.stat(gains_mod.term_path(gtable)).st_mtime_ns
    except OSError:
        return None


def _describe(column: str, model: str, gtable: str) -> str:
    """How the plotted quantity was formed, for the plot title."""
    text = f"corrected {column}" if gtable else column
    return f"{text} - {model}" if model else text
