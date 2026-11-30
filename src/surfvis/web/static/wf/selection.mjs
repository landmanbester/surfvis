// The selection tool's state, without the DOM: which gesture is under way and
// what a key or pointer event does to it. flagtool.mjs feeds it events and
// acts on what it returns. Tested in tests/js/selection.test.mjs.
//
// Gestures (plain left button; shift- and middle-drag stay the widget's pan):
//   drag                -> rectangle, pending on release
//   click, click, ...   -> polygon vertices
//   click first vertex, double-click or Enter -> close the polygon: pending
//   Enter on a pending selection -> "apply" (never the same press that closed it)
//   Backspace           -> drop the last vertex
//   Esc                 -> cancel whatever is under way
// Vertices are in data coordinates (fractional slot, channel), so zooming or
// panning mid-gesture is harmless; distances that decide a gesture are in
// screen pixels, measured through the toScreen the caller passes.

import { dragRectangle } from "./select.mjs";

// A press that moves further than this is a drag, not a click.
export const DRAG_PX = 4;
// A click this close to the first vertex closes the polygon.
export const CLOSE_PX = 8;
// A press this soon after, and this near, the click that closed a polygon is
// the second half of a double-click on the first vertex, not a new gesture.
export const DOUBLE_MS = 500;

const dist = (a, b) => Math.hypot(a.x - b.x, a.y - b.y);

export class Selection {
  constructor(ntime, nchan) {
    this.ntime = ntime;
    this.nchan = nchan;
    this.clear();
  }

  // idle | drawing (polygon under way) | dragging (rectangle under way) | pending
  clear() {
    this.mode = "idle";
    this.vertices = [];
    this.cursor = null; // {t, c, x, y}: the pointer, for the rubber band
    this.press = null; // where the button went down, until it comes up
    this.closedBy = null; // {x, y, at}: the click that closed the polygon
  }

  // A closed selection, ready for confirmation (e.g. carried over from another baseline).
  setPending(vertices) {
    this.clear();
    this.mode = "pending";
    this.vertices = vertices.map(([t, c]) => [t, c]);
  }

  // The rectangle a drag in progress would make, or null.
  get dragRect() {
    if (this.mode !== "dragging" || !this.press || !this.cursor) return null;
    return dragRectangle(this.press, this.cursor, this.ntime, this.nchan);
  }

  // Returns false when the press is ignored (the rest of a double-click).
  down(pt, now = Date.now()) {
    const c = this.closedBy;
    if (this.mode === "pending" && c && now - c.at < DOUBLE_MS && dist(c, pt) <= CLOSE_PX) return false;
    if (this.mode === "pending") this.clear(); // a new gesture replaces an unconfirmed one
    this.press = pt;
    this.cursor = pt;
    return true;
  }

  move(pt) {
    this.cursor = pt;
    if (this.press && this.mode === "idle" && dist(this.press, pt) > DRAG_PX) this.mode = "dragging";
  }

  // Returns "pending" when a selection closed, "drawing" when a vertex was
  // added, null otherwise. toScreen maps (t, c) to {x, y} as currently drawn.
  up(pt, toScreen, now = Date.now()) {
    const press = this.press;
    this.press = null;
    this.cursor = pt;
    if (!press) return null;
    if (this.mode === "dragging") {
      const rect = dragRectangle(press, pt, this.ntime, this.nchan);
      if (!rect) {
        this.clear();
        return null;
      }
      this.setPending(rect);
      return "pending";
    }
    if (this.mode === "drawing" && this.vertices.length >= 3) {
      const [t, c] = this.vertices[0];
      if (dist(toScreen(t, c), pt) <= CLOSE_PX) {
        this.close();
        this.closedBy = { x: pt.x, y: pt.y, at: now };
        return "pending";
      }
    }
    this.vertices.push([pt.t, pt.c]);
    this.mode = "drawing";
    return "drawing";
  }

  // The browser sends click, click, dblclick: the second click added a
  // vertex on top of the first, which is dropped before closing.
  doubleClick(toScreen) {
    if (this.mode !== "drawing") return null;
    const n = this.vertices.length;
    if (n >= 2) {
      const a = toScreen(...this.vertices[n - 2]);
      const b = toScreen(...this.vertices[n - 1]);
      if (dist(a, b) <= DRAG_PX) this.vertices.pop();
    }
    return this.vertices.length >= 3 ? this.close() : null;
  }

