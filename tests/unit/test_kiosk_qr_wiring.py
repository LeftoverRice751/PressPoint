"""The kiosk's QR codes come from the bundle, not from cdnjs.

Both kiosk pages that draw a QR (the campus map's route handoff and the
archives' phone strip) used to load qrcodejs from cdnjs and call a global
`QRCode`. A blocked or offline CDN then failed exactly like a server error:
"Phone link unavailable". They now import resources/js/kiosk-qr.mjs, which
bundles the `qrcode` npm package. These checks keep the CDN from creeping back.
"""

import json
import re
from pathlib import Path

from tests import TestCase

ROOT = Path(__file__).resolve().parents[2]


def _read(path):
    return (ROOT / path).read_text()


class QrIsBundledTestCase(TestCase):
    def test_no_kiosk_template_loads_qrcodejs(self):
        for path in (ROOT / "templates").rglob("*.html"):
            text = path.read_text()
            self.assertNotRegex(
                text, r"<script[^>]+qrcodejs", f"{path.relative_to(ROOT)} still loads the CDN"
            )

    def test_service_worker_allowlist_drops_the_cdn(self):
        partial = _read("templates/partials/kiosk-sw.html")
        cross_ok = re.search(r"var CROSS_OK = \[([^\]]*)\]", partial).group(1)
        self.assertNotIn("qrcodejs", cross_ok)
        self.assertIn("https://js.pusher.com/", cross_ok)

    def test_both_qr_pages_use_the_shared_renderer_and_no_global(self):
        for path in ("resources/js/kiosk-map.js", "resources/js/kiosk-archives.js"):
            source = _read(path)
            self.assertRegex(source, r"from '\./kiosk-qr\.mjs'", path)
            self.assertNotRegex(source, r"new (window\.)?QRCode\b", path)
            self.assertNotRegex(source, r"window\.QRCode", path)

    def test_qrcode_is_a_pinned_runtime_dependency(self):
        package = json.loads(_read("package.json"))
        self.assertIn("qrcode", package["dependencies"])
        lock = json.loads(_read("package-lock.json"))
        self.assertIn("node_modules/qrcode", lock["packages"])
        self.assertFalse(lock["packages"]["node_modules/qrcode"].get("dev", False))


class RouteHandoffWiringTestCase(TestCase):
    def test_kiosk_map_posts_through_the_handoff_module(self):
        source = _read("resources/js/kiosk-map.js")
        self.assertRegex(source, r"from '\./route-handoff\.mjs'")
        # The one POST lives in route-handoff.mjs, which refreshes the token
        # first, checks response.ok, and retries once after a CSRF refusal.
        self.assertNotIn("fetch('/api/route-sessions'", source)
        self.assertIn("refreshToken: refreshCsrfToken", source)

    def test_the_token_is_refreshed_when_the_page_is_shown_again(self):
        source = _read("resources/js/kiosk-map.js")
        self.assertIn("addEventListener('pageshow'", source)
        self.assertIn("visibilitychange", source)

    def test_no_handoff_log_line_prints_the_route_url(self):
        source = _read("resources/js/kiosk-map.js")
        for line in source.splitlines():
            if "console." in line and "handoff" in line:
                self.assertNotIn("qrUrl", line)
                self.assertNotIn("qr_url", line)
                self.assertNotIn("body", line)
