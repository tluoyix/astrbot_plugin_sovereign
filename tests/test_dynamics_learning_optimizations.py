"""Regression tests for learning store optimizations (吸收后指内部 learning_derive)。"""
from __future__ import annotations

from pathlib import Path

from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.review_queue import query_queue
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.store import Store
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.workbench import library
from astrbot_plugin_sovereign.core.sovereign.learning_derive.vendor.group_relations.store import RelationStore

LEARNING_PAGE = Path(__file__).resolve().parents[1] / "pages" / "app" / "learning"


def test_learning_sqlite_stores_apply_wal_normal_and_busy_timeout(tmp_path: Path) -> None:
    db_path = tmp_path / "learning.sqlite3"
    store = Store(db_path)
    try:
        mode = store.db.execute("PRAGMA journal_mode").fetchone()[0].lower()
        sync = store.db.execute("PRAGMA synchronous").fetchone()[0]
        timeout = store.db.execute("PRAGMA busy_timeout").fetchone()[0]
        assert mode == "wal"
        assert sync == 1  # NORMAL
        assert timeout == 5000

        queue_res = query_queue(store, ["qq:GroupMessage:1"], {}, {}, {}, [])
        assert queue_res["pending_total"] == 0

        lib_res = library(store, ["qq:GroupMessage:1"])
        assert lib_res["total"] == 0
    finally:
        store.close()

    rel_store = RelationStore(tmp_path / "relations.sqlite3")
    with rel_store._connect() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000


def test_internal_learning_review_uses_scoped_paging_and_isolates_cards() -> None:
    app = (LEARNING_PAGE / "app.js").read_text(encoding="utf-8")
    index = (LEARNING_PAGE / "index.html").read_text(encoding="utf-8")
    assert 'type="module" src="./app.js"' in index
    assert '../shared/series-ui.css' in index
    assert "network.js" not in app and "network.js" not in index
    assert "apiPost('learning/review_queue', { scope, view, query, page: queuePage })" in app
    assert "escapeHtml(body)" in app and "escapeHtml(head)" in app
    assert 'data-approve="${escapeHtml(p.id)}" data-updated="${escapeHtml(p.updated)}"' in app
    assert 'data-reject="${escapeHtml(p.id)}" data-updated="${escapeHtml(p.updated)}"' in app
    assert '<pre class="queue-detail" hidden>' in app
