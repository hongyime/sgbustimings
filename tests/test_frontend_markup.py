import json
import re
import unittest
from pathlib import Path


WEB_DIR = Path(__file__).resolve().parents[1] / "web"
HTML = (WEB_DIR / "index.html").read_text(encoding="utf-8")
APPROVED_DISCLAIMER = "Prediction snapshot - not vehicle location."
PROXY_LABEL = "400 m straight-line stop-access proxy"
PROXY_DISCLAIMER = ("not walking distance, network distance, catchment population, "
                    "service frequency or vehicle location")
FORBIDDEN_CLAIMS = (
    r"bus (location|position)",
    r"live bus map",
    r"where is the bus",
    r"vehicle (location|position)",
    r"bus is here",
    r"live arrivals",
    r"real-time bus (location|position)",
)


class FrontendMarkupTests(unittest.TestCase):
    def test_existing_hooks_and_api_contracts_remain(self):
        for hook in ("stats", "stopSelect", "stopFilter", "arrivals", "map", "chart", "rangeSelect", "serviceRow"):
            self.assertIn(f'id="{hook}"', HTML)
        for endpoint in ("/api/stats", "/api/stops", "/api/stops/${stopId}/arrivals", "/api/stops/${stopId}/history?service="):
            self.assertIn(endpoint, HTML)
        self.assertIn('url.searchParams.set("stop", stopId)', HTML)

    def test_wayfinding_landmarks_and_request_statuses_exist(self):
        for markup in ("<header", 'aria-label="Page sections"', '<main id="content"', 'role="status"', 'data-retry=', 'aria-live="polite"'):
            self.assertIn(markup, HTML)

    def test_system_theme_and_reduced_motion_are_supported(self):
        self.assertIn("color-scheme: light dark", HTML)
        self.assertIn("@media (prefers-color-scheme: dark)", HTML)
        self.assertIn("@media (prefers-reduced-motion: no-preference)", HTML)
        self.assertIn("@media (prefers-reduced-motion: reduce)", HTML)

    def test_explorer_is_first_navigable_section(self):
        self.assertLess(HTML.index('id="explorer"'), HTML.index('id="finder"'))
        self.assertLess(HTML.index('href="#explorer"'), HTML.index('href="#finder"'))
        for hook in ("explorerMap", "explorerDays", "explorerHint", "legendToggle",
                     "explorerLegend", "areaDetail", "areaDetailHeading", "areaList"):
            self.assertIn(f'id="{hook}"', HTML)
        for option in ('value="7"', 'value="30"', 'value="90"', 'value="365"'):
            self.assertIn(option, HTML)
        self.assertIn('aria-expanded="false" aria-controls="explorerLegend"', HTML)
        self.assertIn('aria-labelledby="areaDetailHeading"', HTML)

    def test_explorer_contract_and_url_state(self):
        self.assertIn("/api/explorer/boundary", HTML)
        self.assertIn("/api/explorer?days=", HTML)
        self.assertIn('searchParams.set("days"', HTML)
        self.assertIn('searchParams.set("area"', HTML)
        self.assertIn("AREA_DAYS = [7, 30, 90, 365]", HTML)
        self.assertIn("url.searchParams.set(\"stop\"", HTML)

    def test_explorer_has_non_map_list_and_no_auto_stop_pins(self):
        self.assertIn("Browse all planning areas as a list", HTML)
        self.assertIn('<tbody id="areaList">', HTML)
        self.assertIn('id="showStopsMap"', HTML)
        self.assertNotIn("drawMap(data.stops)", HTML)
        self.assertIn("Methodology &amp; confidence", HTML)

    def test_board_is_recorded_eta_state_view(self):
        self.assertIn(APPROVED_DISCLAIMER, HTML)
        self.assertIn('id="boardSnapshot"', HTML)
        self.assertIn('id="boardSource"', HTML)
        self.assertLess(HTML.index('id="boardMeta"'), HTML.index('id="arrivals" class="board"'))
        self.assertIn("const stamp = (iso)", HTML)
        self.assertIn("setBoardMeta(data.arrivals[0].snapshot_ts, data.source)", HTML)
        self.assertIn("setBoardMeta(null, data.source)", HTML)
        self.assertIn("setBoardMeta(null, null, true)", HTML)

    def test_no_position_or_confirmed_arrival_claims(self):
        copy = HTML.replace(APPROVED_DISCLAIMER, "").replace(PROXY_DISCLAIMER, "")
        for pattern in FORBIDDEN_CLAIMS:
            self.assertIsNone(re.search(pattern, copy, re.IGNORECASE), pattern)
        self.assertNotIn("Arrivals board", HTML)

    def test_pwa_manifest_and_service_worker_are_wired(self):
        self.assertIn('rel="manifest" href="/manifest.webmanifest"', HTML)
        self.assertIn('name="theme-color"', HTML)
        self.assertIn('register("/sw.js")', HTML)
        manifest = json.loads(
            (WEB_DIR / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["start_url"], "/")
        self.assertEqual(manifest["scope"], "/")
        self.assertEqual(manifest["display"], "standalone")
        sizes = {icon["sizes"] for icon in manifest["icons"]}
        self.assertTrue({"192x192", "512x512"} <= sizes)
        for icon_entry in manifest["icons"]:
            self.assertTrue((WEB_DIR / icon_entry["src"].lstrip("/")).exists(),
                            icon_entry["src"])

    def test_service_worker_is_cache_first_shell_and_network_first_api(self):
        sw = (WEB_DIR / "sw.js").read_text(encoding="utf-8")
        for handler in ('addEventListener("install"', 'addEventListener("activate"',
                        'addEventListener("fetch"', 'addEventListener("message"'):
            self.assertIn(handler, sw)
        self.assertIn('url.pathname.startsWith("/api/")', sw)
        self.assertIn("event.respondWith(networkFirst(request))", sw)
        self.assertIn("event.respondWith(cacheFirst(request))", sw)
        self.assertIn('headers.set("X-SGBus-Cache", "stale")', sw)
        self.assertIn("SKIP_WAITING", sw)
        self.assertNotIn("http", sw.replace("https:", ""))

    def test_saved_views_offline_badge_and_update_prompt(self):
        for hook in ("offlineBadge", "savedViewsList", "saveView", "installApp",
                     "swUpdate", "swRefresh"):
            self.assertIn(f'id="{hook}"', HTML)
        self.assertIn("SAVED_VIEWS_KEY", HTML)
        self.assertIn("localStorage", HTML)
        self.assertIn("updateOfflineBadge", HTML)
        self.assertIn("controllerchange", HTML)
        self.assertIn("beforeinstallprompt", HTML)
        self.assertIn("X-SGBus-Cache", HTML)

    def test_consistency_lab_markup_shows_states_samples_and_window(self):
        for hook in ("consistencyDays", "consistencyHint", "consistencyTable",
                     "consistencyBody"):
            self.assertIn(f'id="{hook}"', HTML)
        self.assertIn("/api/consistency?days=", HTML)
        for state in ("collecting", "preliminary", "rankings"):
            self.assertIn(state, HTML)
        self.assertIn("not actual bus arrivals or service reliability", HTML)
        self.assertIn("suppressed below", HTML)
        self.assertIn("${data.days}d", HTML)

    def test_monitoring_surface_markup_and_unavailable_reasons(self):
        for hook in ("monitoringHint", "monitoringBody"):
            self.assertIn(f'id="{hook}"', HTML)
        self.assertIn("/api/monitoring", HTML)
        for field_name in ("rate_limit", "database", "retention", "dispersion",
                           "coverage_share", "days_since_dispersion"):
            self.assertIn(field_name, HTML)
        self.assertIn("no value is estimated", HTML)

    def test_population_comparison_is_dual_vintage_and_labelled(self):
        self.assertIn('id="populationNote"', HTML)
        self.assertIn("/api/access", HTML)
        self.assertIn("Population (GHS2025/MP2019)", HTML)
        self.assertIn("Stops per 10k", HTML)
        self.assertIn("GHS2025/MP2019", HTML)
        self.assertIn("MP2019", HTML)
        self.assertIn("MP2025", HTML)
        self.assertIn('class="vintage-tag">GHS2025/MP2019 vs MP2025', HTML)
        self.assertIn("pv.source_columns", HTML)
        self.assertIn('"-" stays nil/negligible (null, never zero)', HTML)
        self.assertIn("loadAccess();", HTML)

    def test_access_failure_is_isolated_from_explorer(self):
        access_fn = HTML[HTML.index("async function loadAccess"):HTML.index("function renderLegend")]
        self.assertIn("accessError = e.message", access_fn)
        self.assertIn("The service diversity explorer is unaffected.", HTML)
        self.assertNotIn("initExplorer", access_fn)
        self.assertLess(HTML.index("initExplorer();"), HTML.index("loadAccess();"))

    def test_no_population_choropleth_keeps_service_diversity_colors(self):
        style_block = HTML[HTML.index("function areaStyle"):HTML.index("function applyExplorerStats")]
        self.assertIn("diversityColor", style_block)
        self.assertNotIn("population", style_block)

    def test_proxy_methodology_note_is_persistent_and_named(self):
        note_start = HTML.index('id="proxyNote"')
        note = HTML[note_start:HTML.index("</p>", note_start)]
        self.assertIn(PROXY_LABEL, note)
        self.assertIn("not walking distance", note)
        self.assertNotIn("<details", note)
        self.assertIn("renderProxyNote();", HTML)
        proxy_fn = HTML[HTML.index("function renderProxyNote"):HTML.index("function renderPopulationNote")]
        self.assertIn("accessError", proxy_fn)

    def test_proxy_table_and_detail_show_raw_values(self):
        for field in ("stops_with_neighbour_400m", "share_with_neighbour_400m",
                      "median_nearest_stop_m"):
            self.assertIn(field, HTML)
        self.assertIn("Stops with neighbour ≤400 m (share)", HTML)
        self.assertIn("Median nearest stop (m)", HTML)

    def test_no_proxy_or_population_choropleth(self):
        style_block = HTML[HTML.index("function areaStyle"):HTML.index("function applyExplorerStats")]
        for token in ("proxy", "median_nearest", "share_with", "stops_with_neighbour", "population"):
            self.assertNotIn(token, style_block)

    def test_single_decorative_400m_circle_for_the_selected_stop(self):
        self.assertEqual(HTML.count("L.circle("), 1)
        self.assertIn("L.circleMarker(", HTML)
        self.assertIn("radius: 400", HTML)
        self.assertIn("interactive: false", HTML)
        self.assertIn('setAttribute("aria-hidden", "true")', HTML)
        self.assertIn("window._accessCircle.remove()", HTML)
        self.assertEqual(HTML.count("window._accessCircle = circle"), 1)
        self.assertIn("updateAccessCircle();", HTML)
        self.assertIn("clearAccessCircle();", HTML)

    def test_predicted_wait_trend_is_service_scoped_and_table_first(self):
        self.assertIn("/api/stops/${stopId}/trend?service=${encodeURIComponent(service)}", HTML)
        for hook in ("trendHeading", "trendHint", "trendTable", "trendBody"):
            self.assertIn(f'id="{hook}"', HTML)
        self.assertIn("Predicted wait trend", HTML)
        self.assertIn("Select a service to see its 7-day predicted wait trend.", HTML)
        self.assertIn("Weighted average recorded ETA lead per UTC day", HTML)
        self.assertIn("recorded predictions only, not actual arrivals or reliability", HTML)
        self.assertIn("Rollup samples are hourly averages only", HTML)
        for column in ("Raw rows", "Rollup samples", "Weighted avg lead (min)"):
            self.assertIn(f">{column}</th>", HTML)
        self.assertIn("resetTrend();", HTML)
        self.assertIn("selectService(stopId, services[0])", HTML)
        arrivals_fn = HTML[HTML.index("async function loadArrivals"):HTML.index("let trendToken")]
        self.assertIn("resetTrend();", arrivals_fn)
        self.assertNotIn("loadTrend(", arrivals_fn)
        trend_fn = HTML[HTML.index("async function loadTrend"):HTML.index("async function loadChart")]
        self.assertIn("trendToken", trend_fn)
        self.assertNotIn("canvas", trend_fn)
        self.assertIn('if (action === "trend" && currentStopId && trendService)', HTML)

    def test_frequency_lab_is_hourly_prediction_availability_only(self):
        self.assertIn(
            "/api/stops/${stopId}/frequency?service=${encodeURIComponent(service)}", HTML)
        for hook in ("frequencyHeading", "frequencyHint", "frequencyTable", "frequencyBody"):
            self.assertIn(f'id="{hook}"', HTML)
        self.assertIn("Recorded prediction availability by hour", HTML)
        self.assertIn("in which UTC hours", HTML)
        for column in ("UTC hour", "Samples", "Raw rows", "Rollup samples",
                       "Active UTC days", "Avg prediction states/active day"):
            self.assertIn(f">{column}</th>", HTML)
        self.assertLess(HTML.index('id="trendHeading"'), HTML.index('id="frequencyHeading"'))
        self.assertLess(HTML.index('id="frequencyHeading"'), HTML.index('id="serviceRow"'))
        block = HTML[HTML.index('id="frequencyHeading"'):HTML.index('id="serviceRow"')]
        self.assertIn("Recorded ETA prediction states per UTC hour", block)
        self.assertIn("not actual buses, arrivals, frequency or headway", block)
        self.assertIn("Rollup samples are hourly averages only", block)
        self.assertNotIn("%", block)
        self.assertNotIn("canvas", block)
        for forbidden in ("buses per", "headway of", "average headway",
                          "schedule adherence", "on-time", "reliability"):
            self.assertNotIn(forbidden, block.lower())

    def test_frequency_fetches_only_through_service_selection(self):
        arrivals_fn = HTML[HTML.index("async function loadArrivals"):HTML.index("let trendToken")]
        self.assertIn("resetFrequency();", arrivals_fn)
        self.assertNotIn("loadFrequency(", arrivals_fn)
        select_fn = HTML[HTML.index("function selectService"):HTML.index("function trendSummary")]
        self.assertIn("loadFrequency(stopId, service)", select_fn)
        frequency_fn = HTML[HTML.index("async function loadFrequency"):HTML.index("async function loadChart")]
        self.assertIn("frequencyToken", frequency_fn)
        self.assertNotIn("canvas", frequency_fn)
        self.assertIn('if (action === "frequency" && currentStopId && frequencyService)', HTML)

    def test_no_new_map_stack(self):
        lowered = HTML.lower()
        for token in ("maplibre", "deck.gl", "pmtiles"):
            self.assertNotIn(token, lowered)


if __name__ == "__main__":
    unittest.main()
