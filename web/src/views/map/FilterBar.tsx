import { memo, useMemo, useState, type CSSProperties } from "react";
import { css, modelColor, providerColor, sourceColor } from "../../lib/colors";
import { providerLabel, sourceLabel } from "../../lib/format";
import type { MapModel } from "./model";

export interface Filters {
  source: Set<string>;
  provider: Set<string>;
  model: Set<string>;
}

type Dim = keyof Filters;

function countBy(model: MapModel, key: (s: MapModel["sessions"][number]) => string) {
  const m = new Map<string, number>();
  for (const s of model.sessions) m.set(key(s), (m.get(key(s)) ?? 0) + 1);
  return [...m.entries()].sort((a, b) => b[1] - a[1]);
}

export const FilterBar = memo(function FilterBar({
  filters,
  setFilters,
  model,
}: {
  filters: Filters;
  setFilters: (f: Filters) => void;
  model: MapModel;
}) {
  const [showModels, setShowModels] = useState(false);
  const facets = useMemo(
    () => ({
      source: countBy(model, (s) => s.source),
      provider: countBy(model, (s) => s.provider ?? "unknown"),
      model: countBy(model, (s) => s.model ?? "unknown"),
    }),
    [model],
  );
  const modelProvider = useMemo(() => {
    const m = new Map<string, string | null>();
    for (const s of model.sessions) if (s.model) m.set(s.model, s.provider);
    return m;
  }, [model]);

  const toggle = (dim: Dim, v: string) => {
    const next = new Set(filters[dim]);
    if (next.has(v)) next.delete(v);
    else next.add(v);
    setFilters({ ...filters, [dim]: next });
  };
  const any = filters.source.size + filters.provider.size + filters.model.size > 0;

  const chip = (dim: Dim, id: string, n: number, label: string, color: string) => (
    <button
      key={`${dim}-${id}`}
      className="fchip"
      aria-pressed={filters[dim].has(id)}
      onClick={() => toggle(dim, id)}
      style={{ "--chip": color } as CSSProperties}
      title={`${label}: ${n} sessions`}
    >
      <i />
      {label}
      <span>{n}</span>
    </button>
  );

  return (
    <div className="filter-bar" aria-label="Filter sessions on the map">
      <div className="fchips">
        {facets.source.map(([id, n]) => chip("source", id, n, sourceLabel(id), css(sourceColor(id))))}
      </div>
      <div className="fchips">
        {facets.provider.map(([id, n]) => chip("provider", id, n, providerLabel(id === "unknown" ? null : id), css(providerColor(id === "unknown" ? null : id))))}
        <button className="fchip fchip-more" aria-expanded={showModels} onClick={() => setShowModels((v) => !v)}>
          Models{filters.model.size ? ` · ${filters.model.size}` : ""} {showModels ? "▴" : "▾"}
        </button>
        {any && (
          <button className="fchip fchip-clear" onClick={() => setFilters({ source: new Set(), provider: new Set(), model: new Set() })}>
            Clear
          </button>
        )}
      </div>
      {showModels && (
        <div className="fchips fchips-models">
          {facets.model.map(([id, n]) =>
            chip("model", id, n, id, css(id === "unknown" ? modelColor(null) : modelColor(id, modelProvider.get(id)))),
          )}
        </div>
      )}
    </div>
  );
});
