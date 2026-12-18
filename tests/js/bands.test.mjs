import { test } from "node:test";
import assert from "node:assert/strict";
import { bandAt, layoutBands, overviewScale, readBands, sample, visibleBands } from "../../src/surfvis/web/static/wf/bands.mjs";
import { View } from "../../src/surfvis/web/static/wf/view.mjs";

const bands = layoutBands([
  { scan: 7, times: [10, 20, 30] },
  { scan: 2, times: [500, 510, 520, 530, 540] },
  { scan: 9, times: [600] },
]);

test("time goes up through actual scan order with no invented gap slots", () => {
  assert.deepEqual(bands.map((b) => [b.start, b.end]), [[0,3],[3,8],[8,9]]);
  assert.equal(bandAt(bands, 2).scan, 7);
  assert.equal(bandAt(bands, 3).scan, 2);
  assert.equal(bandAt(bands, 8).times[0], 600);
  assert.equal(bandAt(bands, 9), undefined);
});

test("only read visible scan-local windows, starting at the heatmap scan", () => {
  const req = { t0: 1, t1: 7, c0: 1, c1: 5, max_t: 3, max_c: 4 };
  const jobs = visibleBands(bands, req, 2);
  assert.deepEqual(jobs.map((j) => j.band.scan), [2,7]);
  assert.deepEqual(jobs.map((j) => j.params), [
    { ...req, t0: 0, t1: 4, max_t: 2 },
    { ...req, t0: 1, t1: 3, max_t: 1 },
  ]);
  const last = visibleBands(bands, { ...req, t0: 8, t1: 9 }, 2);
  assert.deepEqual(last.map((j) => j.band.scan), [9]);
});

test("a ragged bin stops at a scan boundary and reports its actual size", () => {
  const block = { header: { t0: 1, t1: 5, c0: 2, c1: 6, tstep: 3, cstep: 3, nc: 2 } };
  assert.deepEqual(sample(block, 4, 5), { index: 3, rows: 1, cols: 1 });
  assert.equal(sample(block, 5, 5), null);
  assert.equal(sample(block, 1, 6), null);
});

test("zoom one axis without changing the other", () => {
  const v = new View(5400, 1024);
  v.zoomAt(0.25, 900, 500, "frequency");
  assert.equal(v.win.t0, -0.5);
  assert.equal(v.win.t1, 5399.5);
  const {c0, c1} = v.win;
  assert.equal(c1 - c0, 256);
  v.zoomAt(0.5, 900, 500, "time");
  assert.equal(v.win.t1 - v.win.t0, 2700);
  assert.deepEqual([v.win.c0, v.win.c1], [c0, c1]);
});

test("a flag source change keeps the original scale when zoomed into another scan", () => {
  const cache = new Map();
  const q = new URLSearchParams("field=0&spw=0&scan=1&p=1&q=2&quantity=amp&product=XX");
  const first = { scan: 1, vmin: 1, vmax: 2, colormap: "viridis", data_stamp: "1/0" };
  const zoomed = { ...first, scan: 17, vmin: 10, vmax: 20 };
  const scale = overviewScale(cache, q, first);
  q.set("flagversion", "<none>");
  assert.deepEqual(overviewScale(cache, q, zoomed), scale);
  assert.equal(overviewScale(cache, q, { ...zoomed, data_stamp: "1/1" }).vmin, 10);
  q.set("p", "3");
  assert.equal(overviewScale(cache, q, zoomed).vmax, 20);
});

test("pipelined bands preserve order, limit reads and isolate failures", async () => {
  const jobs = bands.map(band => ({ band, params: {} }));
  const abort = new AbortController();
  const started = [];
  let resolveFirst;
  const fetch = async band => {
    started.push(band.scan);
    if (band.scan === 7) return new Promise(resolve => { resolveFirst = resolve; });
    if (band.scan === 2) throw Error("missing");
    return band.scan;
  };
  const reads = readBands(jobs, 2, abort.signal, fetch);
  const first = reads.next();
  assert.deepEqual(started, [7, 2]);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(started, [7, 2, 9], "a free worker starts scan 9 even while 7 is pending");
  resolveFirst(7);
  assert.equal((await first).value.block, 7);
  assert.deepEqual(started, [7, 2, 9]);
  assert.equal((await reads.next()).value.error.message, "missing");
  assert.equal((await reads.next()).value.block, 9);
  assert.equal((await reads.next()).done, true);
});

test("aborted viewport discards in-flight responses and queued bands", async () => {
  const controller = new AbortController();
  const started = [];
  const reads = readBands(bands.map(band => ({ band })), 2, controller.signal, async band => {
    started.push(band.scan);
    return band.scan;
  });
  const first = reads.next();
  controller.abort();
  assert.equal((await first).done, true);
  assert.deepEqual(started, [7, 2]);
});

test("remote overview bin budget keeps every scan and restores a zoomed scan", () => {
  const many = layoutBands(Array.from({ length: 24 }, (_, scan) => ({scan, times: Array(225)})));
  const req = { t0: 0, t1: 5400, c0: 0, c1: 1024, max_t: 792, max_c: 1565 };
  const jobs = visibleBands(many, req, 3, 100000);
  assert.equal(jobs.length, 24);
  assert.equal(jobs[0].band.scan, 3);
  assert.ok(jobs.every(j => j.params.max_t > 0 && j.params.max_c > 0));
  assert.ok(jobs.reduce((n, j) => n + j.params.max_t * j.params.max_c, 0) <= 100000);
  const narrow = visibleBands(many, {...req, c1: 1}, 0, 50);
  assert.ok(narrow.reduce((n, j) => n + j.params.max_t * j.params.max_c, 0) <= 50);
  const zoom = {...req, t1: 225};
  assert.deepEqual(visibleBands(many, zoom, 0, 100000), visibleBands(many, zoom, 0));
  assert.deepEqual(visibleBands(many, req, 0, 0), visibleBands(many, req, 0));
});
