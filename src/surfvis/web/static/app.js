import { Carry } from "./carry.mjs";
import { includesScan, jobText, recomputedNote, recomputeLabel, staleCells } from "./stale.mjs";

// Behaviour htmx does not cover: loading feedback, the selected baseline,
// the hover readout, keyboard navigation, and carrying waterfall settings
// from one baseline to the next.

// The selected baseline, by antenna names rather than grid indices: a
// different scan can hold a different set of antennas.
let selected = null;

function gridData() {
  const node = document.getElementById("grid-data");
  return node ? JSON.parse(node.textContent) : null;
}

function cellFor(names) {
  const data = gridData();
  if (!data || !names) return null;
  const p = data.names.indexOf(names[0]);
  const q = data.names.indexOf(names[1]);
  if (p < 0 || q < 0) return null;
  // Null for the diagonal unless it plots auto-correlations: only then does it carry data-pq.
  return document.querySelector(`.grid i[data-pq="${p},${q}"]`);
}

function pq(cell) {
  return cell.dataset.pq.split(",").map(Number);
}

function markSelected() {
  document.querySelectorAll(".grid i.selected").forEach((c) => c.classList.remove("selected"));
  cellFor(selected)?.classList.add("selected");
}

// The picker and keyboard both use the grid's normal click path, including
// the auto-correlation check and settings carried between baselines.
const picker = document.getElementById("baseline");
const [first, second] = picker.querySelectorAll("select");
const pickerStatus = picker.querySelector(".baseline-status");

function syncPicker() {
  const data = gridData();
  if (!data) return;
  picker.hidden = false;
  for (const [i, select] of [first, second].entries()) {
    select.replaceChildren(...data.names.map((name) => new Option(name, name)));
    select.value = data.names.includes(selected?.[i]) ? selected[i] : data.names[i] ?? data.names[0];
  }
  pickerStatus.textContent = "";
}

picker.addEventListener("submit", (event) => {
  event.preventDefault();
  if (navigation) return;
  const cell = cellFor([first.value, second.value]);
  if (!cell) {
    pickerStatus.textContent = "This scan has no data for that pair.";
    return;
  }
  document.activeElement?.blur();
  cell.click();
  document.getElementById("waterfall").scrollIntoView({ block: "start" });
});

function expandWaterfall(expanded) {
  document.body.classList.toggle("expanded", expanded);
  const button = document.querySelector(".wf-expand");
  if (button) button.textContent = expanded ? "Collapse" : "Expand";
  document.dispatchEvent(new Event("wf:resize"));
}

document.getElementById("restore-grid").addEventListener("click", () => expandWaterfall(false));
document.addEventListener("click", (e) => {
  if (!e.target.closest(".wf-expand")) return;
  expandWaterfall(!document.body.classList.contains("expanded"));
  window.scrollTo(0, 0);
});

// A selector changes before /scans and /heatmap have replaced the grid.
// Retire the previous scan's edit tool and ignore its grid until then.
let navigation = null;
let panelRequest = null;
let pendingRedraw = null;
const waterfall = document.getElementById("waterfall");
const heatmap = document.getElementById("heatmap");

function discardSelection() {
  document.dispatchEvent(new Event("wf:discard"));
}

function retirePanel() {
  const root = waterfall.querySelector(".wf");
  if (!root) return;
  root.inert = true;
  root.waterfall?.dispose();
}

document.body.addEventListener("htmx:beforeRequest", (e) => {
  const { target, xhr } = e.detail;
  target.classList.add("loading");
  if (target === waterfall) {
    panelRequest = xhr;
    retirePanel();
    return;
  }
  if (target !== heatmap && target.id !== "selectors") return;
  navigation = xhr;
  // A new summary scope resets the waterfall. Keep a local drill-down
  // across baseline, product and colour-scale changes.
  if (target.id === "selectors") {
    delete carry.params.wf_scan;
    discardSelection();
  }
  heatmap.inert = picker.inert = true;
  if (!selected) return;
  panelRequest = null;
  htmx.trigger(waterfall, "htmx:abort");
  retirePanel();
  waterfall.textContent = "Loading scan…";
});

