"""Console layout and dashboard inventory contracts."""

import pytest

from .test_console_browser import _launch_browser, console_server as console_server, sync_playwright


@pytest.mark.parametrize(
    ("viewport_name", "width", "height"),
    [
        ("mobile-375", 375, 667),
        ("mobile-390", 390, 844),
        ("tablet-768", 768, 1024),
        ("tablet-820", 820, 1180),
        ("desktop-1280", 1280, 800),
        ("desktop-1440", 1440, 1000),
    ],
)
@pytest.mark.parametrize("theme", ["day", "night"])
def test_all_viewports_no_horizontal_overflow_and_touch_targets(
    console_server, viewport_name, width, height, theme
):
    with sync_playwright() as pw:
        try:
            browser = _launch_browser(pw)
        except Exception as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page(viewport={"width": width, "height": height})
        page.on("console", lambda msg: print(f"BROWSER LOG: {msg.text}"))
        page.on("pageerror", lambda err: print(f"PAGE ERROR: {err}"))
        page.add_init_script(f"""
            window.addEventListener("DOMContentLoaded", () => {{
                document.documentElement.setAttribute("data-ui-theme", "{theme}");
            }});
            window.confirm = () => true;
            window.AstrBotPluginPage = {{
              t: (_key, fallback) => fallback,
              apiGet: async (endpoint) => {{
                if (endpoint === "presets") return {{status:"ok", ok:true, data:{{presets:{{active:{{changes:{{}}}}}}}}}};
                if (endpoint === "session") return {{status:"ok", ok:true, data:{{
                  session_key:"mock:GroupMessage:g1", session_id:"g1", group_id:"g1", mode:"chill_fade", content_redacted:true,
                  nodes:[], dag_nodes:0, unique_speakers:1, cooling:false, cooling_remaining:0
                }}}};
                return {{status:"ok", ok:true, data:{{
                  enabled:true, pipeline_mode:"filter", takeover_all:true, takeover_groups:[],
                  live_count:1, cooling_count:0, pending_count:0, shadow_mode:false, console_show_message_content:false,
                  sessions:[{{session_key:"mock:GroupMessage:g1", session_id:"g1", group_id:"g1", takeover:true, mode:"chill_fade", mpm:1}}],
                  integrations: {{schema_version:1,
                    companions:["fish_heart","livingmemory","visual_media"].map(id=>({{id,state:"ready"}})),
                    internal:["learning","horizons","world"].map(id=>({{id,state:"ready"}}))}}
                }}}};
              }},
              apiPost: async () => ({{status:"ok", ok:true, data:{{saved:true}}}})
            }};
        """)
        page.goto(console_server)
        page.locator("#channelList .channel").first.click()
        page.locator("#roomView").wait_for(state="visible")
        page.locator("#tab-integrations").click()
        page.locator("#integrationPanel").wait_for(state="visible")

        assert page.locator("#integrationStatus").inner_text() == "全部就绪"
        assert page.locator(".inventory-card").count() == 7

        # 1. Assert no horizontal overflow
        dims = page.evaluate("""() => ({
            vw: window.innerWidth,
            docScroll: document.documentElement.scrollWidth,
            bodyScroll: document.body ? document.body.scrollWidth : 0
        })""")
        assert dims["docScroll"] <= dims["vw"] + 1, f"Document overflow on {viewport_name}: {dims}"
        assert dims["bodyScroll"] <= dims["vw"] + 1, f"Body overflow on {viewport_name}: {dims}"

        # 2. Check touch targets >= 44px for key interactive controls
        controls = [
            "#btnRefresh",
            "#btnCool",
            "#btnReset",
            "#btnPreset",
            "#presetSelect",
            "#tab-integrations",
            "#readAirPanel > summary",
            "#sessionFilter",
        ]
        for sel in controls:
            loc = page.locator(sel).first
            if loc.is_visible():
                box = loc.bounding_box()
                assert box is not None, f"No bounding box for {sel}"
                assert box["height"] >= 44, f"{sel} height {box['height']} < 44 on {viewport_name}"
                assert box["width"] >= 44, f"{sel} width {box['width']} < 44 on {viewport_name}"

        browser.close()


def test_extreme_narrow_320px_viewport_no_overflow_and_single_column_stats(console_server):
    """Viewports at 320px (smart watch / split window) must have zero overflow and single-column stats."""
    with sync_playwright() as pw:
        browser = _launch_browser(pw)
        page = browser.new_page(viewport={"width": 320, "height": 568})
        page.goto(console_server)
        page.locator("#tab-integrations").click()
        page.locator("#integrationPanel").wait_for(state="visible")

        dims = page.evaluate("""() => ({
            vw: window.innerWidth,
            docScroll: document.documentElement.scrollWidth,
            bodyScroll: document.body ? document.body.scrollWidth : 0
        })""")
        assert dims["docScroll"] <= dims["vw"] + 1, f"Overflow doc at 320px: {dims}"
        assert dims["bodyScroll"] <= dims["vw"] + 1, f"Overflow body at 320px: {dims}"

        # Stat cards should be in a single column at <= 360px
        stats_cols = page.locator(".stats").first.evaluate(
            "el => window.getComputedStyle(el).gridTemplateColumns.split(' ').length"
        )
        assert stats_cols == 1, f"Expected 1 column for .stats at 320px, got {stats_cols}"
        browser.close()
