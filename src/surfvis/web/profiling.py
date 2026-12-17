"""Where a request's time goes: named spans per request, and cProfile dumps of slow ones.

Off unless ``surfvis serve --profile DIR`` turns it on, and then:

- every response carries a ``Server-Timing`` header, which the browser's
  network panel draws as a breakdown of that request;
- one line per request goes to stderr and to ``DIR/spans.jsonl``, listing the
  spans in the order they finished. Stderr aggregates repeated spans;
- unless ``--no-cprofile`` is set, a request slower than :data:`SLOW` seconds also leaves a cProfile dump,
  ``DIR/<time>-<route>.prof``, for whatever the spans did not anticipate
  (read it with ``python -m pstats`` or snakeviz);
- a request still running after :data:`STUCK` seconds is reported every
  :data:`STUCK` seconds with the spans it is inside, since the per-request
  line only appears once it finishes;
- ``kill -USR1 <pid>`` prints every thread's Python stack (``faulthandler``).

Spans are recorded through a context variable, which Starlette copies into the
worker thread a sync route runs in, so ``span()`` deep inside ``msdata`` lands
on the request that caused it. With profiling off a span costs one context
variable lookup.
"""

import cProfile
import functools
import json
import os
import statistics
import sys
import threading
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

# Seconds; requests slower than this leave a cProfile dump.
SLOW = 1.0
# Seconds; running requests are reported this often once they have run this long.
STUCK = 10.0

_DIR: Path | None = None
_TRACE_CALLS = True
_LOG_LOCK = threading.Lock()
_REQUEST: ContextVar["_Request | None"] = ContextVar("surfvis_profile_request", default=None)
_DEPTH: ContextVar[int] = ContextVar("surfvis_profile_depth", default=0)
# cProfile cannot run two profilers at once on 3.12+ (sys.monitoring), and
# overlapping ones would muddle each other anyway: one request at a time.
_CPROFILE = threading.Lock()
_ACTIVE: dict[int, "_Request"] = {}
_ACTIVE_LOCK = threading.Lock()
_WATCHDOG: threading.Thread | None = None


@dataclass
class _Request:
    label: str = ""
    start: float = field(default_factory=time.perf_counter)
    spans: list[tuple[str, float, int]] = field(default_factory=list)
    counters: Counter[str] = field(default_factory=Counter)
    traced: bool = False
    status: int = 0
    # Spans entered and not yet left: (name, start).
    open: list[tuple[str, float]] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


def enable(directory: str | Path | None, *, trace_calls: bool = True) -> None:
    """Turn profiling on, writing to ``directory`` (created if missing); None turns it off.

    Process-wide, like the caches it measures: the last app built decides.
    """
    global _DIR, _WATCHDOG, _TRACE_CALLS
    _TRACE_CALLS = trace_calls
    _DIR = None if directory is None else Path(directory)
    if _DIR is None:
        return
    _DIR.mkdir(parents=True, exist_ok=True)
    try:
        import faulthandler
        import signal

        faulthandler.register(signal.SIGUSR1, all_threads=True)
    except (AttributeError, ValueError, ImportError):  # pragma: no cover - not on Windows / not main thread
        pass
    if _WATCHDOG is None:
        _WATCHDOG = threading.Thread(target=_watch, name="surfvis-profile-watchdog", daemon=True)
        _WATCHDOG.start()


def _watch() -> None:
    """Report requests that have run longer than STUCK, and where they are."""
    while True:
        time.sleep(STUCK)
        if _DIR is None:
            continue
        now = time.perf_counter()
        with _ACTIVE_LOCK:
            running = list(_ACTIVE.values())
        for request in running:
            if now - request.start < STUCK:
                continue
            with request.lock:
                inside = [f"{name} ({now - t:.0f} s)" for name, t in request.open]
            where = " > ".join(inside) or "outside any span"
            print(
                f"[profile] still running after {now - request.start:.0f} s: {request.label} in {where}",
                file=sys.stderr,
                flush=True,
            )


