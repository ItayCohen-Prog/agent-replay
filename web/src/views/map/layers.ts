import type { Layer } from "@deck.gl/core";
import { IconLayer, LineLayer, PathLayer, ScatterplotLayer, TextLayer } from "@deck.gl/layers";
import type { MapSession, MapTopic, Segment, Subtopic } from "../../api";
import type { RGB } from "../../lib/colors";
import { bandOpacity, currentLevel, smooth, topicColorFor, type MapEdge, type MapModel, type SegModel } from "./model";

const ADDITIVE = {
  blend: true,
  blendColorOperation: "add",
  blendColorSrcFactor: "src-alpha",
  blendColorDstFactor: "one",
  blendAlphaOperation: "add",
  blendAlphaSrcFactor: "one",
  blendAlphaDstFactor: "one-minus-src-alpha",
  depthCompare: "always",
  depthWriteEnabled: false,
} as const;

const OVER = { depthCompare: "always", depthWriteEnabled: false } as const;

const SANS = "'Atkinson Hyperlegible Next Variable', system-ui, sans-serif";
const FONT = { sdf: true, fontSize: 64, buffer: 10, radius: 20, cutoff: 0.22, smoothing: 0.1 };
const BONE: RGB = [240, 237, 230];

/**
 * Topic label typography per level (index 2 = all deeper levels). `charEm`, `maxWidth` and
 * `pad` also feed the screen-space placement so its boxes match what is drawn.
 */
export const TOPIC_STYLE = [
  { size: 18, weight: 600, charEm: 0.6, maxWidth: 11, pad: [9, 5] as [number, number] },
  { size: 15, weight: 500, charEm: 0.58, maxWidth: 12, pad: [8, 4] as [number, number] },
  { size: 13, weight: 500, charEm: 0.57, maxWidth: 13, pad: [7, 3] as [number, number] },
];
const INK: [number, number, number, number] = [4, 5, 9, 255];

function glowAtlas(falloff: number): string {
  const c = document.createElement("canvas");
  c.width = c.height = 128;
  const g = c.getContext("2d")!;
  const img = g.createImageData(128, 128);
  for (let y = 0; y < 128; y++)
    for (let x = 0; x < 128; x++) {
      const d = Math.hypot(x - 63.5, y - 63.5) / 64;
      const a = d >= 1 ? 0 : Math.exp(-d * d * falloff) * (1 - d * d);
      const i = (y * 128 + x) * 4;
      img.data[i] = img.data[i + 1] = img.data[i + 2] = 255;
      img.data[i + 3] = Math.round(a * 255);
    }
  g.putImageData(img, 0, 0);
  return c.toDataURL();
}

let atlases: { halo: string; glow: string } | null = null;
const MAPPING = { g: { x: 0, y: 0, width: 128, height: 128, mask: true } };

export interface LayerState {
  model: MapModel;
  seg: SegModel | null;
  zoom: number;
  colors: RGB[];
  /** Per-session 0..1 match against active filters. */
  match: Uint8Array;
  filtering: boolean;
  colorKey: string;
  filterKey: string;
  selectedId: string | null;
  highlightId: string | null;
  hoverId: string | null;
  visibleSessions: MapSession[];
  visibleSegments: Segment[];
  visibleSubtopics: Subtopic[];
  /** Topic labels per level that survived placement. */
  visibleTopics: MapTopic[][];
  /** Pixel offsets for topic labels nudged off their anchor by placement. */
  topicOffsets: Map<number, [number, number]>;
  focusSessionIds: Set<string>;
  /** "similar" links near the viewport, drawn only when connections are switched on. */
  similarEdges: MapEdge[];
  /** Every link touching the selected or hovered session. */
  focusEdges: MapEdge[];
}

