"""InvalidCSRFTokenHandler: JSON for fetch() callers, a redirect for forms.

The kiosk map's route-session POST used to get the form treatment: a 302 to
the Referer, which fetch() follows to an HTML page, which response.json() then
fails to parse. The kiosk could not tell "my token went stale, refresh and try
again" from any other failure, and showed "Phone link unavailable" on every tap
until the page reloaded.

The protection itself does not change: the token is still refused, and both
cookies are still cleared so the next request mints a fresh matching pair.
"""

from unittest.mock import Mock

from app.exceptions.InvalidCSRFTokenHandler import InvalidCSRFTokenHandler
from app.middlewares.VerifyCsrfToken import VerifyCsrfToken
from tests import TestCase


def _handler(headers):
    request = Mock()
    request.header.side_effect = lambda name: headers.get(name)
    response = Mock()
    app = Mock()
    app.make.side_effect = lambda key: {"request": request, "response": response}[key]
    return InvalidCSRFTokenHandler(app), response


class JsonCallerTestCase(TestCase):
    def test_a_json_caller_gets_419_json_and_fresh_cookies(self):
        handler, response = _handler({"Accept": "application/json", "Host": "kiosk"})
        handler.handle(Exception("Invalid CSRF Token"))

        response.json.assert_called_once()
        body = response.json.call_args.args[0]
        self.assertEqual(response.json.call_args.kwargs["status"], 419)
        self.assertEqual(body["ok"], False)
        self.assertEqual(body["error"], "csrf")
        response.redirect.assert_not_called()
        deleted = {c.args[0] for c in response.delete_cookie.call_args_list}
        self.assertEqual(deleted, {"SESSID", "csrf_token"})

    def test_x_requested_with_counts_as_json(self):
        handler, response = _handler({"X-Requested-With": "XMLHttpRequest"})
        handler.handle(Exception())
        self.assertEqual(response.json.call_args.kwargs["status"], 419)

    def test_a_form_post_still_redirects_back(self):
        handler, response = _handler(
            {"Referer": "https://presspoint-gears.me/login", "Host": "presspoint-gears.me"}
        )
        handler.handle(Exception())
        response.json.assert_not_called()
        self.assertEqual(response.redirect.call_args.kwargs["url"], "/login")
        response.with_errors.assert_called_once()


class RouteSessionsStayProtectedTestCase(TestCase):
    def test_route_session_post_is_not_exempt(self):
        """The fix is on the client and in the failure response, never an exemption."""
        middleware = VerifyCsrfToken()
        request = Mock()
        request.contains.side_effect = lambda pattern: __import__("re").match(
            pattern, "/api/route-sessions"
        ) is not None
        self.assertFalse(middleware.in_exempt(request))

    def test_the_finish_exemption_does_not_cover_creation(self):
        import re

        self.assertIsNone(
            next(
                (p for p in VerifyCsrfToken.exempt if re.match(p, "/api/route-sessions")),
                None,
            )
        )