@contextmanager
def span(name: str) -> Iterator[None]:
    """Time the block as ``name`` on the current request, if profiling is on."""
    request = _REQUEST.get()
    if request is None:
        yield
        return
    depth = _DEPTH.get()
    token = _DEPTH.set(depth + 1)
    start = time.perf_counter()
    entry = (name, start)
    with request.lock:
        request.open.append(entry)
    try:
        yield
    finally:
        elapsed = time.perf_counter() - start
        _DEPTH.reset(token)
        with request.lock:
            request.open.remove(entry)
            request.spans.append((name, elapsed, depth))


def count(name: str, value: int = 1) -> None:
    """Record a count or byte total for this request, including repeated reads."""
    request = _REQUEST.get()
    if request is not None:
        with request.lock:
            request.counters[name] += value


@contextmanager
def activity(name: str, **params: int) -> Iterator[None]:
    """Record setup or background work separately from HTTP requests."""
    if _DIR is None:
        yield
        return
    scope = {"method": "TASK", "path": name, "query_string": urlencode(params).encode()}
    with _recording(scope) as request:
        yield
        request.status = 200


def timed(name: str):
    """Decorator form of :func:`span`."""

    def wrap(func):
        @functools.wraps(func)
        def inner(*args, **kwargs):
            with span(name):
                return func(*args, **kwargs)

        return inner

    return wrap


def cprofiled(func):
    """Run a sync route under cProfile when profiling is on; dump it if it was slow.

    Applied to the route function itself because a sync route runs in a worker
    thread, and cProfile only sees the thread that enabled it.
    """

    @functools.wraps(func)
    def inner(*args, **kwargs):
        if _DIR is None or not _TRACE_CALLS or not _CPROFILE.acquire(blocking=False):
            return func(*args, **kwargs)
        request = _REQUEST.get()
        if request is not None:
            request.traced = True
        profiler = cProfile.Profile()
        start = time.perf_counter()
        try:
            profiler.enable()
            try:
                return func(*args, **kwargs)
            finally:
                profiler.disable()
                if time.perf_counter() - start > SLOW:
                    stamp = datetime.now().strftime("%Y%m%dT%H%M%S%f")
                    profiler.dump_stats(_DIR / f"{stamp}-{func.__name__}.prof")
        finally:
            _CPROFILE.release()

    return inner


@contextmanager
def _recording(scope: dict) -> Iterator[_Request]:
    query = scope.get("query_string", b"").decode()
    request = _Request(label=f"{scope['method']} {scope['path']}" + (f"?{query}" if query else ""))
    token = _REQUEST.set(request)
    start = request.start
    with _ACTIVE_LOCK:
        _ACTIVE[id(request)] = request
    try:
        yield request
    finally:
        _REQUEST.reset(token)
        with _ACTIVE_LOCK:
            _ACTIVE.pop(id(request), None)
        _report(scope, request.status, time.perf_counter() - start, request)


