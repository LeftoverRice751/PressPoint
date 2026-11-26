"""DashboardBroadcast: the CMS-side change signal.

What these pin down:
  * the payload is a list of section names and nothing else -- the channels are
    private, but a signal that carried titles or names would still be one more
    copy of CMS content sitting at a third party;
  * each section goes only to the channel whose subscribers may see it;
  * a broker outage is swallowed, logged without the request URL (the Pusher
    REST URL carries the auth signature), and never raises into a save.
"""

from types import SimpleNamespace
from unittest.mock import patch

from app.services import DashboardBroadcast
from tests import TestCase


def _configured():
    return patch("app.services.DashboardBroadcast.enabled", return_value=True)


class SectionRoutingTestCase(TestCase):
    def test_payload_is_section_names_only_and_split_by_channel(self):
        with _configured(), patch("app.services.DashboardBroadcast._deliver") as deliver:
            sent = DashboardBroadcast.changed("review", "events", "post-library", user_ids=[7])

        self.assertTrue(sent)
        batch = deliver.call_args.args[0]
        by_channel = {item["channel"]: item for item in batch}
        self.assertEqual(
            set(by_channel),
            {"private-gears-admin", "private-gears-staff", "private-user-7"},
        )
        for item in batch:
            self.assertEqual(item["name"], DashboardBroadcast.EVENT)
            self.assertEqual(set(item["data"]), {"sections"})
        self.assertEqual(by_channel["private-gears-admin"]["data"], {"sections": ["review"]})
        self.assertEqual(by_channel["private-gears-staff"]["data"], {"sections": ["events"]})
        self.assertEqual(by_channel["private-user-7"]["data"], {"sections": ["post-library"]})

    def test_user_sections_fan_out_to_each_user_and_skip_missing_ids(self):
        with _configured(), patch("app.services.DashboardBroadcast._deliver") as deliver:
            DashboardBroadcast.changed("notifications", user_ids=[3, None, 0, "4", 3])

        channels = sorted(item["channel"] for item in deliver.call_args.args[0])
        self.assertEqual(channels, ["private-user-3", "private-user-4"])

    def test_user_section_without_a_user_sends_nothing(self):
        with _configured(), patch("app.services.DashboardBroadcast._deliver") as deliver:
            self.assertFalse(DashboardBroadcast.changed("post-library"))
        deliver.assert_not_called()

    def test_unknown_sections_are_dropped(self):
        with _configured(), patch("app.services.DashboardBroadcast._deliver") as deliver:
            self.assertFalse(DashboardBroadcast.changed("no-such-section"))
        deliver.assert_not_called()

    def test_superadmin_sections_go_to_the_superadmin_channel(self):
        with _configured(), patch("app.services.DashboardBroadcast._deliver") as deliver:
            DashboardBroadcast.changed("sa-accounts", "sa-stats", "editors")

        by_channel = {i["channel"]: i["data"]["sections"] for i in deliver.call_args.args[0]}
        self.assertEqual(by_channel["private-gears-superadmin"], ["sa-accounts", "sa-stats"])
        self.assertEqual(by_channel["private-gears-admin"], ["editors"])

    def test_every_section_has_exactly_one_audience(self):
        for section, audience in DashboardBroadcast.SECTION_AUDIENCE.items():
            self.assertIn(audience, {"staff", "admin", "superadmin", "user"}, section)


