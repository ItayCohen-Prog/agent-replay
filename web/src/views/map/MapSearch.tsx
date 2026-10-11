import { memo, useEffect, useState } from "react";
import { api, type SearchHit } from "../../api";
import { useDebounced } from "../../lib/hooks";
import { IconClose, IconSearch } from "../../components/icons";
import { sessionHref } from "../../lib/router";
import type { MapModel } from "./model";

interface Props {
  model: MapModel;
  onHighlight: (id: string | null) => void;
  onPick: (id: string) => void;
}

export const MapSearch = memo(function MapSearch({ model, onHighlight, onPick }: Props) {
  const [q, setQ] = useState("");
  const dq = useDebounced(q.trim(), 300);
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(true);

  useEffect(() => {
    if (!dq) {
      setHits(null);
      return;
    }
    const ctl = new AbortController();
    setLoading(true);
    setError(null);
    api
      .search(dq, "semantic", 40, ctl.signal)
      .then((r) => {
        // One row per session: keep the best turn.
        const seen = new Set<string>();
        setHits(r.items.filter((h) => (seen.has(h.session_id) ? false : (seen.add(h.session_id), true))));
        setOpen(true);
      })
      .catch((e: Error) => !ctl.signal.aborted && setError(e.message))
      .finally(() => !ctl.signal.aborted && setLoading(false));
    return () => ctl.abort();
  }, [dq]);

  return (
    <div className="map-search glass">
      <label className="map-search-input">
        <IconSearch size={14} />
        <input spellCheck={false}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          onFocus={() => setOpen(true)}
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              setQ("");
              onHighlight(null);
            }
            if (e.key === "Enter" && hits?.[0]) onPick(hits[0].session_id);
          }}
          placeholder="Find by meaning…"
          aria-label="Semantic search on the map"
        />
        {loading && <span className="spinner" />}
        {q && (
          <button
            className="icon-btn"
            aria-label="Clear search"
            onClick={() => {
              setQ("");
              onHighlight(null);
            }}
          >
            <IconClose size={12} />
          </button>
        )}
      </label>
      {error && <div className="map-search-empty error-text">Search failed: {error}</div>}
      {hits && open && (
        <ul className="map-results" onMouseLeave={() => onHighlight(null)}>
          {hits.length === 0 && <li className="map-search-empty">No related sessions found.</li>}
          {hits.map((h) => {
            const onMap = model.byId.has(h.session_id);
            return (
              <li key={`${h.session_id}-${h.segment_id}`}>
                <button
                  className="map-result"
                  onMouseEnter={() => onHighlight(onMap ? h.session_id : null)}
                  onFocus={() => onHighlight(onMap ? h.session_id : null)}
                  onClick={() => (onMap ? onPick(h.session_id) : (window.location.hash = sessionHref(h.session_id, h.message_id != null ? { m: h.message_id } : { seq: h.first_seq })))}
                  title={onMap ? "Fly to this session" : "Not on the map yet; opens the transcript"}
                >
                  <span className="mr-title">{h.session_title || "Untitled"}</span>
                  <span className="mr-label">{h.label || h.snippet?.slice(0, 120)}</span>
                  <span className="mr-score">{Math.round(h.score * 100)}</span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
});
