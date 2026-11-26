"""RealtimeController: channel authorization, broker health, end-to-end probe.

The auth endpoint is the only thing standing between a browser and a private
channel, so its matrix is spelled out role by role rather than sampled.
"""

from pathlib import Path
from unittest.mock import Mock, patch

from app.controllers.gears.RealtimeController import RealtimeController
from tests import TestCase

ROOT = Path(__file__).resolve().parents[2]
MODULE = "app.controllers.gears.RealtimeController"
SOCKET = "1234.5678"


def _request(role="editor", user_id=5, inputs=None, signed_in=True):
    inputs = inputs if inputs is not None else {}
    request = Mock()
    request.input.side_effect = lambda key, default=None: inputs.get(key, default)
    request.user.return_value = Mock(id=user_id, role=role) if signed_in else None
    return request


def _status(response):
    call = response.json.call_args
    return call.kwargs.get("status", 200)


class AuthMatrixTestCase(TestCase):
    def _auth(self, channel, role="editor", user_id=5, socket=SOCKET, signed_in=True):
        response = Mock()
        inputs = {"channel_name": channel, "socket_id": socket}
        with patch(f"{MODULE}.DashboardBroadcast.enabled", return_value=True), patch(
            f"{MODULE}.DashboardBroadcast.authorize", return_value={"auth": "key:sig"}
        ) as authorize:
            RealtimeController().auth(_request(role, user_id, inputs, signed_in), response)
        return response, authorize

    def test_matrix(self):
        cases = [
            # (role, channel, allowed)
            ("editor", "private-gears-staff", True),
            ("editor", "private-user-5", True),
            ("editor", "private-user-6", False),
            ("editor", "private-gears-admin", False),
            ("editor", "private-gears-superadmin", False),
            ("admin", "private-gears-admin", True),
            ("admin", "private-gears-superadmin", False),
            ("admin", "private-user-5", True),
            ("admin", "private-user-1", False),
            ("superadmin", "private-gears-superadmin", True),
            ("superadmin", "private-gears-admin", False),
            ("superadmin", "private-user-5", True),
            ("editor", "presence-gears-staff", False),
            ("admin", "kiosk-content", False),
            ("admin", "", False),
        ]
        for role, channel, allowed in cases:
            response, authorize = self._auth(channel, role=role)
            if allowed:
                authorize.assert_called_once_with(channel, SOCKET)
                response.json.assert_called_once_with({"auth": "key:sig"})
            else:
                authorize.assert_not_called()
                self.assertEqual(_status(response), 403, (role, channel))

    def test_guest_is_refused(self):
        response, authorize = self._auth("private-gears-staff", signed_in=False)
        authorize.assert_not_called()
        self.assertEqual(_status(response), 403)

    def test_malformed_socket_id_is_refused_before_signing(self):
        for socket in (None, "", "abc", "1.2.3", "1234.5678:x", "1234.5678\n"):
            response, authorize = self._auth("private-gears-staff", socket=socket)
            authorize.assert_not_called()
            self.assertEqual(_status(response), 422, repr(socket))

    def test_refused_when_realtime_is_off(self):
        response = Mock()
        inputs = {"channel_name": "private-gears-staff", "socket_id": SOCKET}
        with patch(f"{MODULE}.DashboardBroadcast.enabled", return_value=False):
            RealtimeController().auth(_request(inputs=inputs), response)
        self.assertEqual(_status(response), 503)

    def test_a_signing_failure_is_a_503_not_a_500(self):
        response = Mock()
        inputs = {"channel_name": "private-gears-staff", "socket_id": SOCKET}
        with patch(f"{MODULE}.DashboardBroadcast.enabled", return_value=True), patch(
            f"{MODULE}.DashboardBroadcast.authorize", side_effect=ValueError("bad")
        ):
            RealtimeController().auth(_request(inputs=inputs), response)
        self.assertEqual(_status(response), 503)


