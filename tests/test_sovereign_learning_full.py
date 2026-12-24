"""Full learning-panel coverage: the six remaining registered endpoints wired to the UI.

Static contract checks in the style of tests/test_sovereign_panel_workflow.py:
jargon_propose / analyze / amend / history / library / purge must be called
from learning/app.js with the handler's exact body fields (host_main.py),
index.html must expose the new sections, and purge must keep the
confirm_scope === scope strong confirmation (typed scope + disabled button +
confirmation dialog). Existing workflows and the bootstrap stay intact.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "pages" / "app" / "learning"


def _read(name: str) -> str:
    return (PAGE / name).read_text(encoding="utf-8")


def test_learning_six_endpoints_wired():
    js = _read("app.js")
    for endpoint in (
        "learning/jargon_propose",
        "learning/analyze",
        "learning/amend",
        "learning/history",
        "learning/library",
        "learning/purge",
    ):
        assert f"apiPost('{endpoint}'" in js, f"learning app.js missing POST call {endpoint}"


def test_learning_new_sections_present():
    html = _read("index.html")
    for node_id in (
        "learnAnalyzeTitle", "analyzePersona", "btnAnalyze", "analyzeStatus",
        "learnJargonTitle", "jargonEntrySelect", "jargonForm", "jargonMeaning",
        "jargonReason", "btnJargonPropose", "jargonStatus",
        "learnWorkbenchTitle", "wbScope", "wbState", "wbCategory", "wbQuery",
        "btnLoadWorkbench", "workbenchList", "wbPrev", "wbNext", "wbStatus",
        "learnHistoryTitle", "historyCategory", "btnLoadHistory", "historyList",
        "historyPrev", "historyNext", "historyStatus",
        "learnPurgeTitle", "purgeScopeLabel", "purgeConfirm", "btnPurge", "purgeStatus",
    ):
        assert f'id="{node_id}"' in html, f"learning index.html missing #{node_id}"
    assert 'class="wire-card danger-zone"' in html


def test_jargon_propose_body_matches_handler():
    js = _read("app.js")
    # correct_jargon(entry_id, revision, meaning, reason): id + revision required,
    # so the form picks an existing active jargon entry instead of inventing ids.
    assert "id: jargonEntry.id" in js
    assert "revision: jargonEntry.revision" in js
    assert "learning/entries" in js  # picker loads active jargon entries
    html = _read("index.html")
    assert 'maxlength="1000"' in html  # handler caps meaning / reason at 1000


def test_analyze_body_matches_handler():
    js = _read("app.js")
    assert "apiPost('learning/analyze', { scope, persona }" in js
    assert "res.queued" in js  # _enqueue_job returns {queued: True}


def test_amend_inline_in_proposal_detail():
    js = _read("app.js")
    for marker in ("data-amend-save", "data-amend-value", "data-amend-reason", "fillAmendBox"):
        assert marker in js, f"learning app.js missing amend marker {marker}"
    # optimistic concurrency: expected_updated forwarded as `updated`.
    assert "updated: Number(box.dataset.updated)" in js
    # only pending / reviewed proposals are amendable (engine.amend contract).
    assert "['pending', 'reviewed'].includes(state)" in js
    # reason is required by the handler (text(..., empty=False)).
    assert "请填写修订理由" in js


def test_history_and_library_pagination():
    js = _read("app.js")
    assert "apiPost('learning/history', { scope, category: el('historyCategory').value, page: historyPage })" in js
    assert "page: wbPage" in js
    for marker in ("historyPrev", "historyNext", "wbPrev", "wbNext", "data.records"):
        assert marker in js, f"learning app.js missing pagination marker {marker}"
    # library filters mirror workbench.library(scope, state, category, query, page).
    for marker in ("el('wbScope').value", "el('wbState').value", "el('wbCategory').value", "el('wbQuery').value.trim()"):
        assert marker in js


def test_purge_strong_confirmation():
    js = _read("app.js")
    html = _read("index.html")
    # handler executes only when body.confirm_scope == scope.
    assert "confirm_scope: confirmScope" in js
    assert "confirmScope !== scope" in js
    # typed-scope gate: button stays disabled until the input matches exactly.
    assert "input.value.trim() !== scope" in js
    assert "el('btnPurge').disabled" in js
    # second confirmation dialog + irreversible warning in the danger zone.
    assert "window.confirm" in js
    assert "不可逆" in html and "无法恢复" in html
    assert 'id="purgeConfirm"' in html and 'id="btnPurge"' in html
    assert "disabled" in html.split('id="btnPurge"')[1][:80]
    # scope changes reset the typed confirmation.
    assert "el('purgeConfirm').value = ''" in js


def test_xss_guard_and_bootstrap_preserved():
    js = _read("app.js")
    assert "escapeHtml" in js
    assert "from './api.js'" in js
    assert "renderNav('learning')" in js
    assert "readyBridge" in js
    # new dynamic rows escape backend-supplied identifiers / text.
    assert "escapeHtml(p.id)" in js
    assert "escapeHtml(r.category)" in js or "catLabel(r.category)" in js