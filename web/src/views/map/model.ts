// Derived structures for the semantic map: colours, semantic-zoom thresholds, spatial lookups.
import type { MapData, MapSession, MapTopic, Segment, SegmentData, Subtopic } from "../../api";
import { modelColor, providerColor, recencyColor, sourceColor, topicColor, UNKNOWN, type RGB } from "../../lib/colors";

export type ColorMode = "topic" | "provider" | "model" | "source" | "recency";

/** On-screen radius (px) at which a topic level's label starts to appear / is fully shown. */
const LABEL_IN_PX = 48;
const LABEL_FULL_PX = 80;
/** Session titles appear once neighbours are this far apart on screen (median). */
const TITLE_SPACING_PX = 34;
/** Turns appear when a session's disc of turns is this large on screen. */
const SEGMENT_DISC_PX = 22;

export interface LevelBand {
  level: number;
  /** Median topic radius at this level, in world units. */
  medianRadius: number;
  /** Zoom where labels start fading in. */
  zIn: number;
  /** Zoom where labels are fully opaque. */
  zFull: number;
  /** Zoom where labels start fading out (the next level has taken over). */
  zFadeOut: number;
  /** Zoom where labels are gone. */
  zOut: number;
}

export interface MapModel {
  data: MapData;
  sessions: MapSession[];
  byId: Map<string, MapSession>;
  topics: Map<number, MapTopic>;
  levels: MapTopic[][];
  bands: LevelBand[];
  level0Index: Map<number, number>;
  fitZoom: number;
  minZoom: number;
  maxZoom: number;
  zTitles: number;
  zSegments: number;
  zSegmentLabels: number;
  center: [number, number];
  radiusOf: Float32Array;
  medianSpacing: number;
  timeRange: [number, number];
  grid: Grid<MapSession>;
  edges: MapEdge[];
  /** Parent → child links (sub-agent, delegated, reviewer, fork). */
  links: MapEdge[];
  /** Content-similarity links, hidden unless "Show connections" is on. */
  similar: MapEdge[];
  edgesBySession: Map<string, MapEdge[]>;
  /** Topic tree: children by parent id (null = level 0), biggest first. */
  topicChildren: Map<number | null, MapTopic[]>;
}

export type MapEdge = { src: MapSession; dst: MapSession; kind: string; path: [number, number][] };

/** Gentle quadratic arc between two points; bend side alternates so bundles fan out. */
function arc(a: MapSession, b: MapSession, k: number): [number, number][] {
  const dx = b.x - a.x,
    dy = b.y - a.y;
  const len = Math.hypot(dx, dy);
  if (len < 1e-6) return [
    [a.x, a.y],
    [b.x, b.y],
  ];
  const bend = len * 0.16 * (k % 2 === 0 ? 1 : -1);
  const cx = (a.x + b.x) / 2 - (dy / len) * bend,
    cy = (a.y + b.y) / 2 + (dx / len) * bend;
  const n = len > 60 ? 14 : 8;
  const pts: [number, number][] = [];
  for (let i = 0; i <= n; i++) {
    const t = i / n,
      u = 1 - t;
    pts.push([u * u * a.x + 2 * u * t * cx + t * t * b.x, u * u * a.y + 2 * u * t * cy + t * t * b.y]);
  }
  return pts;
}

export interface SegModel {
  segments: Segment[];
  subtopics: Subtopic[];
  bySession: Map<string, Segment[]>;
  subBySession: Map<string, Subtopic[]>;
  /** Spokes from session dot to each turn. */
  spokes: { from: [number, number]; to: [number, number]; session: MapSession }[];
  medianDisc: number;
  grid: Grid<Segment>;
}

const median = (a: number[]) => {
  if (!a.length) return 0;
  const s = [...a].sort((x, y) => x - y);
  return s[Math.floor(s.length / 2)];
};