class HealthTestCase(TestCase):
    def _health(self, role, probe=(True, 3, None), enabled=True):
        response = Mock()
        with patch(f"{MODULE}.DashboardBroadcast.enabled", return_value=enabled), patch(
            f"{MODULE}.DashboardBroadcast.broker_probe", return_value=probe
        ) as broker_probe, patch(
            f"{MODULE}.DashboardBroadcast.settings", return_value={"host": None}
        ):
            RealtimeController().health(_request(role=role), response)
        return response, broker_probe

    def test_editor_is_refused(self):
        response, probe = self._health("editor")
        probe.assert_not_called()
        self.assertEqual(_status(response), 403)

    def test_admin_and_superadmin_get_a_count_and_nothing_secret(self):
        for role in ("admin", "superadmin"):
            response, _ = self._health(role)
            body = response.json.call_args.args[0]
            self.assertEqual(_status(response), 200)
            self.assertEqual(
                set(body),
                {"ok", "configured", "broker", "reachable", "latency_ms", "channels", "error"},
            )
            self.assertTrue(body["reachable"])
            self.assertEqual(body["channels"], 3)
            self.assertEqual(body["broker"], "pusher")

    def test_an_unreachable_broker_is_a_200_with_reachable_false(self):
        """The health endpoint itself must stay up while the broker is down, or
        the check cannot tell 'broker down' from 'app down'."""
        response, _ = self._health("admin", probe=(False, None, "ConnectTimeout"))
        body = response.json.call_args.args[0]
        self.assertEqual(_status(response), 200)
        self.assertFalse(body["reachable"])
        self.assertEqual(body["error"], "ConnectTimeout")

    def test_self_hosted_is_reported_without_the_host(self):
        response = Mock()
        with patch(f"{MODULE}.DashboardBroadcast.enabled", return_value=True), patch(
            f"{MODULE}.DashboardBroadcast.broker_probe", return_value=(True, 0, None)
        ), patch(
            f"{MODULE}.DashboardBroadcast.settings", return_value={"host": "ws.internal.example"}
        ):
            RealtimeController().health(_request(role="admin"), response)
        body = response.json.call_args.args[0]
        self.assertEqual(body["broker"], "self-hosted")
        self.assertNotIn("ws.internal.example", repr(body))


class SelfTestTestCase(TestCase):
    def test_probe_goes_to_the_callers_own_channel(self):
        response = Mock()
        with patch(f"{MODULE}.DashboardBroadcast.selftest", return_value=(True, None)) as selftest:
            RealtimeController().self_test(_request(role="editor", user_id=9), response)
        user_id, nonce = selftest.call_args.args
        self.assertEqual(user_id, 9)
        self.assertGreaterEqual(len(nonce), 16)
        body = response.json.call_args.args[0]
        self.assertEqual(body["nonce"], nonce)
        self.assertEqual(body["channel"], "private-user-9")
        self.assertTrue(body["delivered"])

    def test_guest_is_refused(self):
        response = Mock()
        with patch(f"{MODULE}.DashboardBroadcast.selftest") as selftest:
            RealtimeController().self_test(_request(signed_in=False), response)
        selftest.assert_not_called()
        self.assertEqual(_status(response), 403)


class RoutesTestCase(TestCase):
    def test_routes_are_signed_in_and_the_auth_ones_throttled(self):
        source = (ROOT / "routes/dashboard.py").read_text()
        for path in ("/gears/realtime/auth", "/gears/realtime/self-test"):
            line = next(line for line in source.splitlines() if f'"{path}"' in line)
            self.assertIn('"auth"', line)
            self.assertIn('"throttle:realtime-auth"', line)
        health = next(line for line in source.splitlines() if '"/gears/realtime/health"' in line)
        self.assertIn('"auth"', health)

    def test_masonite_broadcast_routes_are_never_mounted(self):
        """Upstream's BroadcastingController.authorize signs any channel for anyone."""
        for path in (ROOT / "routes").glob("*.py"):
            text = path.read_text()
            self.assertNotIn("Broadcast.routes", text, path.name)
            self.assertNotIn("BroadcastingController", text, path.name)
