"""Every CMS write tells the open dashboards, and a refused write tells nobody.

The parity test at the bottom is the safety net. Every controller method that
tells the kiosk a section changed (KioskBroadcast.section_changed) must also
tell the CMS (DashboardBroadcast). One that told only the kiosk was the old
state of every dashboard: editors saw a change on the campus screen before they
saw it in each other's tabs.
"""

import ast
from pathlib import Path
from unittest import TestCase
from unittest.mock import Mock, patch

import pytest

from app.controllers.auth.SuperAdminController import SuperAdminController
from app.controllers.gears.NewsController import NewsController
from app.controllers.gears.ReviewController import ReviewController
from app.controllers.gears.UserController import UserController
from app.services import DashboardBroadcast, Notifications
from tests.unit.news_doubles import _mock_request, _mock_response, _where_side_effect
from tests.unit.test_review_workflow import _request, _response
from tests.unit.test_super_admin_controller import (
    _make_user,
    _mock_request as _sa_request,
    _mock_response as _sa_response,
)

ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.usefixtures("actor_may_change_any_story", "preview_already_read")


def _spy():
    return patch("app.services.DashboardBroadcast.changed")


def _sections(spy):
    return [(set(c.args), list(c.kwargs.get("user_ids", ()))) for c in spy.call_args_list]


class PostsTestCase(TestCase):
    def _decide(self, method, status="review", **request_kwargs):
        record = Mock(id=11, status=status, title="Campus story", author_id=5)
        record.rejection_reason = None
        with patch("app.controllers.gears.ReviewController.News.where") as where, patch(
            "app.controllers.gears.ReviewController.Cache"
        ), patch("app.controllers.gears.ReviewController.Notifications"), _spy() as spy:
            where.return_value.first.return_value = record
            getattr(ReviewController(), method)(
                _request(role="admin", params={"id": "11"}, **request_kwargs), _response()
            )
        return spy

    def test_approve_and_reject_signal_the_queue_tiles_and_author(self):
        for method, kwargs in (("approve", {}), ("reject", {"inputs": {"reason": "Source?"}})):
            spy = self._decide(method, **kwargs)
            self.assertEqual(
                _sections(spy), [(set(DashboardBroadcast.POST_SECTIONS), [5])], method
            )

    def test_a_refused_decision_signals_nothing(self):
        self._decide("approve", status="published").assert_not_called()

    def test_destroy_signals_the_post_sections(self):
        record = Mock(id=42, image=None, author_id=8)
        with patch(
            "app.controllers.gears.NewsController.News.where",
            side_effect=_where_side_effect({42: record}),
        ), patch("app.controllers.gears.NewsController.Cache"), _spy() as spy:
            NewsController().destroy(_mock_request(params={"id": "42"}), _mock_response())
        self.assertEqual(_sections(spy), [(set(DashboardBroadcast.POST_SECTIONS), [8])])

    def test_a_refused_destroy_signals_nothing(self):
        with patch(
            "app.controllers.gears.NewsController.News.where",
            side_effect=_where_side_effect({}),
        ), _spy() as spy:
            NewsController().destroy(_mock_request(params={"id": "42"}), _mock_response())
        spy.assert_not_called()


class NotificationsTestCase(TestCase):
    def test_a_written_notification_signals_its_recipient_only(self):
        with patch(
            "app.services.Notifications.Notification.create", return_value=Mock()
        ), _spy() as spy:
            Notifications.notify(7, "news.approved", "Published")
        spy.assert_called_once_with("notifications", user_ids=[7])

    def test_a_failed_write_signals_nothing(self):
        with patch(
            "app.services.Notifications.Notification.create", side_effect=RuntimeError
        ), _spy() as spy:
            self.assertIsNone(Notifications.notify(7, "news.approved", "Published"))
        spy.assert_not_called()