  // Returns "pending", "apply", "cleared", "drawing" or null (key not used).
  key(name) {
    if (name === "Escape") {
      if (this.mode === "idle") return null;
      this.clear();
      return "cleared";
    }
    if (name === "Enter") {
      if (this.mode === "drawing" && this.vertices.length >= 3) return this.close();
      if (this.mode === "pending") return "apply";
      return null;
    }
    if (name === "Backspace" && this.mode === "drawing") {
      this.vertices.pop();
      if (!this.vertices.length) this.clear();
      return this.mode === "drawing" ? "drawing" : "cleared";
    }
    return null;
  }

  close() {
    this.mode = "pending";
    this.press = null;
    return "pending";
  }
}

// The confirm button's label, from a dry run's answer.
export function confirmLabel(dry) {
  const n = (v) => v.toLocaleString("en-US");
  const on = dry.correlations?.length ? ` on ${dry.correlations.join(", ")}` : "";
  const over = dry.baselines > 1 ? ` · ${n(dry.baselines)} baselines` : "";
  if (dry.action === "unflag") {
    if (dry.changes === null) return `Unflag up to ${n(dry.cells)} cells${on}${over}`;
    if (!dry.changes) return `Nothing to unflag (${n(dry.cells)} selected, none flagged)${over}`;
    return `Unflag ${n(dry.changes)} flagged cells (${n(dry.cells)} selected)${on}${over}`;
  }
  if (dry.changes === null) return `Flag up to ${n(dry.cells)} cells${on}${over}`;
  if (!dry.changes) return `Nothing new to flag (${n(dry.cells)} selected, all flagged already)${over}`;
  return `Flag ${n(dry.changes)} new cells (${n(dry.cells)} selected)${on}${over}`;
}

// What an edit covered, in words: a baseline, an antenna's baselines or all.
function where(edit) {
  if (edit.scope === "all") return "all baselines";
  if (edit.scope === "antenna") return `every baseline of ${edit.scope_antennas[0]}`;
  const [a, b] = edit.antennas;
  return a === b ? `${a} auto` : `${a}–${b}`;
}

// The undo button's label for an edit summary from the server.
export function undoLabel(edit) {
  const what = edit.action === "unflag" ? "unflag of " : "";
  return `Undo ${what}${where(edit)}, scan ${edit.scan}, ${edit.changes.toLocaleString("en-US")} cells`;
}

// Whether an edit covered the baseline a panel shows, whichever order the panel names it in.
export function sameBaseline(edit, ctx, name1, name2) {
  if (edit.field !== ctx.field || edit.spw !== ctx.spw || edit.scan !== ctx.scan) return false;
  if (edit.scope === "all") return true;
  if (edit.scope === "antenna") return [name1, name2].includes(edit.scope_antennas[0]);
  const [a, b] = edit.antennas;
  return (a === name1 && b === name2) || (a === name2 && b === name1);
}

// Whether Enter (or the confirm button) may write the pending selection.
// The count must be for the action that will be written: after a switch,
// the old action's count stands until the recount arrives, and writing on
// it would apply one action under the other's label and number.
export function canApply({ busy, mode, dry, action, backupReady, disabled }) {
  return !busy && !disabled && mode === "pending" && !!dry && dry.action === action && dry.changes !== 0 && !!backupReady;
}

// The carried selection after the action switches to next. Only a pending
// selection takes the new action; one already applied (still carried, for
// arrow-Enter) keeps the action it was applied with, so arrow-Enter repeats it.
export function carryOnSwitch(carried, mode, next) {
  if (!carried || mode !== "pending") return carried;
  return { ...carried, action: next };
}

// The action a new panel starts on: a selection carried within its scan
// brings its own (arrow-Enter must not flag what was being unflagged);
// anything else starts on flag.
export function startingAction(carried, scan) {
  return carried && carried.scan === scan ? carried.action || "flag" : "flag";
}

// The /flag fields for the scope menu's value: "baseline", "antenna:<index>" or "all".
export function scopeParams(value) {
  if (value?.startsWith("antenna:")) return { baselines: "antenna", antenna: Number(value.slice(8)) };
  return { baselines: value === "all" ? "all" : "baseline" };
}
