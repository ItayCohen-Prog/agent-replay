import { memo, useEffect, useRef, useState } from "react";
import type { MapTopic } from "../../api";
import { css } from "../../lib/colors";
import { IconChevron } from "../../components/icons";
import { topicColorFor, type MapModel } from "./model";

interface Props {
  model: MapModel;
  /** Topic chain under the centre of the view, coarse to fine. */
  current: MapTopic[];
  onTopic: (t: MapTopic) => void;
}

/** The topic tree as an outline: what each region of the map is, with session counts. */
export const TopicOutline = memo(function TopicOutline({ model, current, onTopic }: Props) {
  const [open, setOpen] = useState<Set<number>>(new Set());
  const listRef = useRef<HTMLDivElement>(null);
  const currentIds = new Set(current.map((t) => t.id));
  const deepest = current[current.length - 1];

  // Follow the view: unfold the branch under the centre of the map.
  useEffect(() => {
    if (current.length < 2) return;
    setOpen((o) => {
      const n = new Set(o);
      current.slice(0, -1).forEach((t) => n.add(t.id));
      return n;
    });
  }, [current]);

  useEffect(() => {
    if (!deepest) return;
    listRef.current?.querySelector(`[data-topic="${deepest.id}"]`)?.scrollIntoView({ block: "nearest" });
  }, [deepest]);

  const toggle = (id: number) =>
    setOpen((o) => {
      const n = new Set(o);
      if (n.has(id)) n.delete(id);
      else n.add(id);
      return n;
    });

  const rows: { t: MapTopic; depth: number }[] = [];
  const walk = (parent: number | null, depth: number) => {
    for (const t of model.topicChildren.get(parent) ?? []) {
      rows.push({ t, depth });
      if (open.has(t.id)) walk(t.id, depth + 1);
    }
  };
  walk(null, 0);

  return (
    <div className="outline" ref={listRef} role="tree" aria-label="Topics">
      {rows.map(({ t, depth }) => {
        const kids = model.topicChildren.get(t.id)?.length ?? 0;
        const isOpen = open.has(t.id);
        return (
          <div
            key={t.id}
            data-topic={t.id}
            role="treeitem"
            aria-level={depth + 1}
            aria-expanded={kids ? isOpen : undefined}
            className={`outline-row depth-${Math.min(depth, 3)}${currentIds.has(t.id) ? " current" : ""}`}
            style={{ paddingLeft: 6 + depth * 14 }}
          >
            {kids ? (
              <button className="chev-btn" onClick={() => toggle(t.id)} aria-label={isOpen ? "Collapse" : `Show ${kids} sub-topics`}>
                <IconChevron size={11} className={`chev ${isOpen ? "open" : ""}`} />
              </button>
            ) : (
              <span className="chev-spacer" />
            )}
            {depth === 0 && <i className="outline-dot" style={{ background: css(topicColorFor(model, t)) }} />}
            <button className="outline-label" onClick={() => onTopic(t)} title={`Fly to “${t.label}”`}>
              {t.label}
            </button>
            <span className="outline-n">{t.size}</span>
          </div>
        );
      })}
    </div>
  );
});
