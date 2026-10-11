import { memo, useMemo, useState } from "react";
import { css, recencyColor, type RGB } from "../../lib/colors";
import { fmtDate, providerLabel, sourceLabel } from "../../lib/format";
import type { ColorMode, MapModel } from "./model";

const MODES: { id: ColorMode; label: string }[] = [
  { id: "topic", label: "Topic" },
  { id: "provider", label: "Provider" },
  { id: "model", label: "Model" },
  { id: "source", label: "Source" },
  { id: "recency", label: "Recency" },
];

export const Legend = memo(function Legend({
  model,
  mode,
  setMode,
  colors,
  showConnections,
  setShowConnections,
}: {
  model: MapModel;
  mode: ColorMode;
  setMode: (m: ColorMode) => void;
  colors: RGB[];
  showConnections: boolean;
  setShowConnections: (v: boolean) => void;
}) {
  const [expanded, setExpanded] = useState(false);

  const entries = useMemo(() => {
    // In topic mode the Topics outline is the legend.
    if (mode === "topic" || mode === "recency") return [];
    const keyOf = (s: MapModel["sessions"][number]) =>
      mode === "provider" ? (s.provider ?? "unknown") : mode === "model" ? (s.model ?? "unknown") : s.source;
    const m = new Map<string, { n: number; color: RGB }>();
    model.sessions.forEach((s, i) => {
      const k = keyOf(s);
      const e = m.get(k);
      if (e) e.n++;
      else m.set(k, { n: 1, color: colors[i] });
    });
    return [...m.entries()]
      .sort((a, b) => b[1].n - a[1].n)
      .map(([k, v]) => ({
        key: k,
        label: mode === "provider" ? providerLabel(k === "unknown" ? null : k) : mode === "source" ? sourceLabel(k) : k,
        color: v.color,
        n: v.n,
      }));
  }, [model, mode, colors]);

  const shown = expanded ? entries : entries.slice(0, 8);

  return (
    <div className="map-legend glass" data-obstacle>
      <div className="segmented small" role="radiogroup" aria-label="Colour sessions by">
        {MODES.map((m) => (
          <button key={m.id} role="radio" aria-checked={mode === m.id} onClick={() => setMode(m.id)}>
            {m.label}
          </button>
        ))}
      </div>
      {mode === "topic" ? (
        <p className="legend-note">Colour shows the broad topic. The Topics list names every region.</p>
      ) : mode === "recency" ? (
        <div className="legend-ramp">
          <div
            className="ramp"
            style={{
              background: `linear-gradient(90deg, ${[0, 0.25, 0.5, 0.75, 1].map((t) => css(recencyColor(t))).join(",")})`,
            }}
          />
          <div className="ramp-labels">
            <span>{fmtDate(model.timeRange[0])}</span>
            <span>{fmtDate(model.timeRange[1])}</span>
          </div>
        </div>
      ) : (
        <ul className={`legend-list ${mode === "model" ? "mono-list" : ""}`}>
          {shown.map((e) => (
            <li key={e.key}>
              <span className="legend-item">
                <i style={{ background: css(e.color), boxShadow: `0 0 8px ${css(e.color, 0.7)}` }} />
                <span>{e.label}</span>
                <em>{e.n}</em>
              </span>
            </li>
          ))}
          {entries.length > 8 && (
            <li>
              <button className="link-btn" onClick={() => setExpanded((v) => !v)}>
                {expanded ? "Show fewer" : `Show all ${entries.length}`}
              </button>
            </li>
          )}
        </ul>
      )}
      <label className="switch legend-switch" title="Links between sessions with similar content">
        <input type="checkbox" checked={showConnections} onChange={(e) => setShowConnections(e.target.checked)} />
        <span>Show connections</span>
      </label>
    </div>
  );
});
