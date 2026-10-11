// Greedy screen-space label placement for labels that sit beside their anchor (session titles,
// turns, sub-topics). The GPU collision filter only tests a label's anchor pixel, which misses
// offset labels, so these are resolved on the CPU over the few hundred labels in view.

export interface Box {
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface Candidate<T> {
  item: T;
  /** Screen-space box the label would occupy. */
  box: Box;
  priority: number;
}

const CELL = 80;

export class Occupancy {
  private cells = new Map<number, Box[]>();

  private *keys(b: Box) {
    for (let cx = Math.floor(b.x0 / CELL); cx <= Math.floor(b.x1 / CELL); cx++)
      for (let cy = Math.floor(b.y0 / CELL); cy <= Math.floor(b.y1 / CELL); cy++) yield (cx + 2048) * 4096 + (cy + 2048);
  }

  hits(b: Box): boolean {
    for (const k of this.keys(b)) {
      const arr = this.cells.get(k);
      if (!arr) continue;
      for (const o of arr) if (b.x0 < o.x1 && b.x1 > o.x0 && b.y0 < o.y1 && b.y1 > o.y0) return true;
    }
    return false;
  }

  add(b: Box) {
    for (const k of this.keys(b)) {
      let arr = this.cells.get(k);
      if (!arr) this.cells.set(k, (arr = []));
      arr.push(b);
    }
  }
}

/**
 * Like `place`, but each candidate may offer alternative boxes (e.g. the label nudged above,
 * below or beside its anchor); the first free one wins. Returns the chosen alternative index.
 */
export function placeWithAlternatives<T>(
  cands: { item: T; boxes: Box[]; priority: number }[],
  occ: Occupancy,
  cap = Infinity,
): { item: T; alt: number }[] {
  cands.sort((a, b) => b.priority - a.priority);
  const out: { item: T; alt: number }[] = [];
  for (const c of cands) {
    const alt = c.boxes.findIndex((b) => !occ.hits(b));
    if (alt < 0) continue;
    occ.add(c.boxes[alt]);
    out.push({ item: c.item, alt });
    if (out.length >= cap) break;
  }
  return out;
}

export function shift(b: Box, dx: number, dy: number): Box {
  return { x0: b.x0 + dx, x1: b.x1 + dx, y0: b.y0 + dy, y1: b.y1 + dy };
}

/** Keeps the highest-priority labels that do not overlap each other or existing boxes. */
export function place<T>(cands: Candidate<T>[], occ: Occupancy, cap = Infinity): T[] {
  cands.sort((a, b) => b.priority - a.priority);
  const out: T[] = [];
  for (const c of cands) {
    if (occ.hits(c.box)) continue;
    occ.add(c.box);
    out.push(c.item);
    if (out.length >= cap) break;
  }
  return out;
}

/** Rough text box for a label wrapped at `maxWidthEm` (TextLayer's maxWidth is in em units). */
export function textBox(
  text: string,
  size: number,
  charEm: number,
  maxWidthEm: number,
  anchorX: number,
  anchorY: number,
  align: "center" | "top",
  padX = 3,
  padY = padX,
): Box {
  const full = text.length * charEm * size;
  const maxW = maxWidthEm * size;
  // Word wrapping leaves ragged lines, so allow ~15% more than a perfect fill.
  const lines = Math.max(1, Math.ceil((full * 1.15) / maxW));
  const w = Math.min(full, maxW);
  const h = lines * size * 1.2;
  const y0 = align === "top" ? anchorY : anchorY - h / 2;
  return { x0: anchorX - w / 2 - padX, x1: anchorX + w / 2 + padX, y0: y0 - padY, y1: y0 + h + padY };
}
