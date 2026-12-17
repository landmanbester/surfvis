"""Profile accounting without an MS or web dependencies."""

import json
from pathlib import Path

import pytest

from surfvis.web import profiling

pytestmark = pytest.mark.unit


def test_nested_timings_and_legacy_logs(profile_dir: Path) -> None:
    # The first read is nested under a miss, the second directly under data.
    spans = [
        {"name": "read", "seconds": 2, "depth": 2},
        {"name": "miss", "seconds": 3, "depth": 1},
        {"name": "read", "seconds": 4, "depth": 1},
        {"name": "data", "seconds": 9, "depth": 0},
        {"name": "draw", "seconds": 1, "depth": 0},
    ]
    record = {"method": "GET", "path": "/waterfall.bin", "status": 200, "total": 11, "spans": spans}
    (profile_dir / "spans.jsonl").write_text(json.dumps(record) + "\n")
    lines = profiling.summarise(profile_dir).splitlines()

    def times(name: str) -> list[float]:
        line = next(line for line in lines if line.startswith(name + " "))
        return [float(v) for v in line[len(name) :].split()]

    assert times("read") == [2, 6, 6, 4]
    assert times("miss") == [1, 1, 3, 3]
    assert times("data") == [1, 2, 9, 9]
    assert times("outside spans") == [1, 1, 1, 1]


def test_server_timing_bounds_repeated_scan_spans() -> None:
    request = profiling._Request(spans=[("read", 0.001, 1)] * 1000)
    header = profiling._server_timing(request, 1.2)
    assert header == b"0-read;dur=1000.0, total;dur=1200.0"