/** Uniform grid for fast viewport and nearest-neighbour queries. */
export class Grid<T extends { x: number; y: number }> {
  cells = new Map<number, T[]>();
  constructor(
    items: T[],
    public cell: number,
  ) {
    for (const it of items) {
      const k = this.key(Math.floor(it.x / cell), Math.floor(it.y / cell));
      let arr = this.cells.get(k);
      if (!arr) this.cells.set(k, (arr = []));
      arr.push(it);
    }
  }
  key(cx: number, cy: number) {
    return (cx + 4096) * 8192 + (cy + 4096);
  }
  query(x0: number, y0: number, x1: number, y1: number, out: T[] = [], cap = Infinity): T[] {
    const c = this.cell;
    const cx0 = Math.floor(x0 / c),
      cx1 = Math.floor(x1 / c),
      cy0 = Math.floor(y0 / c),
      cy1 = Math.floor(y1 / c);
    if ((cx1 - cx0 + 1) * (cy1 - cy0 + 1) > 40000) return out;
    for (let cx = cx0; cx <= cx1; cx++)
      for (let cy = cy0; cy <= cy1; cy++) {
        const arr = this.cells.get(this.key(cx, cy));
        if (!arr) continue;
        for (const it of arr) {
          if (it.x >= x0 && it.x <= x1 && it.y >= y0 && it.y <= y1) {
            out.push(it);
            if (out.length >= cap) return out;
          }
        }
      }
    return out;
  }
  nearest(x: number, y: number, maxDist: number, skip?: T): T | null {
    let best: T | null = null;
    let bd = maxDist * maxDist;
    const r = Math.ceil(maxDist / this.cell);
    const cx = Math.floor(x / this.cell),
      cy = Math.floor(y / this.cell);
    for (let i = cx - r; i <= cx + r; i++)
      for (let j = cy - r; j <= cy + r; j++) {
        const arr = this.cells.get(this.key(i, j));
        if (!arr) continue;
        for (const it of arr) {
          if (it === skip) continue;
          const d = (it.x - x) ** 2 + (it.y - y) ** 2;
          if (d < bd) {
            bd = d;
            best = it;
          }
        }
      }
    return best;
  }
}