function failedRequest({ detail: { xhr } }) {
  const summary = xhr === navigation;
  if (!summary && xhr !== panelRequest) return;
  discardSelection();
  carry.reset();
  expandWaterfall(false);
  const message = document.createElement("p");
  message.className = "problems";
  message.setAttribute("role", "alert");
  if (summary) {
    navigation = pendingRedraw = null;
    picker.hidden = true;
    waterfall.replaceChildren();
    message.textContent = "Could not load the summary. Change the selection or reload the page.";
    heatmap.replaceChildren(message);
    heatmap.inert = false;
  } else {
    panelRequest = null;
    message.textContent = "Could not load the waterfall. Select a baseline to retry.";
    waterfall.replaceChildren(message);
  }
}

document.body.addEventListener("htmx:afterRequest", (e) => {
  const { target, failed, xhr } = e.detail;
  target.classList.remove("loading");
  if (failed || xhr.status === 204) failedRequest(e);
});
// Transport errors have no HTTP response. An intentional hx-sync abort
// also has status zero, but it is followed by the replacement request.
document.body.addEventListener("htmx:sendError", failedRequest);
document.body.addEventListener("htmx:timeout", failedRequest);

// A cell click carries the waterfall controls the user moved off the
// heatmap's defaults, so a choice survives a change of baseline (carry.mjs).
const carry = new Carry();
document.body.addEventListener("htmx:afterSettle", (e) => {
  if (e.detail.target !== waterfall || e.detail.xhr !== panelRequest) return;
  const panel = e.detail.target.querySelector(".panel");
  expandWaterfall(document.body.classList.contains("expanded"));
  if (!panel) return carry.reset();
  const keep = Object.fromEntries([...panel.querySelectorAll(".keep")].map((el) => [el.name, el.value]));
  carry.settled(keep, Boolean(panel.dataset.auto));
});

document.body.addEventListener("change", (e) => {
  const panel = e.target.closest("#waterfall .panel");
  if (panel && e.target.name === "wf_scan") discardSelection();
  if (panel && e.target.name) carry.changed(e.target.name, Boolean(panel.dataset.auto));
});

document.body.addEventListener("htmx:configRequest", (e) => {
  if (!e.detail.elt.matches(".grid i[data-pq]")) return;
  Object.assign(e.detail.parameters, carry.params);
});

document.body.addEventListener("click", (e) => {
  const cell = e.target.closest(".grid i[data-pq]");
  if (!cell) return;
  const data = gridData();
  const [p, q] = pq(cell);
  selected = [data.names[p], data.names[q]];
  [first.value, second.value] = selected;
  pickerStatus.textContent = "";
  markSelected();
});

document.body.addEventListener("htmx:afterSettle", (e) => {
  if (e.detail.target.id !== "heatmap") return;
  if (navigation && navigation !== e.detail.xhr) return;
  navigation = null;
  heatmap.inert = picker.inert = false;
  syncPicker();
  markSelected();
  if (pendingRedraw) {
    const where = pendingRedraw;
    pendingRedraw = null;
    redrawHeatmap(where);
  }
  // A new field, scan, bin or product: follow the selected baseline into it,
  // rather than leave a waterfall from somewhere else on screen.
  if (!selected) return;
  const cell = cellFor(selected);
  if (cell) {
    cell.click();
  } else {
    const hint = document.createElement("p");
    hint.className = "hint";
    const what = selected[0] === selected[1] ? `${selected[0]}'s auto-correlation` : `${selected[0]} \u00d7 ${selected[1]}`;
    hint.textContent = `${what} has no data here. Click a cell to plot another baseline.`;
    document.querySelector(".wf")?.waterfall?.dispose();
    document.getElementById("waterfall").replaceChildren(hint);
    expandWaterfall(false);
    carry.reset(); // no panel, so nothing to carry, as before a first click
  }
});