class ProfileMiddleware:
    """ASGI middleware that collects a request's spans and reports them."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or _DIR is None or scope["path"].startswith("/static"):
            await self.app(scope, receive, send)
            return

        with _recording(scope) as request:

            async def send_with_timing(message: dict) -> None:
                if message["type"] == "http.response.start":
                    request.status = message["status"]
                    total = time.perf_counter() - request.start
                    headers = message.get("headers", [])
                    message["headers"] = [*headers, (b"server-timing", _server_timing(request, total))]
                elif message["type"] == "http.response.body":
                    count("response_bytes", len(message.get("body", b"")))
                await send(message)

            await self.app(scope, receive, send_with_timing)


def _server_timing(request: _Request, total: float) -> bytes:
    with request.lock:
        spans = list(request.spans)
    # One entry per operation, even on observations with thousands of scans.
    totals: Counter[str] = Counter()
    for name, seconds, _ in spans:
        totals[name] += seconds
    # Header names are tokens: no spaces or punctuation besides - and _.
    entries = [
        f"{k}-{''.join(c if c.isascii() and c.isalnum() else '_' for c in name)};dur={1e3 * s:.1f}"
        for k, (name, s) in enumerate(totals.items())
    ]
    entries.append(f"total;dur={1e3 * total:.1f}")
    return ", ".join(entries).encode("latin-1")


def _exclusive(spans: list[dict]) -> Iterator[tuple[str, float]]:
    """Subtract direct children in completion order. Siblings share a depth."""
    children: Counter[int] = Counter()
    for item in spans:
        depth, elapsed = item["depth"], item["seconds"]
        yield item["name"], max(0.0, elapsed - children.pop(depth + 1, 0.0))
        children[depth] += elapsed


def _report(scope: dict, status: int, total: float, request: _Request) -> None:
    with request.lock:
        spans = list(request.spans)
    lines = [f"[profile] {request.label} -> {status} in {total:.3f} s"]
    # A large batch can contain thousands of repeated product spans.
    # Keep the detailed timing in JSON without flooding an SSH terminal.
    elapsed: Counter[tuple[str, int]] = Counter()
    calls: Counter[tuple[str, int]] = Counter()
    for name, seconds, depth in spans:
        elapsed[name, depth] += seconds
        calls[name, depth] += 1
    for (name, depth), seconds in elapsed.items():
        n = calls[name, depth]
        repeat = f" ({n} calls)" if n > 1 else ""
        lines.append(f"[profile]   {'  ' * depth}{name}{repeat}: {seconds:.3f} s")
    if request.counters:
        lines.append("[profile]   " + " ".join(f"{k}={v}" for k, v in request.counters.items()))
    print("\n".join(lines), file=sys.stderr, flush=True)
    record = {
        "time": time.time(),
        "method": scope["method"],
        "path": scope["path"],
        "query": scope.get("query_string", b"").decode(),
        "status": status,
        "total": total,
        "cprofile": request.traced,
        "counters": dict(request.counters),
        "spans": [{"name": n, "seconds": s, "depth": d} for n, s, d in spans],
    }
    if _DIR is not None:
        with _LOG_LOCK, open(_DIR / "spans.jsonl", "a") as out:
            out.write(json.dumps(record) + "\n")


def summarise(directory: str | Path) -> str:
    """Group request latency and exclusive span time, including older logs."""
    routes: dict[str, list[float]] = {}
    totals: dict[str, list[float]] = {}
    own: Counter[str] = Counter()
    counts: Counter[str] = Counter()
    traced = errors = 0
    with open(Path(directory) / "spans.jsonl") as log:
        for line in log:
            record = json.loads(line)
            counters = record.get("counters", {})
            counts.update(counters)
            traced += int(record.get("cprofile", False))
            errors += int(not 200 <= record["status"] < 400)
            route = f"{record['method']} {record['path']}"
            if counters.get("plane_misses"):
                route += " (miss)"
            elif counters.get("plane_hits"):
                route += " (hit)"
            routes.setdefault(route, []).append(record["total"])
            spans = record["spans"]
            for s in spans:
                totals.setdefault(s["name"], []).append(s["seconds"])
            for name, seconds in _exclusive(spans):
                own[name] += seconds
            other = record["total"] - sum(s["seconds"] for s in spans if not s["depth"])
            totals.setdefault("outside spans", []).append(other)
            own["outside spans"] += other
    out = [f"{'route':<40} {'calls':>6} {'median s':>9} {'max s':>9} {'total s':>9}"]
    for name, v in sorted(routes.items()):
        out.append(f"{name:<40} {len(v):>6} {statistics.median(v):>9.4f} {max(v):>9.4f} {sum(v):>9.4f}")
    out.append(f"cProfile calls={traced} errors={errors}")
    out.append(" ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    out.append(f"{'span':<40} {'calls':>6} {'self s':>9} {'total s':>9} {'max s':>9}")
    for name, seconds in own.most_common():
        v = totals[name]
        out.append(f"{name:<40} {len(v):>6} {seconds:>9.4f} {sum(v):>9.4f} {max(v):>9.4f}")
    return "\n".join(out)


if __name__ == "__main__":  # python -m surfvis.web.profiling DIR
    print(summarise(sys.argv[1] if len(sys.argv) > 1 else os.getcwd()))
