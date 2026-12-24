"""角色世界面板完整管理台契约（阶段2c world 前端扩容）。

只读静态契约：核心总览保留 + 12 个后端端点接入 + 字段对齐 + 危险操作确认 +
XSS 守卫 + 无 azgaar 降级。不依赖浏览器，不写活态。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORLD = ROOT / "pages" / "app" / "world"
BACKEND_API = ROOT / "core" / "sovereign" / "world_derive" / "api.py"

HTML = (WORLD / "index.html").read_text(encoding="utf-8")
JS = (WORLD / "app.js").read_text(encoding="utf-8")
CSS = (WORLD / "style.css").read_text(encoding="utf-8")

# 12 个接入项展开成的端点路径（cards/export 与 cards、worldbooks 三件、projects 两件各算一项）。
NEW_ENDPOINTS = (
    "world/config",
    "world/cards/export",
    "world/cards",
    "world/worldbooks/entry",
    "world/worldbooks/batch_toggle",
    "world/worldbooks",
    "world/projects",
    "world/projects/detail",
    "world/works",
    "world/outreach",
    "world/map",
    "world/weather",
    "world/stream",
    "world/commands",
)
CORE_ENDPOINTS = (
    "world/overview", "world/clock", "world/schedule",
    "world/cards", "world/worldbooks", "world/events", "world/activity",
)
NEW_NODE_IDS = (
    "configGroups", "configSave", "configReset", "configReload", "configStatus",
    "cardForm", "cardImportForm", "cardImportJson", "cardExportBox", "btnCardExportDownload", "cardStatus",
    "bookSelect", "bookForm", "btnDeleteBook", "entryList", "entryForm", "entryStatus",
    "btnBatchEnable", "btnBatchDisable", "previewForm", "previewBox", "previewMeta",
    "projectList", "projectForm", "projectEditForm", "projectSelect", "projectDetail", "projectStatus",
    "worksList", "commitmentList", "carrierNoteList", "worksStatus",
    "outreachQueueList", "outreachForm", "outreachFilter", "outreachStatus",
    "mapSummary", "mapAssetNote", "placeList", "placeForm", "realMapForm", "virtualMapForm",
    "btnMapReset", "routeResult", "mapStatus",
    "weatherSummary", "forecastList", "weatherForm", "btnWeatherRefresh", "weatherStatus",
    "streamMeta", "streamList", "streamSnapshot", "btnStreamPoll", "btnStreamReset", "streamStatus",
    "commandList", "toolList", "commandMeta", "commandStatus",
    "manageStatus",
)
CORE_NODE_IDS = (
    "personaSelect", "clockState", "scheduleList", "outreachList",
    "cardList", "bookList", "eventList", "activityList", "btnTick",
)


def _registered_backend_endpoints() -> set[str]:
    """从 handler specs 清单里取已注册端点名（防止前端接到不存在的路由）。"""
    text = BACKEND_API.read_text(encoding="utf-8")
    block = text.split("specs = [", 1)[1].split("\n        ]", 1)[0]
    return {m.group(1) for m in re.finditer(r'\(\s*"([^"]+)"\s*,', block)}


def _frontend_endpoints() -> set[str]:
    return {m.group(1) for m in re.finditer(r"(?:apiGet|apiPost|postOp)\(\s*'([^']+)'", JS)}


def _listener_blocks() -> list[str]:
    """按 addEventListener 切块，用于「危险操作必须确认」的局部检查。"""
    parts = re.split(r"\.addEventListener\(", JS)
    return parts[1:]


def test_core_overview_preserved():
    for node_id in CORE_NODE_IDS:
        assert f'id="{node_id}"' in HTML, f"world page lost core #{node_id}"
    for endpoint in CORE_ENDPOINTS:
        assert endpoint in JS, f"world app.js lost core endpoint {endpoint}"
    assert "renderNav('world')" in JS
    assert "readyBridge" in JS
    assert "from './api.js'" in JS
    assert 'data-plugin="astrbot_plugin_sovereign"' in HTML


@pytest.mark.parametrize("node_id", NEW_NODE_IDS)
def test_management_nodes_present(node_id: str):
    assert f'id="{node_id}"' in HTML, f"world index.html missing #{node_id}"


@pytest.mark.parametrize("endpoint", NEW_ENDPOINTS)
def test_endpoint_wired(endpoint: str):
    assert endpoint in _frontend_endpoints(), f"world app.js never calls {endpoint}"


def test_frontend_endpoints_all_registered_in_backend():
    registered = _registered_backend_endpoints()
    assert registered, "backend specs list not parsed"
    unknown = _frontend_endpoints() - {f"world/{name}" for name in registered}
    assert not unknown, f"frontend calls unregistered endpoints: {sorted(unknown)}"


def test_management_sections_are_wire_cards():
    assert HTML.count('class="wire-card"') >= 13
    for title in ("wdProjectsTitle", "wdWorksTitle", "wdOutreachTitle", "wdMapTitle",
                  "wdWeatherTitle", "wdStreamTitle", "wdCommandsTitle", "wdConfigTitle"):
        assert f'id="{title}"' in HTML
    assert "data-series-text" in HTML


def test_config_form_schema_driven_and_patch_only_dirty():
    assert "apiGet('world/config'" in JS
    assert "configPayload.groups" in JS or "Array.isArray(configPayload.groups)" in JS
    assert "data-cfg-key" in JS and "data-cfg-type" in JS
    assert "collectConfigPatch" in JS
    assert "postOp('world/config', { config: patch }" in JS
    assert "postOp('world/config', { reset: true }" in JS
    assert "group_id: groupId" in JS
    # bool/int/list/options/secret 五种控件都要有落点
    for control in ('type="checkbox"', 'type="number"', 'type="password"', "<textarea", "<select"):
        assert control in JS
    assert 'id="configGroups"' in HTML


def test_cards_export_import_create_delete():
    assert "apiGet('world/cards/export', { card_id: cardId }" in JS
    assert "JSON.stringify(data, null, 2)" in JS
    assert "URL.createObjectURL" in JS and "link.download" in JS
    assert "JSON.parse(raw)" in JS
    assert "postOp('world/cards', { card }" in JS
    assert "postOp('world/cards', { card: payload }" in JS
    assert "postOp('world/cards', { action: 'delete', card_id: cardId }" in JS
    assert 'id="cardExportBox"' in HTML and 'id="cardImportJson"' in HTML


def test_worldbook_entry_batch_toggle_and_preview():
    assert "postOp('world/worldbooks/entry', { book_id: activeBookId, action: 'upsert', entry }" in JS
    assert "action: 'toggle', entry: { uid: entry.uid, enabled: !entry.enabled }" in JS
    assert "action: 'delete', entry: { uid }" in JS
    assert "postOp('world/worldbooks/batch_toggle', { book_id: activeBookId, uids, enabled }" in JS
    assert "pickedEntryUids" in JS and "data-entry-pick" in JS
    assert "action: 'preview', text" in JS
    for field in ("matched_uids", "constant_count", "keyword_count", "used_chars", "max_chars", "budget_pct", "inject_mode", "auto_scenario"):
        assert field in JS, f"preview result field {field} not rendered"
    # 保存书属性时必须带上原条目，避免 from_dict 把 entries 清空
    assert "{ ...(book || {}), name" in JS
    assert "postOp('world/worldbooks', { action: 'delete', book_id:" in JS


def test_projects_actions_and_detail():
    assert "apiGet('world/projects', pidParams())" in JS
    assert "apiGet('world/projects/detail', { project_id: projectId }" in JS
    for action in ("'start'", "'write'", "'revise'", "'pause'", "'resume'", "'finish'", "'delete'"):
        assert action in JS, f"project action {action} missing"
    assert "action: 'start', title" in JS
    assert "target_parts: Number(el('projParts').value) || 3" in JS
    assert "section: Number(el('projSection').value) || 1" in JS
    assert "renderProjectDetail" in JS and "p.parts" in JS and "p.chapters" in JS


def test_works_lists_render_three_buckets():
    assert "apiGet('world/works', pidParams())" in JS
    for field in ("data.projects", "data.commitments", "data.carrier_notes"):
        assert field in JS
    for node_id in ("worksList", "commitmentList", "carrierNoteList"):
        assert f"el('{node_id}').innerHTML" in JS
    for field in ("chapter_count", "total_chars", "carrier_name", "excerpt"):
        assert field in JS


def test_outreach_queue_actions():
    assert "apiGet('world/outreach'" in JS
    assert "action: 'create', target_umo: target" in JS
    for action in ("'approve'", "'send'", "'cancel'", "'delete'"):
        assert action in JS
    assert "intent_id:" in JS
    assert "status: outreachFilter" in JS
    assert 'id="outreachQueueList"' in HTML


def test_map_is_text_only_and_covers_actions():
    assert "apiGet('world/map', pidParams())" in JS
    for action in ("'upsert_place'", "'delete_place'", "'route'", "'reset'"):
        assert action in JS
    assert "mode: 'real', name" in JS
    assert "latitude: Number(lat), longitude: Number(lon)" in JS
    assert "walking_kmh" in JS and "destination_id" in JS
    assert "azgaar_available" in JS and "降级" in JS
    # 无 azgaar 渲染：不允许 iframe / 地图画布 / azgaar 脚本挂载
    assert "iframe" not in JS.lower()
    assert "azgaar" not in HTML.lower()
    assert "canvas" not in JS.lower()
    for field in ("distance_km", "duration_seconds", "actor_place_id", "map_type"):
        assert field in JS


def test_weather_snapshot_and_source_config():
    assert "apiGet('world/weather'" in JS
    assert "refresh: 1" in JS
    assert "apiPost('world/weather', body" in JS
    for field in ("mode", "climate", "timezone", "latitude", "longitude"):
        assert field in JS
    for field in ("current", "forecast", "sunrise", "sunset", "apparent_temperature", "precipitation", "wind_speed", "is_day"):
        assert field in JS
    assert "data.weather" in JS
    assert 'id="weatherMode"' in HTML and 'id="weatherClimate"' in HTML


def test_stream_uses_seq_cursor():
    assert "apiGet('world/stream', pidParams({ since_seq: sinceSeq })" in JS
    assert "streamSeq = Number(data.seq) || 0" in JS
    assert "loadStream(0)" in JS and "loadStream(streamSeq)" in JS
    for field in ("data.reset", "data.stream_supported", "data.snapshot", "e.type", "e.seq"):
        assert field in JS


def test_commands_catalog_rendered():
    assert "apiGet('world/commands')" in JS
    for field in ("data.commands", "data.tools", "commands_count", "tools_count", "c.aliases", "c.usage", "c.scope"):
        assert field in JS
    assert "el('commandList').innerHTML" in JS and "el('toolList').innerHTML" in JS


@pytest.mark.parametrize("marker", [
    "action: 'delete', card_id:",
    "action: 'delete', book_id:",
    "action: 'delete', entry: { uid }",
    "action: 'delete', project_id:",
    "action: 'delete_place', place_id:",
    "{ reset: true }",
    "action: 'reset'",
    "action: 'finish'",
])
def test_destructive_ops_are_confirmed(marker: str):
    idx = JS.find(marker)
    assert idx > 0, f"destructive marker not found: {marker}"
    window = JS[max(0, idx - 700):idx]
    assert "confirmDanger" in window, f"destructive op without confirmation: {marker}"


def test_confirmation_uses_shared_dialog_with_fallback():
    assert "confirmAction" in JS
    assert "from '../shared/series-ui.js'" in JS
    assert "async function confirmDanger" in JS
    assert "{ danger: true }" in JS
    assert "window.confirm" in JS
    # 外联发送/取消也要确认（状态不可逆）
    for marker in ("run('send'", "run('cancel'"):
        idx = JS.find(marker)
        assert idx > 0
        assert "confirmDanger" in JS[max(0, idx - 500):idx]


def test_delete_and_reset_buttons_exist_in_markup():
    for node_id in ("btnDeleteBook", "btnMapReset", "configReset"):
        assert f'id="{node_id}"' in HTML
    for attr in ("data-del-card", "data-del-book", "data-del-entry", "data-del-project", "data-del-outreach", "data-del-place"):
        assert attr in JS


def test_xss_guard_covers_new_renderers():
    assert "escapeHtml" in JS
    assert JS.count("escapeHtml(") >= 80
    for expr in (
        "escapeHtml(c.name", "escapeHtml(b.name", "escapeHtml(e.name", "escapeHtml(p.title",
        "escapeHtml(w.title", "escapeHtml(r.topic", "escapeHtml(p.name", "escapeHtml(msg('用法",
        "escapeHtml(cardExportJson)", "escapeHtml(data.preview", "escapeHtml(item.hint",
    ):
        assert expr in JS, f"unescaped dynamic field: {expr}"
    # 不允许把原始记录字段直接拼进 innerHTML
    assert "${p.title}" not in JS and "${c.name}" not in JS and "${e.content}" not in JS


def test_management_failures_are_isolated_per_section():
    assert "MANAGE_LOADERS" in JS and "refreshManage" in JS
    assert "await refreshManage();" in JS
    assert "manageStatus" in JS
    # 每个管理区块都有自己的状态注记，单点失败不清空整页
    for note_id in ("configStatus", "projectStatus", "worksStatus", "outreachStatus",
                    "mapStatus", "weatherStatus", "streamStatus", "commandStatus"):
        assert note_id in JS


def test_style_covers_management_components():
    for cls in (".wd-form", ".wd-check", ".wd-field", ".wd-config-group", ".wd-config-fields", ".wd-json", ".wd-detail"):
        assert cls in CSS, f"style.css missing {cls}"
    assert "textarea" in CSS
    assert 'input[type="checkbox"]' in CSS