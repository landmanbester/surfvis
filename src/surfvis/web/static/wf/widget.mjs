// One canvas and one global slot axis, with a separate reduced block for
// every visible scan. Flagging is mounted only for a single scan.
import { decode } from "./format.mjs";
import { LUTS } from "./luts.mjs";
import { paint } from "./colormap.mjs";
import { View, niceTicks, wheelFactor } from "./view.mjs";
import { layoutBands, visibleBands, readBands, bandAt, sample, overviewScale } from "./bands.mjs";

const MARGIN = { left: 76, right: 78, top: 8, bottom: 40 };
const REFINE_MS = 150;
const FONT = "12px ui-sans-serif, system-ui, sans-serif";

// A panel is replaced on every baseline click. Remember only numbers,
// never the previous panel's buffers, elements or FLAG.
const windows = new Map();
const overviewScales = new Map();
let locked = null;
let axes = "both";
let overlay = true;

function utc(seconds) {
  return new Date(seconds * 1000).toISOString().slice(11, 19);
}

export async function mount(root) {
  if (!root.isConnected || root.waterfall) return;
  const canvas = root.querySelector(".wf-canvas");
  const plot = canvas.parentElement;
  const readout = root.querySelector(".wf-readout");
  const help = readout.textContent;
  const ctx = canvas.getContext("2d");
  const layers = [];
  const progress = root.querySelector(".wf-progress");
  const errors = root.querySelector(".wf-errors");
  const flagbar = root.querySelector(".wf-flagbar");
  const overview = Boolean(progress);
  const flags = root.querySelector(".wf-flags");
  const lock = root.querySelector(".wf-lock");
  const axis = root.querySelector(".wf-axis");
  const query = new URL(root.dataset.src, location.href).searchParams;
  const meta = JSON.parse(root.querySelector(".wf-layout").textContent);
  const bands = layoutBands(meta.bands);
  const summary = query.get("scan");
  const reference = summary === "all" ? null : Number(summary);
  const view = new View(bands.at(-1).end, meta.freqs.length);
  const field = [query.get("field"), query.get("spw")].join("/");
  const key = [field, overview ? "all" : bands[0].scan, view.ntime, view.nchan].join("/");
  if (windows.has(key)) view.win = { ...windows.get(key) };
  const scaleKey = field + "/" + query.get("quantity");
  if (locked?.key !== scaleKey) locked = null;
  lock.checked = Boolean(locked);
  flags.checked = overlay;
  axis.value = axes;
  let automatic = null;
  const limits = () => locked ?? automatic;
  let refineTimer = null;
  let drag = null;
  let controller = null;
  let lastRequest = null;
  let ready = false;
  const life = new AbortController();
  const rect = () => ({
    x: MARGIN.left, y: MARGIN.top,
    w: Math.max(1, canvas.clientWidth - MARGIN.left - MARGIN.right),
    h: Math.max(1, canvas.clientHeight - MARGIN.top - MARGIN.bottom),
  });

  function resize() {
    const dpr = window.devicePixelRatio || 1;
    const w = plot.clientWidth;
    const top = plot.getBoundingClientRect().top + window.scrollY;
    const h = document.body.classList.contains("expanded")
      ? Math.max(300, window.innerHeight - top - 72)
      : Math.max(260, Math.round(w * 0.48));
    canvas.style.height = h + "px";
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }

  async function fetchBlock(band, params, signal) {
    const args = new URLSearchParams(params);
    if (overview || band.scan !== reference) args.set("band", band.scan);
    const start = performance.now();
    const res = await fetch(root.dataset.src + "&" + args, { signal });
    if (!res.ok) {
      let detail = "HTTP " + res.status;
      try {
        detail = (await res.json()).detail ?? detail;
      } catch (_) {}
      throw new Error(detail);
    }
    const headers = performance.now();
    const buffer = await res.arrayBuffer();
    const received = performance.now();
    const block = decode(buffer);
    const server = res.headers.get("Server-Timing")?.match(/\btotal;dur=([\d.]+)/);
    if (server) {
      const decoded = performance.now();
      block.timing = {
        scan: band.scan, bytes: buffer.byteLength, transfer: Number(res.headers.get("Content-Length")), server: Number(server[1]),
        toHeaders: headers - start, body: received - headers, decode: decoded - received, decoded,
      };
    }
    const h = block.header;
    if (h.scan !== band.scan || h.ntime !== band.times.length || h.nchan !== view.nchan) {
      throw new Error("Scan grid changed. Reload the page.");
    }
    return block;
  }

  function repaint(band) {
    if (!band.block) return;
    const { header: h, values, flags } = band.block;
    const { vmin, vmax } = limits();
    const off = document.createElement("canvas");
    off.width = h.nc;
    off.height = h.nt;
    const octx = off.getContext("2d");
    const img = octx.createImageData(h.nc, h.nt);
    paint(values, flags, LUTS[h.colormap], vmin, vmax, img.data, {
      nt: h.nt, nc: h.nc, showFlags: overlay,
    });
    octx.putImageData(img, 0, 0);
    band.image = off;
  }

  function drawBand(band, r) {
    const bottom = Math.min(r.y + r.h, view.toScreen(band.start - 0.5, 0, r).y);
    const top = Math.max(r.y, view.toScreen(band.end - 0.5, 0, r).y);
    if (top >= bottom) return;
    ctx.fillStyle = band.error ? "#dadce1" : "#f1f3f8";
    ctx.fillRect(r.x, top, r.w, bottom - top);
    if (!band.image) {
      if (bottom - top >= 13 && overview) {
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillStyle = "#555969";
        ctx.font = FONT;
        ctx.fillText(band.error ? "Unavailable" : "Loading…", r.x + r.w / 2, (top + bottom) / 2);
      }
      return;
    }
    const h = band.block.header;
    // Clip the padded last bin to its true extent, including at seams.
    const a = view.toScreen(band.start + h.t0 - 0.5, h.c0 - 0.5, r);
    const b = view.toScreen(band.start + h.t0 + h.nt * h.tstep - 0.5, h.c0 + h.nc * h.cstep - 0.5, r);
    const end = view.toScreen(band.start + h.t1 - 0.5, h.c1 - 0.5, r);
    ctx.save();
    ctx.beginPath();
    ctx.rect(a.x, end.y, end.x - a.x, a.y - end.y);
    ctx.clip();
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(band.image, a.x, b.y, b.x - a.x, a.y - b.y);
    ctx.fillStyle = "#bfc3cb";
    for (const slot of h.missing_slots) {
      const y = view.toScreen(band.start + slot + 0.5, 0, r).y;
      ctx.fillRect(r.x, y, r.w, r.h / (view.win.t1 - view.win.t0));
    }
    ctx.restore();
  }

  function draw() {
    const r = rect();
    ctx.clearRect(0, 0, canvas.clientWidth, canvas.clientHeight);
    ctx.save();
    ctx.beginPath();
    ctx.rect(r.x, r.y, r.w, r.h);
    ctx.clip();
    for (const band of bands) drawBand(band, r);
    for (const layer of layers) layer(ctx, api);
    ctx.restore();
    drawAxes(r);
    if (automatic) drawColourbar(r, { ...automatic, ...limits() });
  }

  function drawScans(r) {
    let last = Infinity;
    for (const band of bands) {
      const bottom = view.toScreen(band.start - 0.5, 0, r).y;
      const top = view.toScreen(band.end - 0.5, 0, r).y;
      if (bottom <= r.y || top >= r.y + r.h) continue;
      if (bottom < r.y + r.h && bottom - top >= 3) {
        ctx.fillStyle = "rgba(255,255,255,.65)";
        ctx.fillRect(r.x, bottom, r.w, 1);
      }
      const y = (Math.min(bottom, r.y + r.h) + Math.max(top, r.y)) / 2;
      if (last - y >= 14) {
        ctx.fillStyle = "#222";
        ctx.fillText((band.scan === reference ? "▶ " : "") + band.scan, r.x - 7, y);
        last = y;
      }
    }
  }

  function drawAxes(r) {
    ctx.strokeStyle = "#222";
    ctx.lineWidth = 1;
    ctx.strokeRect(r.x + 0.5, r.y + 0.5, r.w, r.h);
    ctx.fillStyle = "#222";
    ctx.font = FONT;
    const w = view.win;

    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    for (const c of niceTicks(Math.max(w.c0, 0), Math.min(w.c1, view.nchan - 1), Math.max(2, Math.min(8, Math.floor(r.w / 50))), true)) {
      const { x } = view.toScreen(0, c, r);
      ctx.fillRect(x, r.y + r.h, 1, 4);
      ctx.fillText(String(c), x, r.y + r.h + 6);
    }
    ctx.fillText("Channel", r.x + r.w / 2, r.y + r.h + 22);

    ctx.textAlign = "right";
    ctx.textBaseline = "middle";
    if (overview) {
      drawScans(r);
    } else {
      for (const t of niceTicks(Math.max(w.t0, 0), Math.min(w.t1, view.ntime - 1), 6, true)) {
        const { y } = view.toScreen(t, 0, r);
        ctx.fillRect(r.x - 4, y, 4, 1);
        ctx.fillText(utc(bands[0].times[t]), r.x - 6, y);
      }
    }
    ctx.save();
    ctx.fillStyle = "#222";
    ctx.translate(14, r.y + r.h / 2);
    ctx.rotate(-Math.PI / 2);
    ctx.textAlign = "center";
    ctx.fillText(overview ? "Scan" : `UTC on ${new Date(bands[0].times[0] * 1000).toISOString().slice(0, 10)}`, 0, 0);
    ctx.restore();
  }

  function drawColourbar(r, h) {
    const lut = LUTS[h.colormap];
    const x = r.x + r.w + 12;
    const bw = 14;
    for (let i = 0; i < r.h; i++) {
      const k = Math.min(255, Math.floor(((r.h - 1 - i) / (r.h - 1)) * 256));
      ctx.fillStyle = `rgb(${lut[3 * k]},${lut[3 * k + 1]},${lut[3 * k + 2]})`;
      ctx.fillRect(x, r.y + i, bw, 1);
    }
    ctx.strokeStyle = "#222";
    ctx.strokeRect(x + 0.5, r.y + 0.5, bw, r.h);
    ctx.fillStyle = "#222";
    ctx.font = FONT;
    ctx.textAlign = "left";
    ctx.textBaseline = "middle";
    for (const v of niceTicks(h.vmin, h.vmax, 5)) {
      const y = r.y + r.h - ((v - h.vmin) / (h.vmax - h.vmin)) * r.h;
      ctx.fillRect(x + bw, y, 4, 1);
      ctx.fillText(Number(v.toPrecision(4)).toString(), x + bw + 6, y);
    }
  }

  function scheduleRefine() {
    clearTimeout(refineTimer);
    refineTimer = setTimeout(() => refine(), REFINE_MS);
  }

  function showScale() {
    if (overview) root.querySelector(".wf-scale").textContent = locked ? "Scale locked" : "Scale from scan " + automatic.scan;
  }

  function report(jobs, current) {
    if (!overview) return;
    const failures = jobs.filter(({ band }) => band.error);
    const loaded = jobs.filter(({ band, params }) => band.params === JSON.stringify(params)).length;
    progress.textContent = [
      loaded + "/" + jobs.length + " visible scans loaded",
      current && "reading scan " + current.scan,
    ].filter(Boolean).join(" · ");
    errors.textContent = [
      ...meta.missing.map((n) => "Scan " + n + " absent from the MS"),
      ...failures.map(({ band }) => "Scan " + band.scan + " · " + band.error),
    ].join(" / ");
    errors.hidden = !errors.textContent;
  }

  // A new viewport cancels outstanding requests and drops the remaining queue.
  async function refine(force = false) {
    if (life.signal.aborted) return;
    const req = view.request(rect(), window.devicePixelRatio || 1);
    const id = JSON.stringify(req);
    if (!force && lastRequest === id) return;
    lastRequest = id;
    controller?.abort();
    controller = new AbortController();
    const { signal } = controller;
    const jobs = visibleBands(bands, req, reference, Number(root.dataset.overviewBins));
    const started = performance.now();
    for (const band of bands) {
      // Invalidate the pixels AND the signature before starting a post-edit
      // read. A pan or reset may cancel that read and return to this window.
      if (force || band.end <= req.t0 || band.start >= req.t1) {
        band.block = band.image = band.params = band.error = null;
      }
    }
    if (force) {
      if (flagbar) flagbar.inert = true;
      readout.textContent = help;
      draw();
    }
    if (ready && !overview) plot.classList.add("refining");
    const missing = jobs.filter(({ band, params }) => band.params !== JSON.stringify(params));
    const limit = Number(root.dataset.scanConcurrency) || 1;
    let completed = 0;
    report(jobs, missing[0]?.band);
    for await (const { band, params, block, error } of readBands(missing, limit, signal, fetchBlock)) {
      if (signal.aborted || !root.isConnected) return;
      const rendering = performance.now();
      try {
        if (error) throw error;
        const h = block.header;
        if (!automatic) {
          automatic = overview ? overviewScale(overviewScales, query, h) : h;
          lock.disabled = false;
          showScale();
          const title = root.querySelector(".wf-title");
          title.textContent = overview ? h.title.replace("scan " + h.scan + " ", "all scans ") : h.title;
          title.title = title.textContent;
        }
        band.block = block;
        band.error = null;
        band.params = JSON.stringify(params);
        repaint(band);
        if (!overview) {
          if (flagbar) flagbar.inert = false;
          errors.hidden = true;
        }
      } catch (err) {
        if (signal.aborted) return;
        if (!overview) {
          lastRequest = null;
          plot.classList.remove("refining", "loading");
          readout.textContent = err.message;
          if (ready && !band.block) {
            errors.textContent = "Could not refresh the flags. Click Reset view to retry. " + err.message;
            errors.hidden = false;
          }
          if (!ready) {
            const p = document.createElement("p");
            p.className = "problems";
            p.textContent = err.message;
            plot.replaceWith(p);
            teardown();
          }
          return;
        }
        band.block = band.image = band.params = null;
        band.error = err.message;
      }
      report(jobs, missing[++completed]?.band);
      draw();
      if (band.block?.timing) {
        const { decoded, ...stats } = band.block.timing;
        const now = performance.now();
        console.debug("[surfvis] waterfall (ms)", { ...stats, waitForOrder: rendering - decoded, render: now - rendering, elapsed: now - started });
      }
    }
    if (signal.aborted || !root.isConnected) return;
    report(jobs);
    plot.classList.remove("refining", "loading");
    if (ready || signal.aborted) return;
    ready = true;
    if (root.dataset.flag && !overview) {
      const tool = await import(new URL("./flagtool.mjs" + new URL(import.meta.url).search, import.meta.url));
      if (!life.signal.aborted && root.isConnected) tool.attach(root, api);
    }
    root.dispatchEvent(new CustomEvent("wf:ready", { bubbles: true, detail: api }));
  }

  function describe(x, y) {
    if (!api.inPlot(x, y)) return help;
    const { t, c } = api.toData(x, y);
    const slot = Math.round(t);
    const chan = Math.round(c);
    const band = bandAt(bands, slot);
    if (!band || chan < 0 || chan >= view.nchan) return help;
    const local = slot - band.start;
    const time = new Date(band.times[local] * 1000).toISOString();
    const parts = [
      "scan " + band.scan,
      time.slice(0, 10) + " " + utc(band.times[local]) + " UTC (slot " + local + ")",
      "channel " + chan + " (" + (meta.freqs[chan] / 1e6).toFixed(3) + " MHz)",
    ];
    if (!band.block) parts.push(band.error || "Loading…");
    else if (band.block.header.missing_slots.includes(local)) parts.push("No MS row");
    else {
      const bin = sample(band.block, local, chan);
      if (bin) {
        const { index, rows, cols } = bin;
        const binned = rows * cols > 1 ? " over " + rows + "×" + cols + " cells" : "";
        parts.push(band.block.header.quantity + " " + Number(band.block.values[index].toPrecision(5)) + binned);
        parts.push(Math.round((100 * band.block.flags[index]) / 255) + "% flagged");
      }
    }
    return parts.join(" · ");
  }

  const api = {
    canvas,
    toData: (x, y) => view.toData(x, y, rect()),
    toScreen: (t, c) => view.toScreen(t, c, rect()),
    addLayer(fn) {
      layers.push(fn);
      draw();
    },
    redraw: () => draw(),
    // Whether a canvas point (CSS pixels) is on the plot, not in its margins.
    inPlot(x, y) {
      const r = rect();
      return x >= r.x && x <= r.x + r.w && y >= r.y && y <= r.y + r.h;
    },
    // The visible window, in data coordinates, for clipping overlays.
    get window() {
      return { ...view.win };
    },
    // Re-fetch what is on screen (after a flag edit), keeping the view.
    reload: () => refine(true),
    dispose: teardown,
    life: life.signal,
    get view() {
      return view;
    },
  };

  // Input. Listeners on window/document stop once the panel is replaced.
  canvas.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      const { t, c } = view.toData(e.offsetX, e.offsetY, rect());
      view.zoomAt(wheelFactor(e.deltaY, e.deltaMode), t, c, axes);
      draw();
      scheduleRefine();
    },
    { passive: false },
  );
  canvas.addEventListener("pointerdown", (e) => {
    if (!((e.button === 0 && e.shiftKey) || e.button === 1)) return;
    e.preventDefault();
    canvas.setPointerCapture(e.pointerId);
    drag = { x: e.offsetX, y: e.offsetY };
  });
  canvas.addEventListener("pointermove", (e) => {
    if (drag) {
      const r = rect();
      const a = view.toData(drag.x, drag.y, r);
      const b = view.toData(e.offsetX, e.offsetY, r);
      view.pan(a.t - b.t, a.c - b.c);
      drag = { x: e.offsetX, y: e.offsetY };
      draw();
    }
    readout.textContent = describe(e.offsetX, e.offsetY);
  });
  canvas.addEventListener("pointerup", () => {
    if (drag) scheduleRefine();
    drag = null;
  });
  canvas.addEventListener("lostpointercapture", () => {
    drag = null;
  });
  canvas.addEventListener("pointerleave", () => {
    readout.textContent = help;
  });
  root.querySelector(".wf-reset").addEventListener("click", (e) => {
    e.currentTarget.blur(); // a focused button would take the selection's Enter
    view.reset();
    draw();
    scheduleRefine();
  });
  axis.addEventListener("change", () => {
    axes = axis.value;
    axis.blur();
  });
  flags.addEventListener("change", () => {
    flags.blur();
    overlay = flags.checked;
    bands.forEach(repaint);
    draw();
  });
  lock.addEventListener("change", () => {
    lock.blur();
    locked = lock.checked ? { key: scaleKey, vmin: automatic.vmin, vmax: automatic.vmax } : null;
    showScale();
    bands.forEach(repaint);
    draw();
  });
  if (overview) {
    canvas.addEventListener("click", (e) => {
      if (e.shiftKey || e.button !== 0 || !api.inPlot(e.offsetX, e.offsetY)) return;
      const band = bandAt(bands, Math.round(api.toData(e.offsetX, e.offsetY).t));
      if (band && !band.error) root.dispatchEvent(new CustomEvent("wf:open-scan", { bubbles: true, detail: band.scan }));
    });
  }
  const onKey = (e) => {
    if (!root.isConnected) return teardown();
    if (e.key === "0" && !e.target.closest("input, select, textarea")) {
      view.reset();
      draw();
      scheduleRefine();
    }
  };
  document.addEventListener("keydown", onKey, { signal: life.signal });
  function onResize() {
    if (!root.isConnected) return teardown();
    resize();
    draw();
    scheduleRefine();
  }
  const observer = new ResizeObserver(onResize);
  window.addEventListener("resize", onResize, { signal: life.signal });
  document.addEventListener("wf:resize", onResize, { signal: life.signal });

  function teardown() {
    if (life.signal.aborted) return;
    windows.set(key, { ...view.win });
    life.abort();
    observer.disconnect();
    clearTimeout(refineTimer);
    controller?.abort();
  }
  document.body.addEventListener(
    "htmx:beforeSwap",
    (e) => {
      if (e.detail.target?.contains(root) && e.detail.shouldSwap) teardown();
    },
    { signal: life.signal },
  );

  root.waterfall = api;
  resize();
  if (overview) plot.classList.remove("loading");
  draw();
  observer.observe(plot);
  await refine();
  return api;
}
