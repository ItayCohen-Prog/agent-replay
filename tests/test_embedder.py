import numpy as np

from session_viewer.config import Config
from session_viewer.embedder import Embedder, embed_pending, embedding_tag, load_vectors


class _Flaky(Embedder):
    """Fails on texts containing 'bad'."""

    name = "test"
    model = "flaky"

    def embed_partial(self, texts):
        out = []
        for t in texts:
            if "bad" in t:
                out.append(None)
            else:
                v = np.ones(8, dtype=np.float32)
                out.append(v / np.linalg.norm(v))
        return out


def _seed(conn):
    conn.execute("INSERT INTO sessions(id, source, n_messages, updated_at) VALUES ('s1','t',1,0)")
    for i, text in enumerate(["good one", "bad one", "good two"]):
        conn.execute("INSERT INTO segments(session_id, idx, text, text_hash) VALUES ('s1',?,?,?)", (i, text, f"h{i}"))


def test_failed_texts_stay_pending_and_are_never_zero_vectors(env):
    conn, archive, tmp = env
    _seed(conn)
    emb = _Flaky(Config())
    embed_pending(conn, emb, quiet_seconds=0)
    rows = conn.execute("SELECT g.text, e.vec FROM segments g LEFT JOIN embeddings e ON e.segment_id=g.id").fetchall()
    stored = {r[0]: r[1] for r in rows}
    assert stored["bad one"] is None
    for t in ("good one", "good two"):
        v = np.frombuffer(stored[t], dtype=np.float16).astype(np.float32)
        assert abs(np.linalg.norm(v) - 1) < 1e-2
    ids, mat = load_vectors(conn, emb.tag)
    assert len(ids) == 2 and mat.shape == (2, 8)


def test_tag_tracks_settings_that_change_vectors():
    a = Config()
    b = Config()
    b.embedding.instruction = "Instruct: something else\nQuery: "
    c = Config()
    c.embedding.backend = "openai"
    d = Config()
    d.embedding.backend = "openai"
    d.embedding.openai_dimensions = 256
    tags = {embedding_tag(x) for x in (a, b, c, d)}
    assert len(tags) == 4
