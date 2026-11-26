"""A Pusher driver that never reuses a connection.

Masonite's PusherDriver caches one client, and the pusher library keeps one
requests.Session inside it, so each gunicorn worker holds a single HTTP connection
open between broadcasts. Broadcasts are minutes apart, and something on the path
(measured on a phone hotspot: about 60s) forgets a quiet connection without closing
it. The next POST then hangs until the library's 5s read timeout and the event is
lost: the second post an editor submits never reaches the kiosk, and the save blocks
for 5 seconds.

A fresh connection costs about 0.3s. AppProvider.register() puts this over the
framework's "pusher" driver, so the kiosk lock, video push and flash ticker get it too.
"""

from masonite.broadcasting.drivers import PusherDriver


class FreshConnectionPusherDriver(PusherDriver):
    def get_connection(self):
        self.connection = None
        return super().get_connection()