// Drill down in the lower panel without moving the heatmap or histogram.
document.addEventListener("wf:open-scan", (event) => {
  if (navigation || waterfall.classList.contains("loading")) return;
  const selector = waterfall.querySelector('select[name="wf_scan"]');
  if (!selector || !waterfall.contains(event.target)) return;
  selector.value = String(event.detail);
  if (selector.value) selector.dispatchEvent(new Event("change", { bubbles: true }));
});

// Cells whose chi-squared predates manual edits get a marker, and the header
// says how many and offers to recompute them (stale.mjs). Rendered with the
// heatmap, and fetched again whenever the waterfall applies or undoes an edit.
function markStale(stale) {
  const data = gridData();
  if (!data) return;
  const cells = staleCells(stale);
  const n = data.names.length;
  document.querySelectorAll(".grid i").forEach((cell, k) => {
    cell.classList.toggle("stale", cells.has(`${Math.floor(k / n)},${k % n}`));
  });
  const note = document.getElementById("stale-note");
  if (note) {
    note.querySelector(".stale-text").textContent = stale.note;
    note.hidden = !stale.note;
    const button = document.getElementById("recompute");
    button.textContent = recomputeLabel(stale);
    button.hidden = !button.textContent;
  }
  const done = document.getElementById("recomputed");
  if (done) {
    done.textContent = recomputedNote(stale);
    done.hidden = !done.textContent;
  }
}

async function refreshStale() {
  const grid = document.getElementById("grid-data");
  const where = gridData()?.where;
  if (!where) return;
  try {
    const res = await fetch(`/stale?${new URLSearchParams(where)}`);
    if (!res.ok) return;
    const stale = await res.json();
    // Only if the heatmap on screen is still the one asked about.
    if (grid.isConnected && !navigation) markStale(stale);
  } catch (_) {}
}

document.body.addEventListener("htmx:afterSettle", (e) => {
  if (e.detail.target.id === "heatmap") markStale(gridData()?.stale);
});
document.addEventListener("surfvis:flagged", refreshStale);

// Recompute: start the server's background job, show its progress, and
// redraw the heatmap when it is done. The redraw is swapped in here rather
// than through htmx, so the waterfall is not followed (it is the same scan),
// and it is dropped if the user has moved to another heatmap meanwhile.
function recomputeStatus(text, error = false) {
  const status = document.querySelector("#stale-note .recompute-status");
  if (!status) return;
  status.textContent = text;
  status.classList.toggle("error", error);
}

function recomputeButton(enabled) {
  const button = document.getElementById("recompute");
  if (button) button.disabled = !enabled;
}

async function redrawHeatmap(where) {
  // A navigation already in flight may have read the old totals.
  if (navigation) {
    pendingRedraw = where;
    return;
  }
  const grid = document.getElementById("grid-data");
  const data = gridData();
  if (!includesScan(data?.where, where)) return;
  try {
    const res = await fetch(`/heatmap?${data.query}`);
    if (!res.ok) throw new Error(`Could not redraw the heatmap (HTTP ${res.status}). Reload the page.`);
    const html = await res.text();
    // The product or scale can change even if the scan hasn't.
    if (navigation || !grid.isConnected) return;
    heatmap.innerHTML = html;
    htmx.process(heatmap);
    markSelected();
    markStale(gridData()?.stale);
    heatmap.querySelectorAll("img[data-plot]:not([src])").forEach(loadPlot);
  } catch (err) {
    if (!navigation && grid.isConnected) recomputeStatus(err.message, true);
  }
}

