"""Private-channel auth, broker health and an end-to-end probe for the CMS push channel.

See app/services/DashboardBroadcast.py for the channel model. Three endpoints:

* POST /gears/realtime/auth: pusher-js asks this before each private
  subscription. It is our own handler on purpose. Masonite ships one
  (Broadcast.routes() -> BroadcastingController.authorize), and it signs *any*
  channel name for *anyone*, so it must never be mounted.
* GET /gears/realtime/health (admin or super admin): one signed REST call to
  the broker. It proves the credentials and the server's outbound path, and
  says nothing about browsers.
* POST /gears/realtime/self-test (any signed-in account): sends a nonce to the
  caller's own channel. The page resolves DashboardLive.selfTest() when that
  nonce comes back over its socket, which is the browser half: TLS WebSocket,
  authorized subscription, delivery.
"""

import secrets
import time

from masonite.controllers import Controller
from masonite.request import Request
from masonite.response import Response

from app.services import DashboardBroadcast
from app.services.AjaxResponses import json_errors, json_success


def _user(request):
    try:
        return request.user() if callable(getattr(request, "user", None)) else None
    except Exception:
        return None


def _role(user):
    return (getattr(user, "role", "") or "").strip().lower() if user else ""


class RealtimeController(Controller):
    def auth(self, request: Request, response: Response):
        user = _user(request)
        channel = request.input("channel_name")
        socket_id = request.input("socket_id")

        if not DashboardBroadcast.enabled():
            return json_errors(response, ["Live updates are off."], status=503)
        if not DashboardBroadcast.valid_socket_id(socket_id):
            return json_errors(response, ["Malformed socket id."], status=422)
        # One answer for "not signed in", "wrong role" and "not your channel",
        # so the endpoint cannot be used to enumerate which channels exist.
        if not DashboardBroadcast.may_subscribe(user, channel):
            return json_errors(response, ["Not allowed."], status=403)

        try:
            signature = DashboardBroadcast.authorize(channel, socket_id)
        except Exception:
            return json_errors(response, ["Live updates are unavailable."], status=503)

        # Pusher's own wire shape ({"auth": "key:signature"}), not json_success.
        # pusher-js's stock authorizer reads exactly this, so the client can
        # drop its custom handler without a server change.
        return response.json(signature)

    def health(self, request: Request, response: Response):
        if _role(_user(request)) not in ("admin", "superadmin"):
            return json_errors(response, ["Not allowed."], status=403)

        configured = DashboardBroadcast.enabled()
        started = time.monotonic()
        reachable, channels, error = DashboardBroadcast.broker_probe()
        latency_ms = int((time.monotonic() - started) * 1000) if configured else None

        # Never a 500, and always a 200: a failing health endpoint would make
        # "the broker is down" look the same as "the app is down".
        return json_success(
            response,
            payload={
                "configured": configured,
                "broker": "self-hosted" if DashboardBroadcast.settings().get("host") else "pusher",
                "reachable": bool(reachable),
                "latency_ms": latency_ms,
                # Open private channels, as a count only: names would list who is online.
                "channels": channels,
                "error": error,
            },
        )

    def self_test(self, request: Request, response: Response):
        user = _user(request)
        user_id = getattr(user, "id", None) if user else None
        if not user_id:
            return json_errors(response, ["Not allowed."], status=403)

        nonce = secrets.token_urlsafe(16)
        delivered, error = DashboardBroadcast.selftest(user_id, nonce)
        return json_success(
            response,
            payload={
                "nonce": nonce,
                "channel": DashboardBroadcast.user_channel(user_id),
                "delivered": delivered,
                "error": error,
            },
        )
