"""Core-workflow coverage for the learning / horizons panel modules.

Static contract checks: the panel app.js must call the batch / governance /
preview / usage / social endpoints, index.html must expose the new sections,
and all dynamic HTML must keep using escapeHtml. Existing queue / library /
member workflows and the bootstrap (renderNav) must stay intact.
"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "pages" / "app"


def _read(page: str, name: str) -> str:
    return (PAGES / page / name).read_text(encoding="utf-8")


def test_learning_batch_review_endpoints_and_sections():
    js = _read("learning", "app.js")
    html = _read("learning", "index.html")
    for endpoint in (
        "learning/review_batch_jobs",
        "learning/review_batch_control",
        "learning/batch_action",
        "learning/group_batch_review",
        "learning/group_batch_action",
        "learning/group_batch_reject",
        "learning/review_group",
    ):
        assert endpoint in js, f"learning app.js missing endpoint {endpoint}"
    for node_id in (
        "learnBatchTitle", "batchJobList", "batchStatus", "batchSelInfo",
        "btnBatchApprove", "btnBatchReject", "btnBatchReview", "btnRefreshJobs",
        "learnGroupBatchTitle", "groupSelect", "groupProposalList", "btnGroupApprove",
    ):
        assert f'id="{node_id}"' in html, f"learning index.html missing #{node_id}"
    # Job controls cover pause / resume / cancel / retry.
    for action in ("'pause'", "'resume'", "'cancel'", "'retry'"):
        assert action in js, f"learning app.js missing job control {action}"
    # Queue selection checkboxes + per-group selection feed the batch items.
    assert "data-pick" in js and "data-gpick" in js
    assert "escapeHtml" in js


def test_learning_preview_governance_usage_social_detail():
    js = _read("learning", "app.js")
    html = _read("learning", "index.html")
    for endpoint in (
        "learning/reply_preview",
        "learning/governance_action",
        "learning/proposal_detail",
        "learning/material_detail",
        "learning/usage",
        "learning/social",
    ):
        assert endpoint in js, f"learning app.js missing endpoint {endpoint}"
    for node_id in (
        "learnPreviewTitle", "previewMember", "previewQuery", "btnPreview", "previewDetail",
        "learnGovernTitle", "presetList", "reviewModeList", "btnSaveModes",
        "learnUsageTitle", "llmUsageSummary", "usageList", "btnLoadUsage",
        "learnSocialTitle", "socialDetail", "btnLoadSocial",
    ):
        assert f'id="{node_id}"' in html, f"learning index.html missing #{node_id}"
    for action in ("apply_preset", "update_review_modes", "'archive'", "'release'"):
        assert action in js, f"learning app.js missing governance action {action}"
    # Queue items expand into proposal + material detail.
    assert "data-detail" in js and "queue-detail" in js
    assert "escapeHtml" in js


def test_learning_existing_workflow_preserved():
    js = _read("learning", "app.js")
    html = _read("learning", "index.html")
    for endpoint in (
        "learning/overview", "learning/review_queue", "learning/entries",
        "learning/members", "learning/member_detail", "learning/profile",
        "learning/action", "learning/review", "learning/archive_stale",
    ):
        assert endpoint in js, f"learning app.js dropped endpoint {endpoint}"
    for node_id in ("queueList", "libraryList", "memberList", "memberDetail", "scopeSelect"):
        assert f'id="{node_id}"' in html
    assert "renderNav('learning')" in js
    assert "readyBridge" in js


def test_horizons_overview_subdata_rendered():
    js = _read("horizons", "app.js")
    html = _read("horizons", "index.html")
    for field in (
        "world_link", "outreach_diagnostics", "runtime_config", "presets",
        "held_reviews", "review_mode", "corrections", "pending_corrections",
    ):
        assert field in js, f"horizons app.js missing overview field {field}"
    # world_link state surface: connected / asleep / paused / availability / summary.
    for key in ("connected", "asleep", "paused", "availability", "summary"):
        assert key in js, f"horizons app.js missing world_link key {key}"
    for key in ("daily_digest_quota", "poll_interval_seconds", "daily_model_call_quota"):
        assert key in js, f"horizons app.js missing runtime_config key {key}"
    for node_id in (
        "hzRuntimeTitle", "worldLinkSummary", "runtimeConfigDetail", "hzPresetList",
        "hzOutreachTitle", "intentList", "coTopicList", "optOutList",
        "hzCorrectionsTitle", "correctionList", "correctionCount",
        "hzCandidatesTitle", "candidateList", "reviewHeldNote",
    ):
        assert f'id="{node_id}"' in html, f"horizons index.html missing #{node_id}"
    assert "escapeHtml" in js


def test_horizons_management_ops():
    js = _read("horizons", "app.js")
    html = _read("horizons", "index.html")
    for op in ("revoke_proposal", "retry_review", "candidate_update", "resolve_correction"):
        assert op in js, f"horizons app.js missing management op {op}"
    assert "horizons/reviews" in js
    # Retry / revoke buttons on review rows; dismiss / revoke resolutions on corrections.
    assert "data-retry" in js and "data-revoke" in js
    assert "'dismiss'" in js and "'revoke'" in js
    # Candidate pin / archive controls and the state filter for approved proposals.
    assert "data-pin-candidate" in js and "data-archive-candidate" in js
    assert 'id="reviewStateFilter"' in html
    assert "escapeHtml" in js


def test_horizons_existing_workflow_preserved():
    js = _read("horizons", "app.js")
    html = _read("horizons", "index.html")
    for endpoint in ("horizons/overview", "horizons/sources", "horizons/logs", "horizons/reviews"):
        assert endpoint in js, f"horizons app.js dropped endpoint {endpoint}"
    for node_id in (
        "sourceList", "bookList", "questionList", "interestList",
        "logList", "reviewList", "identitySelect", "sourceForm",
        "sourceKind", "biliFields", "biliConfigForm", "biliSharedCookie",
    ):
        assert f'id="{node_id}"' in html
    assert "horizons_bilibili/config" in js
    assert "renderNav('horizons')" in js
    assert "readyBridge" in js


def test_panel_modules_keep_xss_guard_and_wire_cards():
    for page in ("learning", "horizons"):
        js = _read(page, "app.js")
        html = _read(page, "index.html")
        assert "escapeHtml" in js, f"{page} app.js lost escapeHtml"
        assert 'from \'./api.js\'' in js, f"{page} app.js must reuse the shared api framework"
        # New sections are wire-cards with labelled headings, matching the existing layout.
        assert html.count('class="wire-card"') >= 7, f"{page} index.html missing new wire-card sections"
        assert "data-series-text" in html