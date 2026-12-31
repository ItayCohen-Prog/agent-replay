import { api } from "../../api";
import { useAsync } from "../../lib/hooks";
import type { Route } from "../../lib/router";
import { Tree } from "./Tree";
import { Reader } from "./Reader";
import { useStatus } from "../../lib/status";
import { fmtCompact } from "../../lib/format";

export function BrowseView({ route }: { route: Route }) {
  const sessionId = route.rest[0] ?? null;
  const m = route.params.get("m");
  const seq = route.params.get("seq");
  const reveal = seq ? route.params.get("reveal") : null;
  const { status } = useStatus();
  // The index changed (polled status): re-read the open session so a transcript that is still
  // being written keeps growing in the reader. The previous details stay shown meanwhile.
  const pulse = status ? `${status.totals.sessions}|${status.totals.messages}|${status.collector.updated_at}` : "";
  const detail = useAsync(
    (signal) => (sessionId ? api.session(sessionId, signal) : Promise.resolve(undefined)),
    [sessionId, pulse],
  );
  const current = detail.data && detail.data.session.id === sessionId ? detail.data : undefined;

  return (
    <div className="browse">
      <Tree selectedId={sessionId} detail={current} />
      {sessionId ? (
        <Reader
          key={reveal ? JSON.stringify([sessionId, seq, reveal]) : sessionId}
          reveal={reveal}
          sessionId={sessionId}
          detail={current}
          detailError={current ? undefined : detail.error}
          targetMessage={m ? Number(m) : null}
          targetSeq={seq ? Number(seq) : null}
        />
      ) : (
        <section className="reader reader-empty">
          <div className="empty-card">
            <h2>Pick a session to read</h2>
            <p>
              {status
                ? `${fmtCompact(status.totals.visible_sessions)} sessions and ${fmtCompact(status.totals.messages)} messages are indexed. `
                : ""}
              Open a group on the left, or use the arrow keys: ↑ ↓ to move, → to expand, Enter to open.
            </p>
            <p className="dim">Press Ctrl K to search across every transcript.</p>
          </div>
        </section>
      )}
    </div>
  );
}
