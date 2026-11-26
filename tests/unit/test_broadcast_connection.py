"""Every Pusher broadcast opens its own connection.

The upstream driver keeps one requests.Session per gunicorn worker. A broadcast
is rare, so that connection sits quiet between saves and something on the path
(a hotspot, a NAT) drops it without telling us: the next POST hangs until the 5s
read timeout and the event is lost. Measured on the-gears: reuse failed after 60,
65 and 130 idle seconds, while a fresh connection worked every time.
"""

from unittest import TestCase
from unittest.mock import patch

from app.broadcast_drivers import FreshConnectionPusherDriver

OPTIONS = {
    "app_id": 1, "client": "k", "secret": "s", "cluster": "ap1",
    "host": None, "port": "", "ssl": False,
}


class FreshConnectionTest(TestCase):
    def test_two_broadcasts_never_share_a_connection(self):
        driver = FreshConnectionPusherDriver(None).set_options(OPTIONS)
        with patch("pusher.Pusher") as client:
            driver.channel("kiosk-content", "e", {"n": 1})
            driver.channel("kiosk-content", "e", {"n": 2})
        self.assertEqual(client.call_count, 2)
        self.assertEqual(client.return_value.trigger.call_count, 2)

    def test_it_is_the_driver_the_app_uses(self):
        from wsgi import application

        self.assertIsInstance(
            application.make("broadcast").get_driver("pusher"), FreshConnectionPusherDriver
        )
