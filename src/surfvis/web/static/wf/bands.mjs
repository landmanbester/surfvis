// Time is continuous in displayed slots. Every read, bin and flag operation
// stays in the contributing scan's local coordinates.
export function layoutBands(scans) {
  let start = 0;
  return scans.map(({ scan, times }) => {
    const end = start + times.length;
    const band = { scan, times, start, end };
    start = end;
    return band;
  });
}

export function visibleBands(bands, req, reference, budget = 0) {
  const jobs = [];
  for (const band of bands) {
    const t0 = Math.max(req.t0, band.start);
    const t1 = Math.min(req.t1, band.end);
    if (t1 <= t0) continue;
    const pixels = req.max_t * (t1 - t0) / (req.t1 - req.t0);
    const params = {
      ...req, t0: t0 - band.start, t1: t1 - band.start,
      max_t: Math.max(1, Math.ceil(pixels)),
    };
    jobs.push({ band, params });
  }
  // Reduce both axes for remote overviews. Once zoomed into one scan,
  // use the ordinary screen resolution. Never drop a short scan.
  if (budget > 0 && jobs.length > 1) {
    const width = Math.min(req.max_c, req.c1 - req.c0);
    const heights = jobs.map(({ params: p }) => Math.min(p.max_t, p.t1 - p.t0));
    const height = heights.reduce((sum, n) => sum + n, 0);
    const cells = width * height;
    if (cells > budget) {
      // Reserve a row per scan even for a one-channel window.
      const scale = Math.min(Math.sqrt(budget / cells), Math.max(0, budget - jobs.length) / height);
      const rows = heights.map(h => Math.max(1, Math.floor(h * scale)));
      const count = rows.reduce((sum, n) => sum + n, 0);
      const cols = Math.max(1, Math.min(width, Math.floor(budget / count)));
      jobs.forEach(({ params }, i) => {
        params.max_t = rows[i];
        params.max_c = cols;
      });
    }
  }
  const first = jobs.findIndex(({ band }) => band.scan === reference);
  if (first > 0) jobs.unshift(...jobs.splice(first, 1));
  return jobs;
}

export function bandAt(bands, slot) {
  return bands.find((b) => b.start <= slot && slot < b.end);
}

// A block may cover just part of a scan. Its last bin may be ragged.
export function sample(block, slot, channel) {
  const h = block.header;
  if (slot < h.t0 || slot >= h.t1 || channel < h.c0 || channel >= h.c1) return null;
  const i = Math.floor((slot - h.t0) / h.tstep);
  const j = Math.floor((channel - h.c0) / h.cstep);
  return {
    index: i * h.nc + j,
    rows: Math.min(h.tstep, h.t1 - h.t0 - h.tstep * i),
    cols: Math.min(h.cstep, h.c1 - h.c0 - h.cstep * j),
  };
}

// Retain the first successful band's limits even when it is offscreen on a
// flag-source change. A different data or gain generation needs fresh limits.
export function overviewScale(cache, query, header) {
  const { scan, vmin, vmax, colormap, data_stamp } = header;
  const recipe = ["field", "spw", "scan", "product", "column", "model", "gtable", "quantity"];
  const pair = [query.get("p"), query.get("q")].sort();
  const key = JSON.stringify([data_stamp, ...pair, ...recipe.map((k) => query.get(k))]);
  if (!cache.has(key)) cache.set(key, { scan, vmin, vmax, colormap });
  return cache.get(key);
}

// Keep a bounded window of requests in flight. Deliver them in selection
// order so network timing cannot choose the overview's colour scale.
// Capture rejections immediately, even if an earlier read is still pending
// or a zoom aborts the entire window before its promises are consumed.
export async function* readBands(jobs, limit, signal, fetchBlock) {
  let next = 0;
  const results = [];
  const complete = [];
  for (let i = 0; i < jobs.length; i++) {
    results.push(new Promise(resolve => complete.push(resolve)));
  }

  async function worker() {
    while (!signal.aborted && next < jobs.length) {
      const i = next++;
      const job = jobs[i];
      try {
        const block = await fetchBlock(job.band, job.params, signal);
        complete[i]({ ...job, block });
      } catch (error) {
        complete[i]({ ...job, error });
      }
    }
  }
  for (let i = 0; i < Math.min(limit, jobs.length); i++) void worker();
  for (let i = 0; i < jobs.length && !signal.aborted; i++) {
    const result = await results[i];
    if (signal.aborted) return;
    yield result;
  }
}