async function pollRecompute(where, id) {
  for (;;) {
    await new Promise((r) => setTimeout(r, 1000));
    let job;
    try {
      job = await (await fetch("/recompute/state")).json();
    } catch (err) {
      if (!includesScan(gridData()?.where, where)) return;
      recomputeButton(true);
      return recomputeStatus(`Lost track of the recompute: ${err.message}`, true);
    }
    const visible = includesScan(gridData()?.where, where);
    if (job.id !== id) {
      if (!visible) return;
      // Another tab started a job since, or the server restarted: ours is over.
      recomputeButton(true);
      return recomputeStatus("The recompute's outcome is unknown; reload to see the cells.", true);
    }
    if (job.state === "running") {
      if (visible) recomputeStatus(jobText(job));
      continue;
    }
    if (visible) {
      recomputeStatus(jobText(job), job.state !== "done");
      if (job.state !== "done") recomputeButton(true);
    }
    if (job.state === "done") await redrawHeatmap(where);
    return;
  }
}

document.body.addEventListener("click", async (e) => {
  const button = e.target.closest("#recompute");
  if (!button) return;
  const where = gridData()?.where;
  if (!where) return;
  button.disabled = true;
  try {
    const res = await fetch("/recompute", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(where),
    });
    const job = await res.json();
    if (!res.ok) {
      if (!includesScan(gridData()?.where, where)) return;
      recomputeStatus(job.detail || `HTTP ${res.status}`, true);
      button.disabled = false;
      return;
    }
    if (includesScan(gridData()?.where, where)) recomputeStatus(jobText(job));
    pollRecompute(where, job.id);
  } catch (err) {
    if (includesScan(gridData()?.where, where)) recomputeStatus(err.message, true);
    button.disabled = false;
  }
});

// The waterfall panel is drawn by static/wf/widget.mjs; mount it whenever the panel is (re)rendered.
document.body.addEventListener("htmx:afterSettle", (e) => {
  if (e.detail.target !== waterfall || e.detail.xhr !== panelRequest) return;
  const root = e.detail.target.querySelector(".wf[data-src]");
  if (!root) return;
  import(root.dataset.module).then((m) => {
    if (!root.inert) m.mount(root);
  });
});

// Hover: a tooltip at the cursor and the readout under the grid, both naming
// the antennas with their numbers (the grid index is the ANTENNA row).
function describe(cell) {
  const data = gridData();
  const [p, q] = pq(cell);
  const value = data.values[p][q];
  if (p === q) return [`${data.names[p]} (${p})`, "auto-correlation"];
  const names = `${data.names[p]} (${p}) \u00d7 ${data.names[q]} (${q})`;
  let stats = `\u03c7\u00b2/dof ${value === null ? "flagged" : value.toFixed(2)}`;
  if (data.positions) {
    const [a, b] = [data.positions[p], data.positions[q]];
    stats += ` \u00b7 ${Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]).toFixed(0)} m`;
  }
  return [names, stats];
}

let readoutDefault = null;
function showReadout(cell) {
  const readout = document.getElementById("readout");
  if (!readout) return;
  readoutDefault ??= readout.textContent;
  readout.textContent = cell ? describe(cell).join(" \u00b7 ") : readoutDefault;
}

document.body.addEventListener("mousemove", (e) => {
  const tip = document.getElementById("tip");
  const cell = e.target.closest(".grid i[data-pq]");
  showReadout(cell);
  if (!tip) return;
  if (!cell) {
    tip.hidden = true;
    return;
  }
  tip.textContent = describe(cell).join("\n");
  tip.hidden = false;
  // Below-right of the cursor, flipped when it would leave the viewport.
  const pad = 14;
  const { width, height } = tip.getBoundingClientRect();
  const x = e.clientX + pad + width > window.innerWidth ? e.clientX - pad - width : e.clientX + pad;
  const y = e.clientY + pad + height > window.innerHeight ? e.clientY - pad - height : e.clientY + pad;
  tip.style.left = `${x}px`;
  tip.style.top = `${y}px`;
});

