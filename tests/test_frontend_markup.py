import re
import unittest
from pathlib import Path


WEB_DIR = Path(__file__).resolve().parents[1] / "web"
HTML = (WEB_DIR / "index.html").read_text(encoding="utf-8")
APPROVED_DISCLAIMER = "Prediction snapshot - not vehicle location."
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
        copy = HTML.replace(APPROVED_DISCLAIMER, "")
        for pattern in FORBIDDEN_CLAIMS:
            self.assertIsNone(re.search(pattern, copy, re.IGNORECASE), pattern)
        self.assertNotIn("Arrivals board", HTML)

    def test_pwa_remains_absent(self):
        self.assertNotIn('rel="manifest"', HTML)
        self.assertNotIn("serviceWorker", HTML)
        for name in ("manifest.json", "manifest.webmanifest", "sw.js", "service-worker.js"):
            self.assertFalse((WEB_DIR / name).exists(), name)


if __name__ == "__main__":
    unittest.main()