export function buildModel(data: MapData, viewport: { width: number; height: number }): MapModel {
  const sessions = data.sessions;
  const byId = new Map(sessions.map((s) => [s.id, s]));
  const topics = new Map(data.topics.map((t) => [t.id, t]));
  const nLevels = Math.max(data.levels, ...data.topics.map((t) => t.level + 1), 0);
  const levels: MapTopic[][] = Array.from({ length: nLevels }, () => []);
  for (const t of data.topics) levels[t.level]?.push(t);

  // Level-0 colours: biggest topics get the first (most distinct) palette slots.
  const level0Index = new Map<number, number>();
  [...(levels[0] ?? [])].sort((a, b) => b.size - a.size).forEach((t, i) => level0Index.set(t.id, i));

  const [bx0, by0, bx1, by1] = data.bounds ?? [0, 0, 1000, 1000];
  const span = Math.max(bx1 - bx0, by1 - by0, 1);
  const fitZoom = Math.log2(Math.min(viewport.width, viewport.height) / (span * 1.08));
  const center: [number, number] = [(bx0 + bx1) / 2, (by0 + by1) / 2];

  // Median nearest-neighbour spacing between sessions.
  const cell = span / Math.max(8, Math.sqrt(sessions.length));
  const grid = new Grid(sessions, cell);
  const sample = sessions.length > 1500 ? sessions.filter((_, i) => i % Math.ceil(sessions.length / 1500) === 0) : sessions;
  const nn: number[] = [];
  for (const s of sample) {
    const n = grid.nearest(s.x, s.y, cell * 3, s);
    if (n) nn.push(Math.hypot(n.x - s.x, n.y - s.y));
  }
  const medianSpacing = Math.max(median(nn), span / 4000);
  const zSpacing = Math.log2(TITLE_SPACING_PX / medianSpacing);

  // Semantic-zoom bands: each level's labels appear when its median topic radius reaches
  // LABEL_IN_PX on screen, and give way when the next level reaches LABEL_FULL_PX.
  const bands: LevelBand[] = levels.map((lv, L) => {
    const r = Math.max(median(lv.map((t) => t.radius)), 0.5);
    return {
      level: L,
      medianRadius: r,
      zIn: L === 0 ? -Infinity : Math.log2(LABEL_IN_PX / r),
      zFull: L === 0 ? -Infinity : Math.log2(LABEL_FULL_PX / r),
      zFadeOut: Infinity,
      zOut: Infinity,
    };
  });
  // Titles come in once typical neighbours are apart on screen, but no later than shortly
  // after the deepest topic level is fully shown: sessions often sit stacked on one spot,
  // which would push a pure spacing threshold far too deep. Overlaps are resolved by placement.
  const deepest = bands[bands.length - 1];
  const zTitles = deepest ? Math.min(zSpacing, deepest.zFull + 1.2) : zSpacing;
  for (let L = 0; L < bands.length; L++) {
    const next = bands[L + 1];
    if (next) {
      bands[L].zFadeOut = next.zFull + 0.35;
      bands[L].zOut = next.zFull + 1.1;
    } else {
      // Deepest level hands over to session titles.
      bands[L].zFadeOut = Math.max(zTitles + 1.2, (bands[L].zFull ?? 0) + 1);
      bands[L].zOut = bands[L].zFadeOut + 1;
    }
  }

  const radiusOf = new Float32Array(sessions.length);
  sessions.forEach((s, i) => (radiusOf[i] = 1.1 + Math.log10(1 + (s.n_messages || 0)) * 0.95));

  let t0 = Infinity,
    t1 = -Infinity;
  for (const s of sessions) {
    const t = s.updated_at ?? s.started_at;
    if (t) {
      t0 = Math.min(t0, t);
      t1 = Math.max(t1, t);
    }
  }
  if (!Number.isFinite(t0)) t0 = t1 = Date.now() / 1000;

  const edges = data.edges
    .filter((e) => byId.has(e.src) && byId.has(e.dst))
    .map((e, i) => {
      const src = byId.get(e.src)!,
        dst = byId.get(e.dst)!;
      return { src, dst, kind: e.kind, path: arc(src, dst, i) };
    });

  const links = edges.filter((e) => e.kind !== "similar");
  const similar = edges.filter((e) => e.kind === "similar");
  const edgesBySession = new Map<string, MapEdge[]>();
  for (const e of edges)
    for (const id of [e.src.id, e.dst.id]) {
      let arr = edgesBySession.get(id);
      if (!arr) edgesBySession.set(id, (arr = []));
      arr.push(e);
    }
  // Outline: topics that merely repeat their parent are skipped; their children hang under
  // the nearest ancestor that is shown.
  const shownAncestor = (id: number | null): number | null => {
    let t = id != null ? topics.get(id) : undefined;
    while (t && t.same_as_parent && t.parent_id != null) t = topics.get(t.parent_id);
    return t ? t.id : null;
  };
  const topicChildren = new Map<number | null, MapTopic[]>();
  for (const t of data.topics) {
    if (t.same_as_parent) continue;
    const k = t.level === 0 ? null : shownAncestor(t.parent_id);
    let arr = topicChildren.get(k);
    if (!arr) topicChildren.set(k, (arr = []));
    arr.push(t);
  }
  for (const arr of topicChildren.values()) arr.sort((a, b) => b.size - a.size);

  const zSegments = zTitles + 2.5; // refined once turns load
  return {
    data,
    sessions,
    byId,
    topics,
    levels,
    bands,
    level0Index,
    fitZoom,
    minZoom: fitZoom - 1.2,
    maxZoom: zSegments + 3,
    zTitles,
    zSegments,
    zSegmentLabels: zSegments + 1,
    center,
    radiusOf,
    medianSpacing,
    timeRange: [t0, t1],
    grid,
    edges,
    links,
    similar,
    edgesBySession,
    topicChildren,
  };
}