// Arrow keys move the selection: up/down change antenna1 (the row),
// left/right antenna2 (the column), skipping cells that plot nothing (the
// diagonal, unless the MS has auto-correlations).
document.addEventListener("keydown", (e) => {
  const steps = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
  if (navigation || !(e.key in steps) || e.target.closest("input, select, textarea")) return;
  // Mid-selection on the waterfall: moving on would drop the half-drawn shape.
  if (document.querySelector('#waterfall .wf[data-drawing="1"]')) return;
  const current = cellFor(selected);
  const data = gridData();
  if (!current || !data) return;
  e.preventDefault();
  const n = data.names.length;
  let [p, q] = pq(current);
  const [dp, dq] = steps[e.key];
  let next = null;
  for (let step = 0; step < n && !next; step++) {
    p = (p + dp + n) % n;
    q = (q + dq + n) % n;
    next = document.querySelector(`.grid i[data-pq="${p},${q}"]`);
  }
  if (!next || next === current) return;
  next.click();
  showReadout(next);
});

// PNGs are fetched here rather than by an <img src>, so a failure's JSON detail
// arrives with the response. Re-requesting the URL to read it would redo the
// whole (expensive) MS read.
async function loadPlot(img) {
  const wrap = img.parentElement;
  try {
    const response = await fetch(img.dataset.plot);
    if (!response.ok) {
      let detail = "Could not render this plot.";
      try {
        detail = (await response.json()).detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    const url = URL.createObjectURL(await response.blob());
    img.addEventListener("load", () => URL.revokeObjectURL(url), { once: true });
    img.src = url;
    await img.decode().catch(() => {});
    wrap.classList.remove("loading");
  } catch (err) {
    if (!wrap.isConnected) return; // replaced by a newer selection meanwhile
    const p = document.createElement("p");
    p.className = "problems";
    p.textContent = err.message;
    wrap.replaceWith(p);
  }
}

document.body.addEventListener("htmx:afterSettle", (e) => {
  e.detail.target.querySelectorAll("img[data-plot]:not([src])").forEach(loadPlot);
});

// Save the whole page as a PNG, including what is scrolled out of view, which
// a screenshot cannot do. html-to-image (vendored) renders the DOM through an
// SVG foreignObject, so the grid, labels and controls come out as shown.
function pageName() {
  const pick = (name) => {
    const el = document.querySelector(`#selectors select[name="${name}"]`);
    return el ? el.selectedOptions[0]?.textContent.trim() : "";
  };
  const scan = document.querySelector('#selectors [name="scan"]').value;
  const shown = waterfall.querySelector('[name="wf_scan"]')?.value;
  const parts = ["surfvis", pick("field"), scan === "all" ? "all-scans" : `scan${scan}`, pick("c")];
  if (shown && shown !== scan) parts.push(`waterfall-${shown}`);
  if (selected && document.querySelector("#waterfall .panel")) {
    parts.push(selected[0] === selected[1] ? `${selected[0]}-auto` : `${selected[0]}-${selected[1]}`);
  }
  return parts.filter(Boolean).join("_").replace(/[^A-Za-z0-9_.+-]+/g, "") + ".png";
}

async function savePng(button) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "Saving\u2026";
  try {
    // The library re-downloads every <img> it embeds; for the waterfall that
    // would mean reading the MS again. Hand it the already-decoded pixels.
    for (const img of document.querySelectorAll("img")) {
      if (!img.complete || !img.naturalWidth || img.src.startsWith("data:")) continue;
      const canvas = document.createElement("canvas");
      canvas.width = img.naturalWidth;
      canvas.height = img.naturalHeight;
      canvas.getContext("2d").drawImage(img, 0, 0);
      img.dataset.src = img.src;
      img.src = canvas.toDataURL("image/png");
    }
    const body = document.body;
    const url = await htmlToImage.toPng(body, {
      backgroundColor: getComputedStyle(body).backgroundColor,
      width: body.scrollWidth,
      height: body.scrollHeight,
      pixelRatio: 2,
      skipFonts: true,
      filter: (node) => !["busy", "tip", "save-png"].includes(node.id),
    });
    const a = document.createElement("a");
    a.href = url;
    a.download = pageName();
    a.click();
  } catch (err) {
    alert(`Could not save the page: ${err}`);
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

document.getElementById("save-png")?.addEventListener("click", (e) => savePng(e.currentTarget));
