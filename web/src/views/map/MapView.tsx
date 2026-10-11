import { memo, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import DeckGL, { type DeckGLRef } from "@deck.gl/react";
import { LinearInterpolator, OrthographicView, type PickingInfo } from "@deck.gl/core";
import { api, type MapData, type MapSession, type MapTopic, type Segment, type SegmentData, type Subtopic } from "../../api";
import { useStatus } from "../../lib/status";
import type { RGB } from "../../lib/colors";
import { fmtCompact, fmtDate, sourceLabel, titleOf } from "../../lib/format";
import { IconChevron, IconFit, IconMinus, IconPlus } from "../../components/icons";
import { TopicOutline } from "./TopicOutline";
import { useStored } from "../../lib/hooks";
import {
  bandOpacity,
  buildModel,
  buildSegModel,
  currentLevel,
  sessionColor,
  topicPathOf,
  topicsAt,
  withSegments,
  type ColorMode,
  type MapEdge,
  type MapModel,
  type SegModel,
} from "./model";
import { buildLayers, TOPIC_STYLE } from "./layers";
import { Occupancy, place, placeWithAlternatives, shift, textBox } from "./placement";
import { MapSearch } from "./MapSearch";
import { FilterBar, type Filters } from "./FilterBar";
import { Legend } from "./Legend";
import { SidePanel } from "./SidePanel";
import { navigate, sessionHref } from "../../lib/router";

interface ViewState {
  target: [number, number];
  zoom: number;
  minZoom?: number;
  maxZoom?: number;
  transitionDuration?: number;
  transitionInterpolator?: LinearInterpolator;
  transitionEasing?: (t: number) => number;
}

type AxisZoom = { zoomX?: number; zoomY?: number };

/** The map uses one zoom for both axes. Drop the per-axis zoom the controller writes, which
 * would otherwise override `zoom` and freeze the zoom buttons and fly-to animations. */
function uniform(v: ViewState & AxisZoom): ViewState {
  const { zoomX, zoomY, ...rest } = v;
  const zoom = typeof rest.zoom === "number" ? rest.zoom : (zoomX ?? zoomY ?? 0);
  return { ...rest, zoom };
}

// Survive tab switches without refetching.
let cache: { map: MapData; seg: SegmentData | null } | null = null;
// Which state of the map (status `built_at|sessions`) the cache holds.
let cacheKey: string | null = null;
let savedView: ViewState | null = null;

const VIEW = new OrthographicView({ id: "map", controller: true });
const PREFERRED = ["sessions", "segments"];
/** Hard cap on topic labels on screen at once. */
const MAX_TOPIC_LABELS = 14;
/** Label positions tried in order, as fractions of the label's own width/height. */
const LABEL_ALTS: [number, number][] = [
  [0, 0],
  [0, -0.75],
  [0, 0.75],
  [0.6, 0],
  [-0.6, 0],
  [0.45, -0.7],
  [-0.45, -0.7],
  [0.45, 0.7],
  [-0.45, 0.7],
  [0, -1.25],
  [0, 1.25],
  [0.9, 0],
  [-0.9, 0],
];
/** Width reserved for the left panel when framing the whole map. */
const LEFT_PANEL_PX = 360;
const INTERP = new LinearInterpolator({ transitionProps: ["target", "zoom"] });
const ease = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2);

/** Whole map framed in the area right of the left panel. */
function fitView(model: MapModel, size: { width: number; height: number }): { target: [number, number]; zoom: number } {
  const [bx0, by0, bx1, by1] = model.data.bounds ?? [0, 0, 1000, 1000];
  const free = Math.max(400, size.width - LEFT_PANEL_PX);
  const zoom = Math.log2(Math.min(free / ((bx1 - bx0) * 1.06), size.height / ((by1 - by0) * 1.1)));
  const shiftX = LEFT_PANEL_PX / 2 / 2 ** zoom;
  return { target: [model.center[0] - shiftX, model.center[1]], zoom };
}

async function fontsReady() {
  try {
    await Promise.all([
      document.fonts.load("650 32px 'Atkinson Hyperlegible Next Variable'"),
      document.fonts.load("600 32px 'Atkinson Hyperlegible Next Variable'"),
      document.fonts.load("500 32px 'Atkinson Hyperlegible Next Variable'"),
    ]);
  } catch {
    /* fall back to system fonts */
  }
}