export function buildSegModel(seg: SegmentData, model: MapModel): SegModel {
  const bySession = new Map<string, Segment[]>();
  const spokes: SegModel["spokes"] = [];
  const disc: number[] = [];
  for (const g of seg.segments) {
    let arr = bySession.get(g.session_id);
    if (!arr) bySession.set(g.session_id, (arr = []));
    arr.push(g);
    const s = model.byId.get(g.session_id);
    if (s) {
      spokes.push({ from: [s.x, s.y], to: [g.x, g.y], session: s });
      if (disc.length < 6000) disc.push(Math.hypot(g.x - s.x, g.y - s.y));
    }
  }
  for (const arr of bySession.values()) arr.sort((a, b) => a.idx - b.idx);
  const subBySession = new Map<string, Subtopic[]>();
  for (const st of seg.subtopics) {
    let arr = subBySession.get(st.session_id);
    if (!arr) subBySession.set(st.session_id, (arr = []));
    arr.push(st);
  }
  const medianDisc = Math.max(median(disc), 0.3);
  return {
    segments: seg.segments,
    subtopics: seg.subtopics,
    bySession,
    subBySession,
    spokes,
    medianDisc,
    grid: new Grid(seg.segments, Math.max(medianDisc * 2, 1)),
  };
}

/** Recomputes the turn thresholds once turn geometry is known. */
export function withSegments(model: MapModel, seg: SegModel): MapModel {
  const zSegments = Math.log2(SEGMENT_DISC_PX / seg.medianDisc);
  return {
    ...model,
    zSegments,
    zSegmentLabels: zSegments + 1.3,
    maxZoom: Math.max(model.zTitles + 2, zSegments + 3.4),
  };
}

/** 0..1 visibility of a band at zoom z (smooth fade in and out). */
export function bandOpacity(b: LevelBand, z: number): number {
  const fadeIn = b.zIn === -Infinity ? 1 : smooth((z - b.zIn) / Math.max(0.01, b.zFull - b.zIn));
  const fadeOut = 1 - smooth((z - b.zFadeOut) / Math.max(0.01, b.zOut - b.zFadeOut));
  return Math.max(0, Math.min(fadeIn, fadeOut));
}

export function smooth(x: number) {
  const t = Math.min(1, Math.max(0, x));
  return t * t * (3 - 2 * t);
}

/** Deepest level whose labels are at least half visible: drives the halos and breadcrumb. */
export function currentLevel(model: MapModel, z: number): number {
  let cur = 0;
  for (const b of model.bands) if (z >= (b.zIn === -Infinity ? -Infinity : (b.zIn + b.zFull) / 2)) cur = b.level;
  return cur;
}

export function sessionColor(model: MapModel, s: MapSession, mode: ColorMode): RGB {
  switch (mode) {
    case "provider":
      return providerColor(s.provider);
    case "model":
      return modelColor(s.model, s.provider);
    case "source":
      return sourceColor(s.source);
    case "recency": {
      const [t0, t1] = model.timeRange;
      const t = s.updated_at ?? s.started_at ?? t0;
      return recencyColor(t1 > t0 ? (t - t0) / (t1 - t0) : 1);
    }
    default: {
      const idx = model.level0Index.get(s.topic_path?.[0] ?? -1);
      return idx === undefined ? UNKNOWN : topicColor(idx);
    }
  }
}

export function topicColorFor(model: MapModel, t: MapTopic): RGB {
  let cur: MapTopic | undefined = t;
  while (cur && cur.level > 0 && cur.parent_id != null) cur = model.topics.get(cur.parent_id);
  const idx = cur ? model.level0Index.get(cur.id) : undefined;
  return idx === undefined ? UNKNOWN : topicColor(idx);
}

/** Topic chain under a world point, coarse to fine, up to `maxLevel`. */
export function topicsAt(model: MapModel, x: number, y: number, maxLevel: number): MapTopic[] {
  const out: MapTopic[] = [];
  let parent: number | null = null;
  for (let L = 0; L <= maxLevel && L < model.levels.length; L++) {
    let best: MapTopic | null = null;
    let bestScore = Infinity;
    for (const t of model.levels[L]) {
      if (L > 0 && parent != null && t.parent_id !== parent) continue;
      const score = Math.hypot(t.x - x, t.y - y) / Math.max(t.radius, 0.01);
      if (score < bestScore) {
        bestScore = score;
        best = t;
      }
    }
    if (!best || bestScore > 1.25) break;
    out.push(best);
    parent = best.id;
  }
  return out;
}

export function topicPathOf(model: MapModel, s: MapSession): MapTopic[] {
  return (s.topic_path ?? []).map((id) => model.topics.get(id)).filter((t): t is MapTopic => !!t);
}