class AccountsTestCase(TestCase):
    def test_removing_an_editor_signals_the_account_lists(self):
        editor = Mock(id=3, username="ed", role="editor")
        request = Mock()
        request.param.return_value = 3
        with patch(
            "app.controllers.gears.UserController.User.find", return_value=editor
        ), _spy() as spy:
            UserController().destroy(request, Mock())
        self.assertEqual(_sections(spy), [(set(DashboardBroadcast.ACCOUNT_SECTIONS), [])])

    def test_a_refused_removal_signals_nothing(self):
        admin = Mock(id=3, username="ann", role="admin")
        request = Mock()
        request.param.return_value = 3
        with patch(
            "app.controllers.gears.UserController.User.find", return_value=admin
        ), _spy() as spy:
            UserController().destroy(request, Mock())
        spy.assert_not_called()

    def test_super_admin_delete_signals_and_a_peer_delete_does_not(self):
        target = _make_user(2, "ann", "ann@example.com", "admin")
        response, _ = _sa_response()
        with patch(
            "app.controllers.auth.SuperAdminController.User.find", return_value=target
        ), _spy() as spy:
            SuperAdminController().destroy(_sa_request(param_id=2), response)
        self.assertEqual(_sections(spy), [(set(DashboardBroadcast.ACCOUNT_SECTIONS), [])])

        peer = _make_user(1, "root", "root@example.com", "superadmin")
        with patch(
            "app.controllers.auth.SuperAdminController.User.find", return_value=peer
        ), _spy() as spy:
            SuperAdminController().destroy(_sa_request(param_id=1), response)
        spy.assert_not_called()

    def test_account_sections_reach_both_consoles(self):
        audiences = {
            DashboardBroadcast.SECTION_AUDIENCE[s] for s in DashboardBroadcast.ACCOUNT_SECTIONS
        }
        self.assertEqual(audiences, {"admin", "superadmin"})


class SaveIsNeverFailedByTheBrokerTestCase(TestCase):
    def test_a_broker_exception_does_not_reach_the_save(self):
        """End to end through the real changed(): delivery blows up, the delete
        still answers success."""
        record = Mock(id=42, image=None, author_id=8)
        response = _mock_response()
        with patch(
            "app.controllers.gears.NewsController.News.where",
            side_effect=_where_side_effect({42: record}),
        ), patch("app.controllers.gears.NewsController.Cache"), patch(
            "app.services.DashboardBroadcast.enabled", return_value=True
        ), patch(
            "app.services.DashboardBroadcast._deliver", side_effect=ConnectionError("down")
        ), patch(
            "app.services.DashboardBroadcast._log"
        ) as log:
            NewsController().destroy(_mock_request(params={"id": "42"}), response)
        log.assert_called_once()
        self.assertFalse(response.json.call_args is None and response.redirect.call_args is None)


def _methods_calling(tree, attribute_owner, names):
    """{ClassName.method} for every method whose body calls attribute_owner.<name>."""
    found = set()
    for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
        for fn in [n for n in cls.body if isinstance(n, ast.FunctionDef)]:
            for node in ast.walk(fn):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in names
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == attribute_owner
                ):
                    found.add(f"{cls.name}.{fn.name}")
    return found


class ParityTestCase(TestCase):
    def test_every_kiosk_signal_has_a_dashboard_signal(self):
        for path in (ROOT / "app/controllers").rglob("*.py"):
            tree = ast.parse(path.read_text())
            kiosk = _methods_calling(tree, "KioskBroadcast", {"section_changed"})
            # Module-level helpers (AboutController._about_changed) count for
            # every method that calls them; check the helper itself instead.
            helpers = {
                fn.name
                for fn in tree.body
                if isinstance(fn, ast.FunctionDef)
                and any(
                    isinstance(n, ast.Attribute) and n.attr == "section_changed"
                    for n in ast.walk(fn)
                )
            }
            for helper in helpers:
                fn = next(
                    f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == helper
                )
                self.assertTrue(
                    any(
                        isinstance(n, ast.Name) and n.id == "DashboardBroadcast"
                        for n in ast.walk(fn)
                    ),
                    f"{path.name}:{helper} tells the kiosk but not the CMS",
                )
            dashboard = _methods_calling(
                tree, "DashboardBroadcast", {"changed", "post_changed", "accounts_changed"}
            )
            missing = kiosk - dashboard
            self.assertFalse(missing, f"{path.name}: tells the kiosk but not the CMS: {missing}")
