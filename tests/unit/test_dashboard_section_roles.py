"""Which dashboard sections each role can read, poll and be signalled about.

Three places must agree, and nothing fails loudly when they don't:
  * DashboardController.SECTION_ROLES gates the fragment HTML;
  * DashboardBroadcast.SECTION_AUDIENCE routes the push signal and filters
    stamps();
  * the page templates mark data-live-section / data-live-notice.
A section a page marks but the audience map omits is never signalled; one the
roles map omits leaks admin-only rows to any signed-in account.
"""

import re
from pathlib import Path
from unittest.mock import Mock, patch

from masonite.facades import View

from app.controllers.gears import DashboardController as DC
from app.controllers.gears.DashboardController import DashboardController
from app.services import DashboardBroadcast
from tests import TestCase
from tests.unit.test_account_templates import _EmptyBag

ROOT = Path(__file__).resolve().parents[2]


def _request(role, user_id=5):
    request = Mock()
    request.user.return_value = Mock(id=user_id, role=role)
    return request


def _fragment(section, role):
    response = Mock()
    view = Mock()
    view.render.return_value.rendered_template = "<div></div>"
    fragments = {key: (lambda *a: {}, "t", "rows") for key in DC.FRAGMENTS}
    with patch.dict(DC.FRAGMENTS, fragments), patch.object(
        DashboardController, "_stamp_for", return_value="1:x"
    ):
        DashboardController().fragment(section, view, _request(role), response)
    return response, view


class FragmentRolesTestCase(TestCase):
    def test_admin_sections_refuse_everyone_but_admin(self):
        for section in ("review", "admin-stats", "editors"):
            for role in ("editor", "superadmin", ""):
                response, view = _fragment(section, role)
                view.render.assert_not_called()
                self.assertEqual(response.json.call_args.kwargs["status"], 403, (section, role))
            _, view = _fragment(section, "admin")
            view.render.assert_called_once()

    def test_super_admin_sections_refuse_everyone_but_super_admin(self):
        for section in ("sa-stats", "sa-accounts"):
            for role in ("editor", "admin", ""):
                response, view = _fragment(section, role)
                view.render.assert_not_called()
                self.assertEqual(response.json.call_args.kwargs["status"], 403, (section, role))
            _, view = _fragment(section, " SuperAdmin ")
            view.render.assert_called_once()

    def test_notice_sections_have_no_fragment(self):
        for section in DC.NOTICE_SECTIONS:
            response, view = _fragment(section, "editor")
            view.render.assert_not_called()
            self.assertEqual(response.json.call_args.kwargs["status"], 404)

    def test_roles_map_agrees_with_the_broadcast_audience(self):
        for section in DC.STAMP_MODELS:
            audience = DashboardBroadcast.SECTION_AUDIENCE.get(section)
            self.assertIsNotNone(audience, f"{section} is never signalled")
            required = DC.SECTION_ROLES.get(section)
            if audience in ("admin", "superadmin"):
                self.assertEqual(required, audience, section)
            else:
                self.assertIsNone(required, section)


class StampsTestCase(TestCase):
    def _stamps(self, role):
        response = Mock()
        with patch.object(DashboardController, "_stamp_for", return_value="1:x"), patch(
            "app.controllers.gears.DashboardController.Notifications.unread_count", return_value=0
        ):
            DashboardController().stamps(_request(role), response)
        return set(response.json.call_args.args[0]["stamps"])

    def test_each_role_polls_only_its_own_console(self):
        editor = self._stamps("editor")
        admin = self._stamps("admin")
        superadmin = self._stamps("superadmin")

        self.assertIn("events", editor)
        self.assertIn("post-library", editor)
        self.assertIn("about-lspu", editor)
        self.assertFalse(editor & {"review", "admin-stats", "editors", "sa-stats", "sa-accounts"})

        self.assertEqual(admin, {"review", "admin-stats", "editors", "post-library"})
        self.assertEqual(superadmin, {"sa-stats", "sa-accounts", "post-library"})

    def test_composite_stamp_joins_every_table(self):
        with patch(
            "app.controllers.gears.DashboardController._section_stamp",
            side_effect=lambda model: f"{model.__name__}",
        ):
            stamp = DashboardController._stamp_for("about-lspu", None)
        self.assertEqual(stamp, "AboutSection|AboutMilestone")