type HoverInfo = { x: number; y: number; session?: MapSession; segment?: Segment; topic?: MapTopic };

const Tooltip = memo(function Tooltip({ info, model, width, height }: { info: HoverInfo | null; model: MapModel; width: number; height: number }) {
  if (!info) return null;
  // Flip to the other side of the cursor near the right and bottom edges.
  const style: CSSProperties = {
    ...(info.x > width - 360 ? { right: width - info.x + 14 } : { left: info.x + 14 }),
    ...(info.y > height - 240 ? { bottom: height - info.y + 14 } : { top: info.y + 14 }),
  };
  if (info.topic) {
    const t = info.topic;
    const parent = t.parent_id != null ? model.topics.get(t.parent_id) : undefined;
    return (
      <div className="map-tip" style={style}>
        <div className="tip-eyebrow">{parent ? `Part of ${parent.label}` : "Broad topic"}</div>
        <div className="tip-title">{t.label}</div>
        <div className="tip-sub">
          {t.size} session{t.size === 1 ? "" : "s"}
          {t.keywords?.length ? ` · ${t.keywords.slice(0, 5).join(", ")}` : ""}
        </div>
        <div className="tip-hint">Click to zoom into this topic</div>
      </div>
    );
  }
  if (info.segment) {
    const s = model.byId.get(info.segment.session_id);
    return (
      <div className="map-tip" style={style}>
        <div className="tip-eyebrow">Turn {info.segment.idx + 1}</div>
        <div className="tip-title">{info.segment.label || "Untitled turn"}</div>
        {s && <div className="tip-sub">{titleOf(s)}</div>}
        <div className="tip-hint">Click to read this turn</div>
      </div>
    );
  }
  const s = info.session!;
  const path = topicPathOf(model, s);
  return (
    <div className="map-tip" style={style}>
      {path.length > 0 && <div className="tip-eyebrow">{path.map((t) => t.label).join(" › ")}</div>}
      <div className="tip-title">{titleOf(s)}</div>
      <dl className="tip-facts">
        <dt>Harness</dt>
        <dd>{s.harness || sourceLabel(s.source)}</dd>
        {s.model && (
          <>
            <dt>Model</dt>
            <dd className="mono-sm">{s.model}</dd>
          </>
        )}
        {s.project && (
          <>
            <dt>Project</dt>
            <dd>{s.project.split("/").filter(Boolean).pop()}</dd>
          </>
        )}
        <dt>Date</dt>
        <dd>{fmtDate(s.started_at ?? s.updated_at)}</dd>
        <dt>Messages</dt>
        <dd>{fmtCompact(s.n_messages)}</dd>
      </dl>
    </div>
  );
});