export function buildLayers(st: LayerState): Layer[] {
  atlases ??= { halo: glowAtlas(3.4), glow: glowAtlas(5.5) };
  const { model, zoom } = st;
  const level = currentLevel(model, zoom);
  const layers: Layer[] = [];
  const idx = new Map<string, number>();
  model.sessions.forEach((s, i) => idx.set(s.id, i));
  const colorOf = (s: MapSession) => st.colors[idx.get(s.id) ?? 0] ?? BONE;
  const matchOf = (s: MapSession) => st.match[idx.get(s.id) ?? 0] === 1;

  // Nebula halos: the current level, plus the broad level faintly behind it.
  const haloLevels = level > 0 ? [0, level] : [0];
  for (const L of haloLevels) {
    const data = model.levels[L] ?? [];
    // Fade a level's nebulae once they are much larger than the screen.
    const onScreen = (model.bands[L]?.medianRadius ?? 1) * 2 ** zoom;
    const fade = 1 - smooth((onScreen - 500) / 900);
    if (fade <= 0.02) continue;
    const base = Math.round((L === level ? (L >= 2 ? 22 : 28) : 9) * fade);
    layers.push(
      new IconLayer<MapTopic>({
        id: `halo-${L}`,
        data,
        iconAtlas: atlases.halo,
        iconMapping: MAPPING,
        getIcon: () => "g",
        getPosition: (t) => [t.x, t.y],
        getSize: (t) => t.radius * 2.7,
        sizeUnits: "common",
        getColor: (t) => [...topicColorFor(model, t), base] as [number, number, number, number],
        parameters: ADDITIVE,
        pickable: false,
        updateTriggers: { getColor: [base, st.colorKey] },
        transitions: { getColor: 400 },
      }),
    );
  }

  // Links. Parent → child filaments are thin and only appear from mid zoom; similarity links
  // are off unless switched on; links of the selected/hovered session always show.
  const linkT = smooth((zoom - (model.fitZoom + 1.1)) / 1.2) * (1 - 0.5 * smooth((zoom - model.zTitles) / 2.5));
  const edgeColor = (e: MapEdge, a: number): [number, number, number, number] => {
    const c = colorOf(e.src);
    const dim = st.filtering && !(matchOf(e.src) || matchOf(e.dst));
    return [c[0], c[1], c[2], dim ? a * 0.15 : a];
  };
  if (st.similarEdges.length)
    layers.push(
      new PathLayer<MapEdge>({
        id: "similar-edges",
        data: st.similarEdges,
        getPath: (e) => e.path,
        getColor: (e) => edgeColor(e, 22),
        getWidth: 0.6,
        widthUnits: "pixels",
        parameters: ADDITIVE,
        updateTriggers: { getColor: [st.colorKey, st.filterKey] },
      }),
    );
  if (model.links.length && linkT > 0.01)
    layers.push(
      new PathLayer<MapEdge>({
        id: "links",
        data: model.links,
        getPath: (e) => e.path,
        getColor: (e) => edgeColor(e, 38),
        getWidth: 0.7,
        widthUnits: "pixels",
        opacity: linkT,
        parameters: ADDITIVE,
        updateTriggers: { getColor: [st.colorKey, st.filterKey] },
      }),
    );
  if (st.focusEdges.length)
    layers.push(
      new PathLayer<MapEdge>({
        id: "focus-edges",
        data: st.focusEdges,
        getPath: (e) => e.path,
        getColor: (e) => edgeColor(e, e.kind === "similar" ? 110 : 190),
        getWidth: (e) => (e.kind === "similar" ? 1 : 1.6),
        widthUnits: "pixels",
        parameters: ADDITIVE,
        updateTriggers: { getColor: [st.colorKey, st.filterKey] },
      }),
    );

  // Turn spokes and dots, only when zoomed into sessions.
  const segT = st.seg ? smooth((zoom - (model.zSegments - 0.8)) / 0.8) : 0;
  if (st.seg && segT > 0) {
    layers.push(
      new LineLayer<SegModel["spokes"][number]>({
        id: "spokes",
        data: st.seg.spokes,
        getSourcePosition: (d) => d.from,
        getTargetPosition: (d) => d.to,
        getColor: (d) => {
          const c = colorOf(d.session);
          return [c[0], c[1], c[2], st.filtering && !matchOf(d.session) ? 10 : 46];
        },
        getWidth: 0.8,
        widthUnits: "pixels",
        opacity: segT,
        parameters: ADDITIVE,
        updateTriggers: { getColor: [st.colorKey, st.filterKey] },
      }),
      new ScatterplotLayer<Segment>({
        id: "segments",
        data: st.seg.segments,
        getPosition: (g) => [g.x, g.y],
        getRadius: Math.max(0.05, st.seg.medianDisc * 0.06),
        radiusUnits: "common",
        radiusMinPixels: 1.4,
        radiusMaxPixels: 3.6,
        getFillColor: (g) => {
          const s = model.byId.get(g.session_id);
          const c = s ? colorOf(s) : BONE;
          const dim = st.filtering && s && !matchOf(s);
          return [Math.min(255, c[0] + 60), Math.min(255, c[1] + 60), Math.min(255, c[2] + 60), dim ? 40 : 210];
        },
        opacity: segT,
        pickable: true,
        autoHighlight: true,
        highlightColor: [255, 255, 255, 255],
        parameters: OVER,
        updateTriggers: { getFillColor: [st.colorKey, st.filterKey] },
      }),
    );
  }

  // Session dots: soft additive glow + crisp core.
  const dotScale = Math.min(2.5, Math.max(0.6, 0.62 * 2 ** ((zoom - model.fitZoom) * 0.34)));
  layers.push(
    new IconLayer<MapSession>({
      id: "session-glow",
      data: model.sessions,
      iconAtlas: atlases.glow,
      iconMapping: MAPPING,
      getIcon: () => "g",
      getPosition: (s) => [s.x, s.y],
      getSize: (_s, { index }) => model.radiusOf[index] * 6,
      sizeScale: dotScale,
      sizeUnits: "pixels",
      getColor: (_s, { index }) => {
        const c = st.colors[index] ?? BONE;
        return [c[0], c[1], c[2], st.filtering && !st.match[index] ? 6 : 60];
      },
      parameters: ADDITIVE,
      updateTriggers: { getColor: [st.colorKey, st.filterKey] },
    }),
    new ScatterplotLayer<MapSession>({
      id: "sessions",
      data: model.sessions,
      getPosition: (s) => [s.x, s.y],
      getRadius: (_s, { index }) => model.radiusOf[index],
      radiusScale: dotScale,
      radiusUnits: "pixels",
      getFillColor: (_s, { index }) => {
        const c = st.colors[index] ?? BONE;
        if (st.filtering && !st.match[index]) return [c[0] * 0.5, c[1] * 0.5, c[2] * 0.5, 50];
        // Lift the centre toward white for a luminous core.
        return [c[0] * 0.75 + 64, c[1] * 0.75 + 64, c[2] * 0.75 + 64, 255];
      },
      stroked: false,
      pickable: true,
      autoHighlight: true,
      highlightColor: [255, 255, 255, 200],
      parameters: OVER,
      updateTriggers: { getFillColor: [st.colorKey, st.filterKey] },
    }),
  );

  // Rings: selection, hover from the search list.
  const ringIds = [st.selectedId, st.highlightId].filter(Boolean) as string[];
  const rings = ringIds.map((id) => model.byId.get(id)).filter((s): s is MapSession => !!s);
  if (rings.length)
    layers.push(
      new ScatterplotLayer<MapSession>({
        id: "rings",
        data: rings,
        getPosition: (s) => [s.x, s.y],
        getRadius: (s) => (s.id === st.selectedId ? 11 : 15),
        radiusUnits: "pixels",
        stroked: true,
        filled: false,
        getLineColor: (s) => (s.id === st.selectedId ? [255, 255, 255, 230] : [168, 184, 255, 255]),
        getLineWidth: 1.5,
        lineWidthUnits: "pixels",
        parameters: OVER,
        updateTriggers: { getRadius: [st.selectedId], getLineColor: [st.selectedId] },
      }),
    );

  // Every label arrives already de-overlapped (placement.ts); a heavy dark outline keeps
  // text legible over dots and filaments.
  const labelCommon = {
    fontSettings: FONT,
    sizeUnits: "pixels" as const,
    outlineWidth: 0.4,
    outlineColor: INK,
    billboard: true,
    characterSet: "auto" as const,
    fontFamily: SANS,
    parameters: OVER,
  };

  // Turn labels and session sub-topic labels.
  if (st.seg && zoom >= model.zSegments - 0.2 && st.visibleSubtopics.length) {
    layers.push(
      new TextLayer<Subtopic>({
        ...labelCommon,
        id: "subtopic-labels",
        data: st.visibleSubtopics,
        getText: (d) => d.label,
        getPosition: (d) => [d.x, d.y],
        getSize: 12.5,
        getColor: (d) => {
          const s = model.byId.get(d.session_id);
          const c = s ? colorOf(s) : BONE;
          return [Math.min(255, c[0] + 50), Math.min(255, c[1] + 50), Math.min(255, c[2] + 50), 245];
        },
        fontWeight: 600,
        maxWidth: 14,
        opacity: smooth((zoom - model.zSegments + 0.2) / 0.6),
      }),
    );
  }
  if (st.seg && zoom >= model.zSegmentLabels - 0.4 && st.visibleSegments.length) {
    layers.push(
      new TextLayer<Segment>({
        ...labelCommon,
        id: "segment-labels",
        data: st.visibleSegments,
        getText: (d) => d.label,
        getPosition: (d) => [d.x, d.y],
        getSize: 11,
        getColor: [196, 199, 212, 240],
        getPixelOffset: [0, 9],
        getAlignmentBaseline: "top",
        fontWeight: 500,
        maxWidth: 16,
        opacity: smooth((zoom - model.zSegmentLabels + 0.4) / 0.6),
        pickable: true,
      }),
    );
  }

  // Session titles at high zoom.
  const titleT = smooth((zoom - model.zTitles) / 0.7);
  if (titleT > 0 && st.visibleSessions.length) {
    layers.push(
      new TextLayer<MapSession>({
        ...labelCommon,
        id: "session-labels",
        data: st.visibleSessions,
        getText: (s) => (s.title || "Untitled").slice(0, 70),
        getPosition: (s) => [s.x, s.y],
        getSize: 12,
        getPixelOffset: [0, 10],
        getAlignmentBaseline: "top",
        getColor: (s) => (st.focusSessionIds.has(s.id) ? [255, 255, 255, 255] : [222, 224, 234, 245]),
        fontWeight: 600,
        maxWidth: 14,
        opacity: titleT,
        pickable: true,
        updateTriggers: { getColor: [st.selectedId, st.highlightId] },
      }),
    );
  }

  // Topic labels: one layer per level, on a dark pill tinted by the topic colour. Size and
  // weight encode the level. Overlap is resolved beforehand by placement.ts (deck.gl's
  // CollisionFilterExtension only tests the anchor pixel, which hides nudged labels).
  model.bands.forEach((b) => {
    const op = bandOpacity(b, zoom);
    if (op <= 0.01) return;
    const L = b.level;
    const data = st.visibleTopics[L] ?? [];
    if (!data.length) return;
    const ts = TOPIC_STYLE[Math.min(L, 2)];
    layers.push(
      new TextLayer<MapTopic>({
        ...labelCommon,
        id: `topic-labels-${L}`,
        data,
        getText: (t) => t.label,
        getPosition: (t) => [t.x, t.y],
        getSize: ts.size,
        getColor: (t) => (L === 0 ? [...BONE, 255] : [...lift(topicColorFor(model, t), 0.72), 255]),
        fontWeight: ts.weight,
        maxWidth: ts.maxWidth,
        lineHeight: 1.15,
        getPixelOffset: (t) => st.topicOffsets.get(t.id) ?? [0, 0],
        // The pill gives the contrast; a light outline keeps glyph edges crisp.
        outlineWidth: 0.12,
        background: true,
        getBackgroundColor: [8, 10, 17, L === 0 ? 215 : 200],
        getBorderColor: (t) => [...topicColorFor(model, t), L === 0 ? 120 : 80],
        getBorderWidth: 1,
        backgroundPadding: ts.pad,
        backgroundBorderRadius: L === 0 ? 8 : 6,
        opacity: op,
        pickable: true,
        updateTriggers: { getColor: [st.colorKey], getBorderColor: [st.colorKey], getPixelOffset: [st.topicOffsets] },
      }),
    );
  });

  return layers;
}

function lift(c: RGB, k: number): RGB {
  return [c[0] + (255 - c[0]) * k, c[1] + (255 - c[1]) * k, c[2] + (255 - c[2]) * k].map(Math.round) as RGB;
}