class TemplatesWireEverySectionTestCase(TestCase):
    PAGES = (
        "templates/gears/dashboard.html",
        "templates/gears/admin-console.html",
        "templates/auth/super_admin.html",
    )

    def _marked(self):
        marked = set()
        for path in list(self.PAGES) + [
            str(p) for p in (ROOT / "templates/gears/partials").glob("*.html")
        ]:
            text = (ROOT / path).read_text()
            marked |= set(re.findall(r'data-live-(?:section|notice)="([^"]+)"', text))
        return marked

    def test_every_marked_section_is_stamped_and_signalled(self):
        for section in self._marked():
            self.assertIn(section, DC.STAMP_MODELS, section)
            self.assertIn(section, DashboardBroadcast.SECTION_AUDIENCE, section)

    def test_every_stamped_section_is_marked_somewhere(self):
        marked = self._marked()
        for section in DC.STAMP_MODELS:
            self.assertIn(section, marked, f"{section} is stamped but no page shows it")

    def test_notice_sections_are_notices_and_not_swapped(self):
        text = "".join(
            p.read_text() for p in (ROOT / "templates/gears/partials").glob("panel-*.html")
        )
        for section in DC.NOTICE_SECTIONS:
            self.assertIn(f'data-live-notice="{section}"', text)
            self.assertNotIn(f'data-live-section="{section}"', text)


def _account(user_id, username, role, email=None):
    user = Mock()
    user.id = user_id
    user.username = username
    user.email = email or f"{username}@example.com"
    user.role = role
    user.full_name = None
    return user


class PartialsRenderTestCase(TestCase):
    def test_super_admin_accounts_partial(self):
        html = View.render(
            "gears/partials/super-admin-accounts",
            {
                "users": [_account(2, "ann", "admin"), _account(3, "ed", "editor")],
                "bag": _EmptyBag,
            },
        ).rendered_template
        self.assertIn("ann@example.com", html)
        # The reset button is on admin rows only.
        self.assertEqual(html.count(">Reset password</button>"), 1)
        self.assertIn("ed@example.com", html)

    def test_super_admin_stats_partial(self):
        html = View.render(
            "gears/partials/super-admin-stats",
            {"admin_count": 7, "editor_count": 11, "total_news": 23},
        ).rendered_template
        for figure in (">7<", ">11<", ">23<"):
            self.assertIn(figure, html)

    def test_editors_partial(self):
        html = View.render(
            "gears/partials/editors-list",
            {"users": [_account(4, "ed", "editor")]},
        ).rendered_template
        self.assertIn("ed@example.com", html)
        self.assertIn("/users/4", html)

    def test_editor_overview_partial(self):
        html = View.render(
            "gears/partials/editor-overview",
            {
                "total_news": 9,
                "published_news": 4,
                "location_count": 37,
                "recent_articles": [
                    {"title": "Hello", "status": "published", "published_at": "", "excerpt": ""}
                ],
            },
        ).rendered_template
        for figure in (">9<", ">4<", ">37<", "Hello"):
            self.assertIn(figure, html)


class LiveTargetNestingTestCase(TestCase):
    """dashboard-live.js swaps panel.querySelector('[data-live-target]') -- a
    DESCENDANT of the data-live-section element. The admin console's two
    panels once carried data-live-target="<selector>" on the section itself;
    querySelector never matches its own element, so every refresh fetched the
    fragment and discarded it, silently, for as long as the console existed."""

    def _sections_without_target(self, text):
        from html.parser import HTMLParser

        class Walker(HTMLParser):
            VOID = {"input", "img", "br", "hr", "meta", "link", "source", "track", "wbr", "col"}

            def __init__(self):
                super().__init__()
                self.stack = []
                self.open_sections = []  # (depth, name, found)
                self.missing = []

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag in self.VOID:
                    return
                self.stack.append(tag)
                depth = len(self.stack)
                if "data-live-target" in attrs:
                    for entry in self.open_sections:
                        entry[2] = True
                if "data-live-section" in attrs:
                    self.open_sections.append([depth, attrs["data-live-section"], False])

            def handle_endtag(self, tag):
                if tag in self.VOID or not self.stack:
                    return
                depth = len(self.stack)
                while self.open_sections and self.open_sections[-1][0] == depth:
                    _, name, found = self.open_sections.pop()
                    if not found:
                        self.missing.append(name)
                self.stack.pop()

        walker = Walker()
        walker.feed(text)
        return walker.missing

    def test_every_live_section_contains_its_target(self):
        files = [ROOT / p for p in TemplatesWireEverySectionTestCase.PAGES] + list(
            (ROOT / "templates/gears/partials").glob("panel-*.html")
        )
        for path in files:
            missing = self._sections_without_target(path.read_text())
            self.assertEqual(missing, [], f"{path.name}: no data-live-target inside {missing}")

    def test_the_check_catches_the_old_admin_console_shape(self):
        old = (
            '<section data-live-section="review" data-live-target="[data-host]">'
            "<div data-host>rows</div></section>"
        )
        self.assertEqual(self._sections_without_target(old), ["review"])
