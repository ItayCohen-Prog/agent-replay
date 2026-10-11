import { useMemo } from "react";
import { api, KINDS, type MapSession, type MapTopic, type Segment } from "../../api";
import { useAsync } from "../../lib/hooks";
import { sessionHref } from "../../lib/router";
import { fmtCompact, fmtDateTime, KIND_SHORT, relationLabel, titleOf } from "../../lib/format";
import { ModelBadge, SourceBadge } from "../../components/Badges";
import { IconClose, IconSubagent } from "../../components/icons";
import { topicPathOf, type MapModel, type SegModel } from "./model";

interface Props {
  session: MapSession;
  model: MapModel;
  seg: SegModel | null;
  onClose: () => void;
  onTopic: (t: MapTopic) => void;
  onFocus: () => void;
  onZoomTurns: () => void;
}

export function SidePanel({ session, model, seg, onClose, onTopic, onFocus, onZoomTurns }: Props) {
  const detail = useAsync((s) => api.session(session.id, s), [session.id]);
  // Turns from the bulk load when present, otherwise ask for this session only.
  const own = useAsync(
    (s) =>
      seg?.bySession.has(session.id)
        ? Promise.resolve({ segments: seg.bySession.get(session.id)!, subtopics: seg.subBySession.get(session.id) ?? [] })
        : api.segments(session.id, s),
    [session.id, seg],
  );
  const path = topicPathOf(model, session);
  const d = detail.data?.session;
  const counts = d?.counts ?? {};
  const total = Object.values(counts).reduce((a, b) => a + (b ?? 0), 0) || 1;

  const grouped = useMemo(() => {
    const segs = own.data?.segments ?? [];
    const subs = own.data?.subtopics ?? [];
    if (!subs.length) return [{ label: null as string | null, items: segs }];
    const by = new Map<number, Segment[]>();
    for (const g of segs) {
      const arr = by.get(g.subtopic) ?? [];
      arr.push(g);
      by.set(g.subtopic, arr);
    }
    return subs
      .slice()
      .sort((a, b) => a.idx - b.idx)
      .map((st) => ({ label: st.label, items: by.get(st.idx) ?? [] }))
      .concat(by.has(-1) ? [{ label: "Other turns", items: by.get(-1)! }] : []);
  }, [own.data]);

  return (
    <aside className="side-panel glass" aria-label="Session details" data-obstacle>
      <header className="sp-head">
        <div className="sp-crumbs">
          {path.map((t, i) => (
            <button key={t.id} className={i === 0 ? "crumb-l0" : "crumb-ln"} onClick={() => onTopic(t)}>
              {t.label}
            </button>
          ))}
        </div>
        <button className="icon-btn" onClick={onClose} aria-label="Close panel">
          <IconClose size={14} />
        </button>
      </header>
      <h2 className="sp-title">
        <button className="plain" onClick={onFocus} title="Centre on this session">
          {titleOf(session)}
        </button>
      </h2>
      <div className="sp-badges">
        <SourceBadge source={session.source} harness={session.harness} />
        {(d?.models?.length ? d.models : session.model ? [session.model] : []).map((m, i) => (
          <ModelBadge key={m} model={m} provider={d?.providers?.[i] ?? session.provider} />
        ))}
      </div>
      <dl className="sp-facts">
        <dt>Started</dt>
        <dd>{fmtDateTime(session.started_at)}</dd>
        <dt>Updated</dt>
        <dd>{fmtDateTime(session.updated_at)}</dd>
        {session.project && (
          <>
            <dt>Project</dt>
            <dd title={session.project}>{session.project.split("/").filter(Boolean).pop()}</dd>
          </>
        )}
        <dt>Messages</dt>
        <dd>{fmtCompact(session.n_messages)}</dd>
      </dl>

      {d && (
        <div className="sp-kinds" aria-label="Messages by kind">
          <div className="kind-bar">
            {KINDS.filter((k) => counts[k]).map((k) => (
              <span key={k} className={`kb kb-${k}`} style={{ flexGrow: counts[k]! / total }} title={`${KIND_SHORT[k]}: ${counts[k]}`} />
            ))}
          </div>
          <div className="kind-legend">
            {KINDS.filter((k) => counts[k]).map((k) => (
              <span key={k} className={`kind-dot kd-${k}`}>
                {KIND_SHORT[k]} {fmtCompact(counts[k])}
              </span>
            ))}
          </div>
        </div>
      )}

      <a className="btn-primary" href={sessionHref(session.id)}>
        Open transcript
      </a>

      {detail.data?.parent && (
        <div className="sp-rel">
          <span className="dim">Started by</span>{" "}
          <a href={sessionHref(detail.data.parent.id)}>{titleOf(detail.data.parent)}</a>
        </div>
      )}
      {(detail.data?.children.length ?? 0) > 0 && (
        <div className="sp-rel">
          <span className="dim">
            <IconSubagent size={12} /> {detail.data!.children.length} child sessions
          </span>
          <ul>
            {detail.data!.children.slice(0, 5).map((c) => (
              <li key={c.id}>
                <a href={sessionHref(c.id)}>{titleOf(c)}</a> <em className="dim">{relationLabel(c.relation)}</em>
              </li>
            ))}
          </ul>
        </div>
      )}

      <section className="sp-turns">
        <h3>
          Turns {own.data ? <span className="dim">· {own.data.segments.length}</span> : null}
          {own.data && own.data.segments.length > 0 && (
            <button className="link-btn" onClick={onZoomTurns}>
              Show on map
            </button>
          )}
        </h3>
        {own.loading && <div className="dim">Loading…</div>}
        {own.data && own.data.segments.length === 0 && <div className="dim">No turns indexed for this session yet.</div>}
        {grouped.map((g, gi) => (
          <div key={gi} className="sp-sub">
            {g.label && <div className="sp-sub-label">{g.label}</div>}
            <ol>
              {g.items.map((s) => (
                <li key={s.id}>
                  <a href={sessionHref(session.id, { seq: s.first_seq })} title={`Open at turn ${s.idx + 1}`}>
                    <span className="turn-n">{s.idx + 1}</span>
                    <span>{s.label || "Untitled turn"}</span>
                  </a>
                </li>
              ))}
            </ol>
          </div>
        ))}
      </section>
    </aside>
  );
}