class BestEffortTestCase(TestCase):
    def test_disabled_sends_nothing(self):
        with patch("app.services.DashboardBroadcast.enabled", return_value=False), patch(
            "app.services.DashboardBroadcast._deliver"
        ) as deliver:
            self.assertFalse(DashboardBroadcast.changed("events"))
        deliver.assert_not_called()

    def test_kill_switch_disables_even_with_credentials(self):
        with patch("app.services.DashboardBroadcast.pusher_configured", return_value=True), patch(
            "app.services.DashboardBroadcast.config",
            side_effect=lambda key, default=None: (
                False if key == "broadcast.dashboard_realtime" else default
            ),
        ):
            self.assertFalse(DashboardBroadcast.enabled())

    def test_delivery_failure_is_swallowed_and_logged_without_the_url(self):
        class PusherDown(Exception):
            pass

        error = PusherDown(
            "HTTPSConnectionPool(host='api-ap1.pusher.com'): /apps/1/batch_events"
            "?auth_key=k&auth_signature=deadbeef"
        )
        with _configured(), patch(
            "app.services.DashboardBroadcast._deliver", side_effect=error
        ), patch("app.services.DashboardBroadcast._log") as log:
            # changed() reports that a delivery was dispatched; the outcome is
            # the background thread's business, so it cannot fail the caller.
            DashboardBroadcast.changed("events")

        message = log.call_args.args[0]
        self.assertIn("PusherDown", message)
        self.assertNotIn("auth_signature", message)
        self.assertNotIn("deadbeef", message)

    def test_status_code_is_reported_when_the_broker_answers(self):
        error = Exception("bad")
        error.status_code = 401
        with _configured(), patch(
            "app.services.DashboardBroadcast._deliver", side_effect=error
        ), patch("app.services.DashboardBroadcast._log") as log:
            DashboardBroadcast.changed("events")
        self.assertIn("401", log.call_args.args[0])

    def test_delivery_runs_off_the_request_thread_outside_tests(self):
        started = []

        class FakeThread:
            def __init__(self, target, args, daemon, name):
                started.append((target, args, daemon))

            def start(self):
                pass

        with _configured(), patch.object(DashboardBroadcast, "RUN_INLINE", False), patch(
            "app.services.DashboardBroadcast.threading.Thread", FakeThread
        ), patch("app.services.DashboardBroadcast._deliver") as deliver:
            self.assertTrue(DashboardBroadcast.changed("events"))

        self.assertEqual(len(started), 1)
        self.assertTrue(started[0][2], "thread must be a daemon")
        deliver.assert_not_called()  # the fake thread never ran it


class ClientSettingsTestCase(TestCase):
    def test_client_is_built_with_a_short_timeout(self):
        settings = {
            "app_id": "1",
            "client": "key",
            "secret": "s",
            "cluster": "ap1",
            "host": None,
            "port": None,
            "ssl": False,
        }
        with patch("app.services.DashboardBroadcast.pusher.Pusher") as Pusher:
            DashboardBroadcast._client(settings)
        kwargs = Pusher.call_args.kwargs
        self.assertEqual(kwargs["timeout"], DashboardBroadcast.TIMEOUT_SECONDS)
        self.assertLessEqual(DashboardBroadcast.TIMEOUT_SECONDS, 3)
        self.assertEqual(kwargs["cluster"], "ap1")