export default function MapView() {
  const { status } = useStatus();
  const [data, setData] = useState<MapData | null>(cache?.map ?? null);
  const [segData, setSegData] = useState<SegmentData | null>(cache?.seg ?? null);
  const [error, setError] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);
  const deckRef = useRef<DeckGLRef>(null);
  const [size, setSize] = useState({ width: 1200, height: 800 });

  const [colorMode, setColorMode] = useStored<ColorMode>("map.color", "topic");
  const [showConnections, setShowConnections] = useStored<boolean>("map.connections", false);
  const [leftOpen, setLeftOpen] = useStored<boolean>("map.leftOpen", true);
  const [leftTab, setLeftTab] = useStored<"topics" | "filters">("map.leftTab", "topics");
  const overlayKey = `${leftOpen}|${leftTab}|${colorMode}`;
  const [filters, setFilters] = useState<Filters>({ source: new Set(), provider: new Set(), model: new Set() });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [highlightId, setHighlightId] = useState<string | null>(null);
  const [hover, setHover] = useState<HoverInfo | null>(null);
  const [viewState, setViewState] = useState<ViewState | null>(savedView);
  const [settled, setSettled] = useState<ViewState | null>(savedView);

  useEffect(() => {
    const el = containerRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setSize({ width: el.clientWidth, height: el.clientHeight }));
    ro.observe(el);
    setSize({ width: el.clientWidth, height: el.clientHeight });
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    let live = true;
    fontsReady().then(() => live && setReady(true));
    if (!cache) {
      api
        .map()
        .then((m) => {
          if (!live) return;
          cache = { map: m, seg: null };
          setData(m);
        })
        .catch((e: Error) => live && setError(e.message));
    }
    return () => {
      live = false;
    };
  }, []);

  // The map follows the index without a reload: sessions are placed as soon as they are
  // embedded and a rebuild replaces the topics. The camera, selection and filters stay put.
  const mapKey = status?.map ? `${status.map.built_at ?? 0}|${status.map.sessions}` : null;
  useEffect(() => {
    if (!mapKey || !data || mapKey === cacheKey) return;
    if (cacheKey === null) {
      cacheKey = mapKey; // first status since this map was fetched
      if (data.sessions.length) return;
    }
    cacheKey = mapKey;
    let live = true;
    Promise.all([api.map(), api.segments().catch(() => null)])
      .then(([m, sg]) => {
        if (!live) return;
        cache = { map: m, seg: sg };
        setData(m);
        if (sg) setSegData(sg);
      })
      .catch(() => {
        if (live) cacheKey = null; // try again on the next status
      });
    return () => {
      live = false;
    };
  }, [mapKey, data]);

  // Turns load in the background after the map is up.
  useEffect(() => {
    if (!data || segData || !data.sessions.length) return;
    let live = true;
    api
      .segments()
      .then((s) => {
        if (!live) return;
        if (cache) cache.seg = s;
        setSegData(s);
      })
      .catch(() => {
        /* the map works without turns */
      });
    return () => {
      live = false;
    };
  }, [data, segData]);

  const baseModel = useMemo(() => (data && data.sessions.length ? buildModel(data, size) : null), [data, size.width > 0 && size.height > 0]); // eslint-disable-line react-hooks/exhaustive-deps
  const seg = useMemo<SegModel | null>(() => (baseModel && segData ? buildSegModel(segData, baseModel) : null), [baseModel, segData]);
  const model = useMemo(() => (baseModel && seg ? withSegments(baseModel, seg) : baseModel), [baseModel, seg]);

  // Initial view: fit the whole map.
  useEffect(() => {
    if (model && !viewState) {
      const v = fitView(model, size);
      setViewState(v);
      setSettled(v);
    }
  }, [model, viewState]);

  useEffect(() => {
    if (viewState) savedView = { target: viewState.target, zoom: viewState.zoom };
  }, [viewState]);

  // A throttled copy of the view drives label placement (at most every 120 ms while moving).
  const lastSettle = useRef(0);
  useEffect(() => {
    if (!viewState) return;
    const wait = Math.max(0, 120 - (performance.now() - lastSettle.current));
    const t = setTimeout(() => {
      lastSettle.current = performance.now();
      setSettled(viewState);
    }, wait);
    return () => clearTimeout(t);
  }, [viewState]);

  const colors = useMemo<RGB[]>(() => (model ? model.sessions.map((s) => sessionColor(model, s, colorMode)) : []), [model, colorMode]);

  const filtering = filters.source.size + filters.provider.size + filters.model.size > 0;
  const match = useMemo(() => {
    if (!model) return new Uint8Array();
    const m = new Uint8Array(model.sessions.length);
    model.sessions.forEach((s, i) => {
      const ok =
        (!filters.source.size || filters.source.has(s.source)) &&
        (!filters.provider.size || filters.provider.has(s.provider ?? "unknown")) &&
        (!filters.model.size || filters.model.has(s.model ?? "unknown"));
      m[i] = ok ? 1 : 0;
    });
    return m;
  }, [model, filters]);
  const filterKey = useMemo(
    () => [...filters.source, "|", ...filters.provider, "|", ...filters.model].join(","),
    [filters],
  );

  const flyTo = useCallback(
    (x: number, y: number, zoom: number, duration = 900) => {
      if (!model) return;
      const z = Math.min(model.maxZoom, Math.max(model.minZoom, zoom));
      setViewState((v) => ({
        ...(v ? uniform(v) : { target: [x, y], zoom: z }),
        target: [x, y],
        zoom: z,
        transitionDuration: matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : duration,
        transitionInterpolator: INTERP,
        transitionEasing: ease,
      }));
    },
    [model],
  );

  const flyToTopic = useCallback(
    (t: MapTopic) => {
      flyTo(t.x, t.y, Math.log2((0.32 * Math.min(size.width, size.height)) / Math.max(t.radius, 0.5)));
    },
    [flyTo, size],
  );

  const flyToSession = useCallback(
    (id: string, select = true) => {
      const s = model?.byId.get(id);
      if (!s || !model) return;
      if (select) setSelectedId(id);
      const z = Math.max(viewState?.zoom ?? 0, model.zTitles + 1.2);
      flyTo(s.x, s.y, z);
    },
    [model, flyTo, viewState?.zoom],
  );

  const focusSessionIds = useMemo(() => new Set([selectedId, highlightId].filter(Boolean) as string[]), [selectedId, highlightId]);

  // Labels in view, resolved for overlap in screen space (see placement.ts).
  const { visibleSessions, visibleSegments, visibleSubtopics, visibleTopics, topicOffsets, inViewIds } = useMemo(() => {
    const empty = {
      visibleSessions: [] as MapSession[],
      visibleSegments: [] as Segment[],
      visibleSubtopics: [] as Subtopic[],
      visibleTopics: [] as MapTopic[][],
      topicOffsets: new Map<number, [number, number]>(),
      inViewIds: new Set<string>(),
    };
    if (!model || !settled) return empty;
    const z = settled.zoom;
    const scale = 2 ** z;
    const hw = size.width / 2 / scale,
      hh = size.height / 2 / scale;
    const [cx, cy] = settled.target;
    const x0 = cx - hw * 1.05,
      x1 = cx + hw * 1.05,
      y0 = cy - hh * 1.05,
      y1 = cy + hh * 1.05;
    const sx = (x: number) => (x - cx) * scale + size.width / 2;
    const sy = (y: number) => (y - cy) * scale + size.height / 2;
    const titlesOn = z >= model.zTitles - 0.1;
    const turnsOn = !!seg && z >= model.zSegments - 0.3;

    // Floating panels and the screen edges are obstacles: a label hidden under a panel or
    // cut off at the edge is a wasted slot.
    const occ = new Occupancy();
    const W = size.width,
      H = size.height;
    occ.add({ x0: -2000, x1: W + 2000, y0: -2000, y1: 4 });
    occ.add({ x0: -2000, x1: W + 2000, y0: H - 4, y1: H + 2000 });
    occ.add({ x0: -2000, x1: 4, y0: -2000, y1: H + 2000 });
    occ.add({ x0: W - 4, x1: W + 2000, y0: -2000, y1: H + 2000 });
    const host = containerRef.current;
    if (host) {
      const r0 = host.getBoundingClientRect();
      host.querySelectorAll<HTMLElement>("[data-obstacle]").forEach((el) => {
        const r = el.getBoundingClientRect();
        if (r.width && r.height) occ.add({ x0: r.left - r0.left - 6, x1: r.right - r0.left + 6, y0: r.top - r0.top - 6, y1: r.bottom - r0.top + 6 });
      });
    }

    // Topic labels: coarser levels first, then bigger topics; at most MAX_TOPIC_LABELS. A label
    // that does not fit centred on its topic may sit just above, below or beside it.
    const topicCands: { item: MapTopic; boxes: ReturnType<typeof textBox>[]; priority: number }[] = [];
    for (const b of model.bands) {
      if (bandOpacity(b, z) <= 0.05) continue;
      const st = TOPIC_STYLE[Math.min(b.level, 2)];
      for (const t of model.levels[b.level]) {
        if (t.same_as_parent) continue;
        const px = sx(t.x),
          py = sy(t.y);
        if (px < 20 || px > size.width - 20 || py < 20 || py > size.height - 20) continue;
        const box = textBox(t.label, st.size, st.charEm, st.maxWidth, px, py, "center", st.pad[0], st.pad[1] + 2);
        const w = box.x1 - box.x0,
          h = box.y1 - box.y0;
        topicCands.push({
          item: t,
          boxes: LABEL_ALTS.map(([ax, ay]) => shift(box, ax * w, ay * h)),
          priority: (model.bands.length - b.level) * 1e6 + t.size,
        });
      }
    }
    const visibleTopics: MapTopic[][] = model.levels.map(() => []);
    const topicOffsets = new Map<number, [number, number]>();
    for (const { item: t, alt } of placeWithAlternatives(topicCands, occ, MAX_TOPIC_LABELS)) {
      visibleTopics[t.level].push(t);
      const c = topicCands.find((x) => x.item === t)!;
      const b0 = c.boxes[0],
        bA = c.boxes[alt];
      topicOffsets.set(t.id, [bA.x0 - b0.x0, bA.y0 - b0.y0]);
    }

    const inView = model.grid.query(x0, y0, x1, y1, [], 6000);
    const inViewIds = new Set(inView.map((s) => s.id));
    if (!titlesOn && !turnsOn) return { ...empty, visibleTopics, topicOffsets, inViewIds };
    // Dots themselves stay uncovered.
    if (inView.length < 1500) for (const s of inView) occ.add({ x0: sx(s.x) - 4, x1: sx(s.x) + 4, y0: sy(s.y) - 4, y1: sy(s.y) + 4 });

    type Placed = { kind: "s" | "g" | "t"; obj: MapSession | Segment | Subtopic };
    const cands: { item: Placed; box: ReturnType<typeof textBox>; priority: number }[] = [];
    if (titlesOn) {
      for (const s of inView) {
        const focus = focusSessionIds.has(s.id);
        cands.push({
          item: { kind: "s", obj: s },
          box: textBox((s.title || "Untitled").slice(0, 70), 12, 0.6, 14, sx(s.x), sy(s.y) + 10, "top"),
          priority: focus ? 1e6 : 2000 + Math.log2(1 + s.n_messages) * 100,
        });
      }
    }
    if (turnsOn && seg) {
      for (const id of inViewIds)
        for (const st of seg.subBySession.get(id) ?? [])
          cands.push({ item: { kind: "t", obj: st }, box: textBox(st.label, 12.5, 0.6, 14, sx(st.x), sy(st.y), "center"), priority: 5000 + st.size });
      if (z >= model.zSegmentLabels - 0.5)
        for (const g of seg.grid.query(x0, y0, x1, y1, [], 3000))
          cands.push({ item: { kind: "g", obj: g }, box: textBox(g.label, 11, 0.58, 16, sx(g.x), sy(g.y) + 9, "top"), priority: 1000 - g.idx });
    }
    const kept = place(cands, occ, 90);
    return {
      visibleSessions: kept.filter((c) => c.kind === "s").map((c) => c.obj as MapSession),
      visibleSegments: kept.filter((c) => c.kind === "g").map((c) => c.obj as Segment),
      visibleSubtopics: kept.filter((c) => c.kind === "t").map((c) => c.obj as Subtopic),
      visibleTopics,
      topicOffsets,
      inViewIds,
    };
  }, [model, seg, settled, size, focusSessionIds, overlayKey]);

  // Similarity links only near the viewport, and only when switched on.
  const similarEdges = useMemo(() => {
    if (!model || !showConnections) return [];
    return model.similar.filter((e) => inViewIds.has(e.src.id) || inViewIds.has(e.dst.id)).slice(0, 2500);
  }, [model, showConnections, inViewIds]);
  const hoverSessionId = hover?.session?.id ?? null;
  const focusEdges = useMemo(() => {
    if (!model) return [];
    const out: MapEdge[] = [];
    for (const id of new Set([selectedId, hoverSessionId])) if (id) out.push(...(model.edgesBySession.get(id) ?? []));
    return out;
  }, [model, selectedId, hoverSessionId]);

  const layers = useMemo(() => {
    if (!model || !viewState || !ready) return [];
    return buildLayers({
      model,
      seg,
      zoom: viewState.zoom,
      colors,
      match,
      filtering,
      colorKey: colorMode,
      filterKey,
      selectedId,
      highlightId,
      hoverId: hoverSessionId,
      visibleSessions,
      visibleSegments,
      visibleSubtopics,
      visibleTopics,
      topicOffsets,
      focusSessionIds,
      similarEdges,
      focusEdges,
    });
  }, [model, seg, viewState, ready, colors, match, filtering, colorMode, filterKey, selectedId, highlightId, hoverSessionId, visibleSessions, visibleSegments, visibleSubtopics, visibleTopics, topicOffsets, focusSessionIds, similarEdges, focusEdges]);

  const crumbs = useMemo(() => {
    if (!model || !settled || settled.zoom < model.fitZoom + 0.7) return [];
    return topicsAt(model, settled.target[0], settled.target[1], currentLevel(model, settled.zoom));
  }, [model, settled]);

  // Labels (with their collision boxes) sit above the dots; dots and turns under the cursor win.
  const resolvePick = useCallback((info: PickingInfo): PickingInfo => {
    const id = info.layer?.id ?? "";
    if (!info.object || PREFERRED.includes(id)) return info;
    const p = deckRef.current?.pickObject({ x: info.x, y: info.y, radius: 3, layerIds: PREFERRED });
    return p?.object ? p : info;
  }, []);

  const onHover = useCallback(
    (raw: PickingInfo) => {
      const info = resolvePick(raw);
      const id = info.layer?.id ?? "";
      if (!info.object) setHover(null);
      else if (id === "sessions" || id === "session-labels") setHover({ x: info.x, y: info.y, session: info.object as MapSession });
      else if (id === "segments" || id === "segment-labels") setHover({ x: info.x, y: info.y, segment: info.object as Segment });
      else if (id.startsWith("topic-labels")) setHover({ x: info.x, y: info.y, topic: info.object as MapTopic });
      else setHover(null);
    },
    [resolvePick],
  );

  const onClick = useCallback(
    (raw: PickingInfo) => {
      const info = resolvePick(raw);
      const id = info.layer?.id ?? "";
      setHover(null);
      if (!info.object) {
        setSelectedId(null);
        return;
      }
      if (id === "sessions" || id === "session-labels") setSelectedId((info.object as MapSession).id);
      else if (id === "segments" || id === "segment-labels") {
        const g = info.object as Segment;
        navigate(sessionHref(g.session_id, { seq: g.first_seq }));
      } else if (id.startsWith("topic-labels")) flyToTopic(info.object as MapTopic);
    },
    [resolvePick, flyToTopic],
  );

  const zoomBy = (d: number) => viewState && flyTo(viewState.target[0], viewState.target[1], viewState.zoom + d, 350);

  if (error)
    return (
      <div className="map-empty">
        <div className="empty-card">
          <h2>Could not load the map</h2>
          <p>{error}</p>
        </div>
      </div>
    );

  if (data && !data.sessions.length)
    return (
      <div className="map-empty">
        <div className="empty-card">
          <h2>The map has not been built yet</h2>
          <p>
            Sessions are still being embedded
            {status ? ` (${fmtCompact(status.totals.embedded)} of ${fmtCompact(status.totals.segments)} turns so far)` : ""}. The map appears here
            once it is built; the top bar will offer a reload when it is ready.
          </p>
          <p>
            Meanwhile you can <a href="#/browse">browse sessions</a> or <a href="#/search">search them</a>.
          </p>
        </div>
      </div>
    );

  return (
    <div className={`map-view${selectedId ? " has-panel" : ""}`} ref={containerRef}>
      {model && viewState && (
        <DeckGL
          ref={deckRef}
          views={VIEW}
          viewState={{ ...viewState, minZoom: model.minZoom, maxZoom: model.maxZoom }}
          onViewStateChange={({ viewState: v }) => setViewState(uniform(v as ViewState & AxisZoom))}
          controller={{ scrollZoom: { speed: 0.01, smooth: true }, inertia: 300, doubleClickZoom: true }}
          layers={layers}
          onHover={onHover}
          onClick={onClick}
          getCursor={({ isDragging, isHovering }) => (isDragging ? "grabbing" : isHovering ? "pointer" : "grab")}
          useDevicePixels={true}
          style={{ background: "transparent" }}
        />
      )}
      {!model && <div className="view-loading">Charting {status ? fmtCompact(status.map.sessions) : ""} sessions…</div>}

      {model && (
        <>
          <div className="map-top-left">
            <div data-obstacle>
              <MapSearch model={model} onHighlight={setHighlightId} onPick={(id) => flyToSession(id)} />
            </div>
            <div className={`left-card glass${leftOpen ? "" : " closed"}`} data-obstacle>
              <div className="left-tabs" role="tablist">
                <button role="tab" aria-selected={leftOpen && leftTab === "topics"} onClick={() => { setLeftTab("topics"); setLeftOpen(true); }}>
                  Topics <span>{model.levels[0]?.length ?? 0}</span>
                </button>
                <button role="tab" aria-selected={leftOpen && leftTab === "filters"} onClick={() => { setLeftTab("filters"); setLeftOpen(true); }}>
                  Filters {filtering && <span>{filters.source.size + filters.provider.size + filters.model.size}</span>}
                </button>
                <button className="icon-btn left-collapse" onClick={() => setLeftOpen(!leftOpen)} aria-label={leftOpen ? "Collapse panel" : "Expand panel"}>
                  <IconChevron size={12} className={`chev ${leftOpen ? "up" : "down"}`} />
                </button>
              </div>
              {leftOpen &&
                (leftTab === "topics" ? (
                  <TopicOutline model={model} current={crumbs} onTopic={flyToTopic} />
                ) : (
                  <FilterBar filters={filters} setFilters={setFilters} model={model} />
                ))}
            </div>
          </div>
          {data?.stale && (
            <div className="map-stale" role="status" data-obstacle>
              Embedding settings changed. This map still shows the previous settings and is rebuilt once
              everything is re-embedded.
            </div>
          )}
          <nav className="map-crumbs" aria-label="Topic under the centre of the map" data-obstacle>
            {crumbs.length === 0 ? (
              <span className="crumb-l0 dim">All topics</span>
            ) : (
              // Broad topic and the finest one under the centre; the middle is in the Topics list.
              (crumbs.length > 2 ? [crumbs[0], null, crumbs[crumbs.length - 1]] : crumbs).map((t, i) =>
                t ? (
                  <button key={t.id} className={i === 0 ? "crumb-l0" : "crumb-ln"} onClick={() => flyToTopic(t)} title={t.label}>
                    {t.label}
                  </button>
                ) : (
                  <span key="gap" className="crumb-gap" title={crumbs.slice(1, -1).map((c) => c.label).join(" › ")}>
                    …
                  </span>
                ),
              )
            )}
          </nav>
          <Legend
            model={model}
            mode={colorMode}
            setMode={setColorMode}
            colors={colors}
            showConnections={showConnections}
            setShowConnections={setShowConnections}
          />
          <div className="map-zoom" role="group" aria-label="Zoom" data-obstacle>
            <button onClick={() => zoomBy(1)} aria-label="Zoom in">
              <IconPlus size={14} />
            </button>
            <button onClick={() => zoomBy(-1)} aria-label="Zoom out">
              <IconMinus size={14} />
            </button>
            <button
              onClick={() => {
                const v = fitView(model, size);
                flyTo(v.target[0], v.target[1], v.zoom);
              }}
              aria-label="Show the whole map"
            >
              <IconFit size={14} />
            </button>
          </div>
          <div className="map-stats" aria-hidden="true" data-obstacle>
            {fmtCompact(model.sessions.length)} sessions · {model.levels.length} topic levels
            {seg ? ` · ${fmtCompact(seg.segments.length)} turns` : ""}
            {filtering && ` · ${match.reduce((a, b) => a + b, 0)} match`}
          </div>
          {selectedId && model.byId.get(selectedId) && (
            <SidePanel
              key={selectedId}
              session={model.byId.get(selectedId)!}
              model={model}
              seg={seg}
              onClose={() => setSelectedId(null)}
              onTopic={flyToTopic}
              onFocus={() => flyToSession(selectedId, false)}
              onZoomTurns={() => {
                const s = model.byId.get(selectedId)!;
                flyTo(s.x, s.y, model.zSegmentLabels + 0.6);
              }}
            />
          )}
          <Tooltip info={hover} model={model} width={size.width} height={size.height} />
        </>
      )}
    </div>
  );
}