class ChannelPolicyTestCase(TestCase):
    def _user(self, role, id=5):
        return SimpleNamespace(id=id, role=role)

    def test_editor_may_subscribe_to_staff_and_own_channel_only(self):
        editor = self._user("editor")
        self.assertTrue(DashboardBroadcast.may_subscribe(editor, "private-gears-staff"))
        self.assertTrue(DashboardBroadcast.may_subscribe(editor, "private-user-5"))
        self.assertFalse(DashboardBroadcast.may_subscribe(editor, "private-user-6"))
        self.assertFalse(DashboardBroadcast.may_subscribe(editor, "private-gears-admin"))
        self.assertFalse(DashboardBroadcast.may_subscribe(editor, "private-gears-superadmin"))

    def test_admin_and_superadmin_are_matched_exactly(self):
        admin = self._user(" Admin ")
        superadmin = self._user("superadmin")
        self.assertTrue(DashboardBroadcast.may_subscribe(admin, "private-gears-admin"))
        self.assertFalse(DashboardBroadcast.may_subscribe(admin, "private-gears-superadmin"))
        self.assertTrue(DashboardBroadcast.may_subscribe(superadmin, "private-gears-superadmin"))
        # The admin middleware lets only role == admin through /users; a
        # superadmin cannot open that page, so it gets no admin signals either.
        self.assertFalse(DashboardBroadcast.may_subscribe(superadmin, "private-gears-admin"))

    def test_malformed_and_foreign_channel_names_are_refused(self):
        admin = self._user("admin")
        for name in (
            "",
            None,
            "kiosk-content",
            "presence-gears-admin",
            "private-gears-admins",
            "private-gears-admin ",
            "private-user-",
            "private-user-5x",
            "private-user-05",
            "private-encrypted-user-5",
        ):
            self.assertFalse(DashboardBroadcast.may_subscribe(admin, name), repr(name))

    def test_nobody_signed_in_may_subscribe_to_nothing(self):
        self.assertFalse(DashboardBroadcast.may_subscribe(None, "private-gears-staff"))
        self.assertFalse(
            DashboardBroadcast.may_subscribe(
                SimpleNamespace(id=None, role="editor"), "private-user-0"
            )
        )

    def test_page_channels_follow_the_surface_each_role_reaches(self):
        self.assertEqual(
            DashboardBroadcast.channels_for(self._user("editor")),
            ["private-gears-staff", "private-user-5"],
        )
        self.assertEqual(
            DashboardBroadcast.channels_for(self._user("admin")),
            ["private-gears-admin", "private-user-5"],
        )
        self.assertEqual(
            DashboardBroadcast.channels_for(self._user("superadmin")),
            ["private-gears-superadmin", "private-user-5"],
        )
        self.assertEqual(DashboardBroadcast.channels_for(None), [])

    def test_every_offered_channel_is_one_the_policy_allows(self):
        for role in ("editor", "admin", "superadmin"):
            user = self._user(role)
            for channel in DashboardBroadcast.channels_for(user):
                self.assertTrue(DashboardBroadcast.may_subscribe(user, channel), (role, channel))


class ClientConfigTestCase(TestCase):
    SETTINGS = {
        "app_id": "123",
        "client": "public-key",
        "key": "public-key",
        "secret": "TOP-SECRET",
        "cluster": "ap1",
        "host": None,
        "port": None,
    }

    def _config(self, role="editor", enabled=True):
        request = SimpleNamespace(user=lambda: SimpleNamespace(id=5, role=role))
        with patch("app.services.DashboardBroadcast.enabled", return_value=enabled), patch(
            "app.services.DashboardBroadcast.settings", return_value=dict(self.SETTINGS)
        ), patch("masonite.facades.Request", request):
            return DashboardBroadcast.client_config()

    def test_page_gets_the_public_key_and_its_channels_never_the_secret(self):
        config = self._config("admin")
        self.assertEqual(config["key"], "public-key")
        self.assertEqual(config["channels"], ["private-gears-admin", "private-user-5"])
        self.assertEqual(config["auth_url"], "/gears/realtime/auth")
        self.assertNotIn("TOP-SECRET", repr(config))
        self.assertNotIn("123", repr(config))  # the app id is not needed client-side

    def test_disabled_or_signed_out_pages_are_poll_only(self):
        self.assertEqual(self._config(enabled=False), {})
        with patch("app.services.DashboardBroadcast.enabled", return_value=True), patch(
            "masonite.facades.Request", SimpleNamespace(user=lambda: None)
        ):
            self.assertEqual(DashboardBroadcast.client_config(), {})

    def test_shell_only_emits_the_attributes_inside_the_guard(self):
        from pathlib import Path

        shell = (Path(__file__).resolve().parents[2] / "templates/gears/shell.html").read_text()
        guard = shell.index("{%- if realtime %}")
        end = shell.index("{%- endif %}", guard)
        for attribute in ("data-realtime-key", "data-realtime-channels", "data-realtime-auth-url"):
            position = shell.index(attribute + "=\"")
            self.assertTrue(guard < position < end, attribute)
        self.assertNotIn("secret", shell[guard:end])
